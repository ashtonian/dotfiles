#!/usr/bin/env python3
"""Serve a decision brief and take the reader's answers from it.

    serve.py <brief.json> [--bind ADDR] [--port N] [--answers PATH] [--token T] [--once]

    GET  /<token>/          the report
    POST /<token>/answers   the reader's choices, checked against the brief

The answers are written to PATH (by default <brief>.answers.json beside the
brief), replacing any earlier ones. With --once the server exits after the
first accepted submission, so an agent that started it in the background is
told the moment the reader has answered.

The token is a capability: only someone given the printed URL can read the
brief or answer it. The default address is loopback; pass --bind with a LAN
address for a reader on another device.
"""
import argparse
import datetime
import http.server
import json
import os
import secrets
import signal
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render  # the module beside this file

MAX_BODY = 64 * 1024   # a brief's answers are a few kilobytes; more is not an answer
MAX_NOTE = 2000        # matches the note field's maxlength in the page
REQUEST_SECONDS = 30   # a client that stalls does not hold a thread for ever


def checked(payload, brief):
    """The reader's answers as the brief understands them, or the reason they are refused."""
    if not isinstance(payload, dict) or not isinstance(payload.get('answers'), list):
        return None, 'the body is an object with an `answers` list'
    decisions = {d['id']: d for d in brief['decisions']}
    seen, out = set(), []
    for item in payload['answers']:
        if not isinstance(item, dict):
            return None, 'each answer is an object'
        decision = decisions.get(item.get('id'))
        if decision is None:
            return None, f'no decision {item.get("id")!r} in this brief'
        if decision['id'] in seen:
            return None, f'decision {decision["id"]} is answered twice'
        seen.add(decision['id'])
        names = {o['key']: o['name'] for o in decision['options']}
        option = item.get('option')
        if option not in names:
            return None, f'decision {decision["id"]} has no option {option!r}'
        note = item.get('note', '')
        if not isinstance(note, str) or len(note) > MAX_NOTE:
            return None, f'the note on {decision["id"]} is text of at most {MAX_NOTE} characters'
        out.append({'id': decision['id'], 'title': decision['title'], 'option': option, 'option_name': names[option],
                    'recommended': decision['recommendation']['option'], 'note': note.strip()})
    if not out:
        return None, 'no decision is answered'
    return out, None


def write_answers(path, record):
    """Replace the answers file in one step, so a reader of it never sees half of one."""
    temporary = f'{path}.{os.getpid()}.tmp'
    with open(temporary, 'w', encoding='utf-8') as handle:
        json.dump(record, handle, indent=1)
        handle.write('\n')
    os.replace(temporary, path)


def handler_for(brief, page, token, answers_path, answered):
    home, post = f'/{token}/', f'/{token}/answers'

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = REQUEST_SECONDS
        server_version = 'decision-brief'

        def send(self, status, body, kind):
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def reply(self, status, value):
            self.send(status, json.dumps(value).encode(), 'application/json')

        def do_GET(self):
            if self.path == home:
                self.send(200, page, 'text/html; charset=utf-8')
            elif self.path == home[:-1]:
                self.send_response(301)
                self.send_header('Location', home)
                self.send_header('Content-Length', '0')
                self.end_headers()
            else:
                self.send(404, b'not found\n', 'text/plain; charset=utf-8')

        def do_POST(self):
            if self.path != post:
                self.send(404, b'not found\n', 'text/plain; charset=utf-8')
                return
            try:
                length = int(self.headers.get('Content-Length', ''))
            except ValueError:
                self.reply(411, {'error': 'Content-Length is required'})
                return
            if not 0 < length <= MAX_BODY:
                self.reply(413, {'error': f'the body is 1 to {MAX_BODY} bytes'})
                return
            try:
                payload = json.loads(self.rfile.read(length))
            except ValueError:
                self.reply(400, {'error': 'the body is not JSON'})
                return
            answers, refusal = checked(payload, brief)
            if refusal:
                self.reply(400, {'error': refusal})
                return
            given = {a['id'] for a in answers}
            unanswered = [d['id'] for d in brief['decisions'] if d['id'] not in given]
            write_answers(answers_path, {
                'brief': brief['title'], 'date': brief['date'],
                'received': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
                'from': self.client_address[0], 'answers': answers, 'unanswered': unanswered})
            self.reply(200, {'ok': True, 'answered': len(answers), 'unanswered': len(unanswered)})
            answered.set()

        def log_message(self, pattern, *args):
            # The token is the only secret here: keep it out of the log.
            line = (pattern % args).replace(token, '<token>')
            sys.stderr.write(f'{self.client_address[0]} {line}\n')

    return Handler


def main(argv):
    parser = argparse.ArgumentParser(description='Serve a decision brief and take the answers from it.')
    parser.add_argument('brief', help='the brief, as JSON')
    parser.add_argument('--bind', default='127.0.0.1', help='address to listen on (default: loopback)')
    parser.add_argument('--port', type=int, default=0, help='port to listen on (default: any free port)')
    parser.add_argument('--answers', help='where the answers are written (default: <brief>.answers.json)')
    parser.add_argument('--token', help='the URL token (default: a random one)')
    parser.add_argument('--once', action='store_true', help='exit after the first accepted submission')
    args = parser.parse_args(argv[1:])

    with open(args.brief, encoding='utf-8') as handle:
        brief = json.load(handle)
    missing = render.gaps(brief)
    if missing:
        sys.stderr.write(f'{args.brief}: {len(missing)} gap(s); the brief cannot be decided from as written\n')
        for line in missing:
            sys.stderr.write(f'  - {line}\n')
        return 2
    stem = args.brief.removesuffix('.json')
    answers_path = args.answers or f'{stem}.answers.json'
    token = args.token or secrets.token_urlsafe(6)
    answered = threading.Event()
    stop = threading.Event()
    page = render.render(brief).encode()
    server = http.server.ThreadingHTTPServer((args.bind, args.port), handler_for(brief, page, token, answers_path, answered))
    server.daemon_threads = True
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    host, port = server.server_address[:2]
    print(f'serving "{brief["title"]}" at http://{host}:{port}/{token}/', flush=True)
    print(f'answers go to {answers_path}', flush=True)
    serving = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.2}, daemon=True)
    serving.start()
    while not stop.is_set():
        if answered.wait(timeout=0.5):
            if args.once:
                break
            answered.clear()
            print(f'answers received: {answers_path}', flush=True)
    server.shutdown()
    serving.join(timeout=5)
    server.server_close()
    if answered.is_set():
        with open(answers_path, encoding='utf-8') as handle:
            record = json.load(handle)
        print(f'answers received at {record["received"]}: {answers_path}', flush=True)
        for answer in record['answers']:
            note = f'  ({answer["note"]})' if answer['note'] else ''
            print(f'  {answer["id"]}: {answer["option"]}{note}', flush=True)
        if record['unanswered']:
            print(f'  not answered: {", ".join(record["unanswered"])}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
