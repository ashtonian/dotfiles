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

The link, the page, the build and the reading of a changed brief are
reportkit's, in the html-report skill, which every report's server shares.
What is here is the answers.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import secrets
import sys
import threading
import time

# reportkit is kept once, in the html-report skill installed beside this one.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'html-report'))
import reportkit
from reportkit import checks, server

render = reportkit.beside(__file__, 'render')

MAX_NOTE = 2000          # matches the note field's maxlength in the page
ENTRY_BYTES = 8192       # the most one decision's answer takes on the wire: a note of MAX_NOTE in UTF-8, and its fields
HELD = 3                 # exit status when another server keeps the same answers
# When an answer was given, as the page writes it. Two of these compare as text in the order of the times they name.
GIVEN_AT = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z')


class Brief(server.Source):
    """The brief being served, its rendering, and the answers given to it."""

    def __init__(self, path, answers_path, clock=time.monotonic):
        super().__init__(path, render, 'brief', clock)
        self.answers_path = answers_path
        self.state, self.sent = {}, None
        if os.path.exists(answers_path):
            with open(answers_path, encoding='utf-8') as handle:
                record = json.load(handle)
            # Answers from an earlier run of the server: the reader carries on where they stopped.
            self.state = {k: v for k, v in record.get('state', {}).items() if k in self.decisions}
            self.sent = record.get('sent')

    def adopt(self, brief, changed):
        super().adopt(brief, changed)
        self.brief = brief
        self.decisions = {d['id']: d for d in brief['decisions']}

    def refresh(self):
        """Take the brief's file again if it changed and still passes the checks. Called with the lock held."""
        if not super().refresh():
            return False
        # An answer to a decision the corrected brief no longer has goes with the decision.
        self.state = {k: v for k, v in self.state.items() if k in self.decisions}
        return True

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
        return {'brief': self.brief['title'], 'date': self.brief['date'], 'saved': server.now(), 'sent': self.sent,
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
    class Answers(server.Handler):
        """The report's own routes: the answers so far, answers from one tab, and the reader being done."""

        gets = server.Handler.gets | {'api/answers'}

        def get(self, route):
            self.reply(200, served.state)

        def do_POST(self):
            route = self.route()
            if route not in ('api/answers', 'api/send'):
                self.missing()
                return
            read, payload = self.body(served.max_body())
            if not read:
                return
            with served.lock:
                served.refresh()
                if route == 'api/answers':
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
                served.sent = server.now()
                served.write(self.client_address[0])
                self.reply(200, {'ok': True, 'answered': len(answers), 'unanswered': len(served.decisions) - len(answers)})
            sent.set()

    return server.handler_for(served, token, 'decision-brief', base=Answers)


def main(argv):
    parser = argparse.ArgumentParser(description='Serve a decision brief and keep the answers given to it.')
    parser.add_argument('brief', help='the brief, as JSON')
    server.add_options(parser)
    parser.add_argument('--answers', help='where the answers are kept (default: <brief>.answers.json)')
    parser.add_argument('--once', action='store_true', help='exit once the reader sends their answers')
    args = parser.parse_args(argv[1:])

    with open(args.brief, encoding='utf-8') as handle:
        missing = render.gaps(json.load(handle))
    if missing:
        checks.write_gaps(args.brief, missing, 'the brief cannot be decided from as written')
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
    listener = server.listen(args.bind, args.port, handler_for(served, token, sent))
    stop = server.stop_on_signals()
    print(f'serving "{served.brief["title"]}" at {server.link(listener, token)}', flush=True)
    print(f'answers are kept in {answers_path}', flush=True)
    serving = server.start(listener)
    while not stop.is_set():
        if sent.wait(timeout=0.5):
            if args.once:
                break
            sent.clear()
            print(f'answers sent: {answers_path}', flush=True)
    server.close(listener, serving)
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
