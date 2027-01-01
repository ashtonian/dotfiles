#!/usr/bin/env python3
"""Serve a report at a link.

    serve.py <report.json> [--bind ADDR] [--port N] [--token T]

    GET /<token>/            the report
    GET /<token>/api/build   which rendering of the report is being served

The token is a capability: only someone given the printed URL can read the report. The default address is
loopback; pass --bind with the machine's LAN address for a reader on another device.

The report is read again when its file changes: a corrected report is served without a restart, and a page that is
open offers the reader a reload. A change that does not pass the checks is refused and the last good report stays.

The server runs until it is told to stop. The link, the page and the reading of a changed report are reportkit's,
beside this file, which every report's server shares.
"""
import argparse
import json
import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import reportkit
from reportkit import checks, server

render = reportkit.beside(__file__, 'render')


def main(argv):
    parser = argparse.ArgumentParser(description='Serve a report at a link.')
    parser.add_argument('report', help='the report, as JSON')
    server.add_options(parser)
    args = parser.parse_args(argv[1:])

    with open(args.report, encoding='utf-8') as handle:
        missing = render.gaps(json.load(handle))
    if missing:
        checks.write_gaps(args.report, missing, 'the report is not complete as written')
        return 2
    token = args.token or secrets.token_urlsafe(6)
    served = server.Source(args.report, render, 'report')
    listener = server.listen(args.bind, args.port, server.handler_for(served, token, 'html-report'))
    stop = server.stop_on_signals()
    print(f'serving "{served.source["title"]}" at {server.link(listener, token)}', flush=True)
    serving = server.start(listener)
    # A wait with a timeout, so that a signal is acted on at once on every platform.
    while not stop.wait(timeout=0.5):
        pass
    server.close(listener, serving)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
