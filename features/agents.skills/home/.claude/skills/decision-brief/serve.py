#!/usr/bin/env python3
"""Serve a decision brief and keep the reader's answers as they are given.

    serve.py <brief.json> [--bind ADDR] [--port N] [--answers PATH] [--token T] [--once]

    GET  /<token>/              the report
    GET  /<token>/api/answers   the answers saved so far, by decision
    POST /<token>/api/answers   answers from one browser tab, merged into the saved ones
    GET  /<token>/api/build     which rendering of the brief is being served
    POST /<token>/api/send      the reader is done, for now or for good

The report saves each answer as it is given, so the agent can read the answers
at any time. A POST carries every answer one tab holds, each with the time it
was given, in UTC. Each decision keeps whichever answer was given last: two
tabs, two devices and an answer the agent recorded from the conversation do
not undo each other's decisions, and of two answers to one decision the later
stays. The answers file (by default <brief>.answers.json beside the brief)
holds one entry per decision of the brief and is replaced in one step on every
save, so it is bounded by the brief and never half written.

Sending is the reader saying they are done. With --once the server then
exits, so an agent that started it in the background is told at once.

The brief is read again when its file changes: a corrected brief is served
without a restart, and a page that is open offers the reader a reload. A
change that does not pass the checks is refused and the last good brief stays.

One server keeps an answers file. It holds a lock on <answers>.lock for as
long as it runs, and a second server on the same answers is refused with exit
status 3 and the process that holds them: two would each replace what the
other saved, and two sessions that wrote their briefs to one path would serve
each other's. The system drops the lock when the process ends, however it
ends, so a server that was killed never refuses the next one.

The token is a capability: only someone given the printed URL can read the
brief or answer it. The default address is loopback; pass --bind with a LAN
address for a reader on another device.
"""
import argparse
import contextlib
import datetime
import fcntl
import http.server
import json
import os
import re
import secrets
import signal
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import render  # the module beside this file

MAX_NOTE = 2000          # matches the note field's maxlength in the page
ENTRY_BYTES = 8192       # the most one decision's answer takes on the wire: a note of MAX_NOTE in UTF-8, and its fields
REQUEST_SECONDS = 30     # a client that stalls does not hold a thread for ever
RELOAD_SECONDS = 1.0     # how often, at most, the brief's file is looked at for a change
HELD = 3                 # exit status when another server keeps the same answers
# When an answer was given, as the page writes it. Two of these compare as text in the order of the times they name.
GIVEN_AT = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z')


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


class Brief:
    """The brief being served, its rendering, and the answers given to it."""

    def __init__(self, path, answers_path, clock=time.monotonic):
        self.path, self.answers_path, self.clock = path, answers_path, clock
        self.lock = threading.Lock()
        self.changed = None
        self.checked = self.clock()
        with open(path, encoding='utf-8') as handle:
            self.adopt(json.load(handle), os.stat(path).st_mtime_ns)
        self.state, self.sent = {}, None
        if os.path.exists(answers_path):
            with open(answers_path, encoding='utf-8') as handle:
                record = json.load(handle)
            # Answers from an earlier run of the server: the reader carries on where they stopped.
            self.state = {k: v for k, v in record.get('state', {}).items() if k in self.decisions}
            self.sent = record.get('sent')

    def adopt(self, brief, changed):
        # Rendered first: a brief that cannot be rendered leaves everything as it was.
        page, build = render.render(brief).encode(), render.build(brief)
        self.brief, self.changed, self.page, self.build = brief, changed, page, build
        self.decisions = {d['id']: d for d in brief['decisions']}

    def refresh(self):
        """Take the brief's file again if it changed and still passes the checks. Called with the lock held."""
        clock = self.clock()
        if clock - self.checked < RELOAD_SECONDS:
            return
        self.checked = clock
        try:
            changed = os.stat(self.path).st_mtime_ns
            if changed == self.changed:
                return
            with open(self.path, encoding='utf-8') as handle:
                brief = json.load(handle)
        except (OSError, ValueError) as problem:
            sys.stderr.write(f'{self.path} changed and cannot be read ({problem}); still serving the last good brief\n')
            return
        missing = render.gaps(brief)
        if missing:
            self.changed = changed
            sys.stderr.write(f'{self.path} changed and has {len(missing)} gap(s); still serving the last good brief\n')
            for line in missing[:20]:
                sys.stderr.write(f'  - {line}\n')
            return
        try:
            self.adopt(brief, changed)
        except Exception as problem:  # noqa: BLE001  whatever the checks let through, the reader keeps a page
            self.changed = changed
            sys.stderr.write(f'{self.path} changed and cannot be rendered ({problem!r}); still serving the last good brief\n')
            return
        self.state = {k: v for k, v in self.state.items() if k in self.decisions}
        sys.stderr.write(f'{self.path} changed: serving it as build {self.build}\n')

    def max_body(self):
        return ENTRY_BYTES * (len(self.decisions) + 1)

    def merge(self, payload, sender):
        """Take one tab's answers. Returns the merged answers, or the reason the payload is refused."""
        if not isinstance(payload, dict):
            return None, 'the body is an object of answers by decision id'
        taken = {}
        for key, value in payload.items():
            if key not in self.decisions:
                continue    # a decision the corrected brief no longer has
            if not isinstance(value, dict):
                return None, f'the answer to {key} is an object'
            # An answer recorded without a note, as an agent's is, leaves the note the reader wrote.
            kept = self.state.get(key, {}).get('note', '')
            choice, note, at = value.get('choice', ''), value.get('note', kept), value.get('at', '')
            if not isinstance(choice, str) or len(choice) > 200:
                return None, f'the choice for {key} is an option key'
            if not isinstance(note, str) or len(note) > MAX_NOTE:
                return None, f'the note on {key} is text of at most {MAX_NOTE} characters'
            if not isinstance(at, str) or not GIVEN_AT.fullmatch(at):
                return None, f'the time of the answer to {key} is UTC, written as 2026-01-15T10:00:00.000Z'
            taken[key] = {'choice': choice, 'note': note, 'confirmed': value.get('confirmed') is True, 'at': at}
        for key, value in taken.items():
            saved = self.state.get(key)
            if saved is None or value['at'] >= saved['at']:
                self.state[key] = value
        self.write(sender)
        return self.state, None

    def answered(self):
        """The decisions the reader has answered with an option the brief offers, in the brief's order."""
        out = []
        for key, decision in self.decisions.items():
            entry = self.state.get(key)
            names = {o['key']: o['name'] for o in decision['options']}
            if entry is None or not entry['confirmed'] or entry['choice'] not in names:
                continue
            out.append({'id': key, 'title': decision['title'], 'option': entry['choice'],
                        'option_name': names[entry['choice']], 'recommended': decision['recommendation']['option'],
                        'note': entry['note'].strip()})
        return out

    def record(self, sender):
        answers = self.answered()
        given = {a['id'] for a in answers}
        unanswered = [k for k in self.decisions if k not in given]
        # A note on a decision the reader did not answer is often the question that stops them answering it.
        notes = [{'id': k, 'title': self.decisions[k]['title'], 'note': self.state[k]['note'].strip()}
                 for k in unanswered if k in self.state and self.state[k]['note'].strip()]
        return {'brief': self.brief['title'], 'date': self.brief['date'], 'saved': now(), 'sent': self.sent,
                'from': sender, 'answers': answers, 'unanswered': unanswered, 'open_notes': notes,
                'state': self.state}

    def write(self, sender):
        """Replace the answers file in one step, so a reader of it never sees half of one."""
        temporary = f'{self.answers_path}.{os.getpid()}.tmp'
        with open(temporary, 'w', encoding='utf-8') as handle:
            json.dump(self.record(sender), handle, indent=1)
            handle.write('\n')
        os.replace(temporary, self.answers_path)


def claim(path):
    """Take the answers for this server alone, by a lock on the file at path.

    Returns the open file and None, or None and what the server that holds the lock wrote there.
    """
    while True:
        handle = open(path, 'a+', encoding='utf-8')  # noqa: SIM115  held open for as long as the server runs
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.seek(0)
            holder = handle.read().strip()
            handle.close()
            return None, holder
        # A server that was ending may have removed its file between our open and our lock. The lock is then on a
        # file no later server would find: take the one at the path now.
        try:
            found = os.stat(path).st_ino
        except FileNotFoundError:
            found = None
        if found == os.fstat(handle.fileno()).st_ino:
            break
        handle.close()
    handle.truncate(0)
    handle.write(f'{os.getpid()}\n')
    handle.flush()
    return handle, None


def release(handle, path):
    """Give the answers up. The file goes while the lock is held, so no server locks one that is about to go."""
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    handle.close()


def handler_for(served, token, sent):
    home = f'/{token}/'
    routes = {f'{home}api/answers', f'{home}api/build', f'{home}api/send'}

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = REQUEST_SECONDS
        server_version = 'decision-brief'

        def send(self, status, body, kind):
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            self.wfile.write(body)

        def reply(self, status, value):
            self.send(status, json.dumps(value).encode(), 'application/json')

        def missing(self):
            self.send(404, b'not found\n', 'text/plain; charset=utf-8')

        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path == home[:-1]:
                self.send_response(301)
                self.send_header('Location', home)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if path != home and path not in routes:
                self.missing()
                return
            with served.lock:
                served.refresh()
                if path == home:
                    self.send(200, served.page, 'text/html; charset=utf-8')
                elif path == f'{home}api/build':
                    self.send(200, served.build.encode(), 'text/plain; charset=utf-8')
                elif path == f'{home}api/answers':
                    self.reply(200, served.state)
                else:
                    self.missing()

        def body(self, limit):
            """Whether the request has a JSON body, and the body. When it has none, the refusal has been sent."""
            try:
                length = int(self.headers.get('Content-Length', ''))
            except ValueError:
                self.reply(411, {'error': 'Content-Length is required'})
                return False, None
            if not 0 < length <= limit:
                self.reply(413, {'error': f'the body is 1 to {limit} bytes'})
                return False, None
            try:
                return True, json.loads(self.rfile.read(length))
            except ValueError:
                self.reply(400, {'error': 'the body is not JSON'})
                return False, None

        def do_POST(self):
            path = self.path.split('?', 1)[0]
            if path not in (f'{home}api/answers', f'{home}api/send'):
                self.missing()
                return
            read, payload = self.body(served.max_body())
            if not read:
                return
            with served.lock:
                served.refresh()
                if path == f'{home}api/answers':
                    state, refusal = served.merge(payload, self.client_address[0])
                    if refusal:
                        self.reply(400, {'error': refusal})
                    else:
                        self.reply(200, state)
                    return
                answers = served.answered()
                if not answers:
                    self.reply(400, {'error': 'no decision is answered'})
                    return
                served.sent = now()
                served.write(self.client_address[0])
                self.reply(200, {'ok': True, 'answered': len(answers), 'unanswered': len(served.decisions) - len(answers)})
            sent.set()

        def log_message(self, pattern, *args):
            # A page that is open asks for the build and saves answers for as long as it is open: only what was
            # refused is worth a line. The token is the only secret here: keep it out of the log.
            if len(args) > 1 and str(args[1]).startswith(('2', '3')):
                return
            line = (pattern % args).replace(token, '<token>')
            sys.stderr.write(f'{self.client_address[0]} {line}\n')

    return Handler


def main(argv):
    parser = argparse.ArgumentParser(description='Serve a decision brief and keep the answers given to it.')
    parser.add_argument('brief', help='the brief, as JSON')
    parser.add_argument('--bind', default='127.0.0.1', help='address to listen on (default: loopback)')
    parser.add_argument('--port', type=int, default=0, help='port to listen on (default: any free port)')
    parser.add_argument('--answers', help='where the answers are kept (default: <brief>.answers.json)')
    parser.add_argument('--token', help='the URL token (default: a random one)')
    parser.add_argument('--once', action='store_true', help='exit once the reader sends their answers')
    args = parser.parse_args(argv[1:])

    with open(args.brief, encoding='utf-8') as handle:
        missing = render.gaps(json.load(handle))
    if missing:
        sys.stderr.write(f'{args.brief}: {len(missing)} gap(s); the brief cannot be decided from as written\n')
        for line in missing:
            sys.stderr.write(f'  - {line}\n')
        return 2
    stem = args.brief.removesuffix('.json')
    answers_path = args.answers or f'{stem}.answers.json'
    claimed, holder = claim(f'{answers_path}.lock')
    if claimed is None:
        sys.stderr.write(f'{answers_path} is kept by the server that is process {holder}: one server keeps an answers file\n')
        sys.stderr.write('If that server is another session\'s, the two briefs share a path and it may now serve this '
                         'one: tell the user, and give this brief a directory of its own\n')
        return HELD
    try:
        return run(args, answers_path)
    finally:
        release(claimed, f'{answers_path}.lock')


def run(args, answers_path):
    """Serve the brief until the reader is done or the process is told to stop."""
    token = args.token or secrets.token_urlsafe(6)
    served = Brief(args.brief, answers_path)
    sent = threading.Event()
    stop = threading.Event()
    server = http.server.ThreadingHTTPServer((args.bind, args.port), handler_for(served, token, sent))
    server.daemon_threads = True
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    host, port = server.server_address[:2]
    print(f'serving "{served.brief["title"]}" at http://{host}:{port}/{token}/', flush=True)
    print(f'answers are kept in {answers_path}', flush=True)
    serving = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.2}, daemon=True)
    serving.start()
    while not stop.is_set():
        if sent.wait(timeout=0.5):
            if args.once:
                break
            sent.clear()
            print(f'answers sent: {answers_path}', flush=True)
    server.shutdown()
    serving.join(timeout=5)
    server.server_close()
    if sent.is_set():
        with open(answers_path, encoding='utf-8') as handle:
            record = json.load(handle)
        print(f'answers sent at {record["sent"]}: {answers_path}', flush=True)
        for answer in record['answers']:
            note = f'  ({answer["note"]})' if answer['note'] else ''
            print(f'  {answer["id"]}: {answer["option"]}{note}', flush=True)
        if record['unanswered']:
            print(f'  not answered: {", ".join(record["unanswered"])}', flush=True)
        for left in record['open_notes']:
            print(f'  note on {left["id"]}, not answered: {left["note"]}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
