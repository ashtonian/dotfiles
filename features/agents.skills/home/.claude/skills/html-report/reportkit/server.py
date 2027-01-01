"""What every report's server shares: the link, the page, and a source read again when its file changes.

    GET /<token>/            the report
    GET /<token>/api/build   which rendering of the source is being served

The token is a capability: only someone given the printed URL can read the report. The default address is loopback;
--bind with the machine's LAN address serves a reader on another device.

The source is read again when its file changes: a corrected one is served without a restart, and a page that is open
offers the reader a reload. A change that does not pass the renderer's checks is refused and the last good one stays.
"""
import datetime
import http.server
import json
import os
import signal
import sys
import threading
import time

REQUEST_SECONDS = 30     # a client that stalls does not hold a thread for ever
RELOAD_SECONDS = 1.0     # how often, at most, the source's file is looked at for a change


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


class Source:
    """A report's source file, checked and rendered, and taken again when the file changes.

    `renderer` has gaps(source), render(source) and build(source). `noun` is what the server's messages call the
    source: "brief", "report".
    """

    def __init__(self, path, renderer, noun, clock=time.monotonic):
        self.path, self.renderer, self.noun, self.clock = path, renderer, noun, clock
        self.lock = threading.Lock()
        self.changed = None
        self.checked = self.clock()
        with open(path, encoding='utf-8') as handle:
            self.adopt(json.load(handle), os.stat(path).st_mtime_ns)

    def adopt(self, source, changed):
        # Rendered first: a source that cannot be rendered leaves everything as it was.
        page, build = self.renderer.render(source).encode(), self.renderer.build(source)
        self.source, self.changed, self.page, self.build = source, changed, page, build

    def refresh(self):
        """Take the file again if it changed and still passes the checks, and say whether it was taken.

        Called with the lock held.
        """
        clock = self.clock()
        if clock - self.checked < RELOAD_SECONDS:
            return False
        self.checked = clock
        still = f'still serving the last good {self.noun}'
        try:
            changed = os.stat(self.path).st_mtime_ns
            if changed == self.changed:
                return False
            with open(self.path, encoding='utf-8') as handle:
                source = json.load(handle)
        except (OSError, ValueError) as problem:
            sys.stderr.write(f'{self.path} changed and cannot be read ({problem}); {still}\n')
            return False
        missing = self.renderer.gaps(source)
        if missing:
            self.changed = changed
            sys.stderr.write(f'{self.path} changed and has {len(missing)} gap(s); {still}\n')
            for line in missing[:20]:
                sys.stderr.write(f'  - {line}\n')
            return False
        try:
            self.adopt(source, changed)
        except Exception as problem:  # noqa: BLE001  whatever the checks let through, the reader keeps a page
            self.changed = changed
            sys.stderr.write(f'{self.path} changed and cannot be rendered ({problem!r}); {still}\n')
            return False
        sys.stderr.write(f'{self.path} changed: serving it as build {self.build}\n')
        return True


class Handler(http.server.BaseHTTPRequestHandler):
    """Serves one source at /<token>/. handler_for() sets what it serves; a subclass adds routes under the link."""

    timeout = REQUEST_SECONDS
    served = None     # the Source
    token = ''
    # The paths under the link that answer a GET, besides the page itself. A subclass that adds one answers it in get().
    gets = frozenset(('api/build',))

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

    def route(self):
        """The request's path under the link: '' for the page, None for a path that is not under it."""
        path = self.path.split('?', 1)[0]
        home = f'/{self.token}/'
        if not path.startswith(home):
            return None
        return path[len(home):]

    def do_GET(self):
        if self.path.split('?', 1)[0] == f'/{self.token}':
            self.send_response(301)
            self.send_header('Location', f'/{self.token}/')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        route = self.route()
        if route is None or (route and route not in self.gets):
            self.missing()
            return
        with self.served.lock:
            self.served.refresh()
            if not route:
                self.send(200, self.served.page, 'text/html; charset=utf-8')
            elif route == 'api/build':
                self.send(200, self.served.build.encode(), 'text/plain; charset=utf-8')
            else:
                self.get(route)

    def get(self, route):
        """Answer a GET a subclass added to `gets`. Called with the source's lock held."""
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

    def log_message(self, pattern, *args):
        # A page that is open asks for the build for as long as it is open: only what was refused is worth a line.
        # The token is the only secret here: keep it out of the log.
        if len(args) > 1 and str(args[1]).startswith(('2', '3')):
            return
        line = (pattern % args).replace(self.token, '<token>')
        sys.stderr.write(f'{self.client_address[0]} {line}\n')


def handler_for(served, token, name, base=Handler, **more):
    """A handler class for one source at one link. `name` is what the server calls itself in its replies."""
    return type('Handler', (base,), dict(more, served=served, token=token, server_version=name))


def add_options(parser):
    """Where a report is served: the same three options on every report's server."""
    parser.add_argument('--bind', default='127.0.0.1', help='address to listen on (default: loopback)')
    parser.add_argument('--port', type=int, default=0, help='port to listen on (default: any free port)')
    parser.add_argument('--token', help='the URL token (default: a random one)')


def listen(bind, port, handler):
    server = http.server.ThreadingHTTPServer((bind, port), handler)
    server.daemon_threads = True
    return server


def link(server, token):
    host, port = server.server_address[:2]
    return f'http://{host}:{port}/{token}/'


def stop_on_signals():
    """An event that is set when the process is told to stop."""
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    return stop


def start(server):
    serving = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.2}, daemon=True)
    serving.start()
    return serving


def close(server, serving):
    server.shutdown()
    serving.join(timeout=5)
    server.server_close()
