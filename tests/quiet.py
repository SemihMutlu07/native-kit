"""One session does everything likely to disturb the person at this Mac, sampled about every 10 ms.

build/background watches the session from outside: never active, in front, in the menu bar or showing a window.
build/quiet.dylib watches from inside: no key window, and no change to the clipboard, which it replaces with one
of the test's own. Neither looks at what the owner does, so a click or a copy of theirs cannot fail this.
Nothing here is tried twice.
"""
import contextlib
import http.server
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import threading
import time

BUILD = Path(os.environ.get('DORMER_CLI','build/dormer')).resolve().parent
WIDE = 'style="display:block;width:200px;height:40px"'


@contextlib.contextmanager
def site(pages):
    """Serve {path: (status, headers, body)} from this process. Yields the address and the requests seen."""
    seen = []
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split('?')[0]
            seen.append((path,dict(self.headers)))
            status, headers, body = pages.get(path,(404,{},''))
            body = body if isinstance(body,bytes) else body.encode()
            self.send_response(status)
            for name, value in {'Content-Type':'text/html','Content-Length':str(len(body)),**headers}.items():
                self.send_header(name,value)
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *_):
            pass
    with http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try: yield f'http://127.0.0.1:{server.server_port}', seen
        finally: server.shutdown()


class Session:
    def __init__(self):
        self.log = tempfile.NamedTemporaryFile('r',prefix='dormer-quiet-')
        env = dict(os.environ,DYLD_INSERT_LIBRARIES=str(BUILD/'quiet.dylib'),DORMER_TEST_LOG=self.log.name)
        self.process = subprocess.Popen([BUILD/'dormer','session'],env=env,text=True,
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        if kind: self.process.kill()
        self.process.stdin.close()
        assert self.process.wait(timeout=10)==0 or kind
        self.log.close()

    def __call__(self, name, **args):
        print(json.dumps(dict(name=name,arguments=args)),file=self.process.stdin,flush=True)
        # A menu that waits for a person stops the session. Say so instead of waiting with it.
        assert select.select([self.process.stdout],[],[],20)[0], f'{name} never answered'
        return json.loads(self.process.stdout.readline())

    def ok(self, name, **args):
        result = self(name,**args)
        assert 'error' not in result, (name,args,result)
        return result

    def value(self, expression, **args):
        return self.ok('preview_evaluate',expression=expression,**args)['value']

    def act(self, action, locator='#b', **args):
        return self.ok('preview_act',action=action,locator=locator,**args)

    def events(self, kind=None, **args):
        events = self.ok('preview_events',**args)['events']
        return [e['data'] for e in events if e['type']==kind] if kind else events

    def event(self, kind):
        deadline = time.monotonic()+5
        while time.monotonic()<deadline:
            for data in self.events(kind): return data
            time.sleep(.03)
        raise AssertionError(f'no {kind}')

    def notes(self):
        """What the library inside the session saw since the last call."""
        time.sleep(.05)
        return self.log.read().split('\n')[:-1]


@contextlib.contextmanager
def watched(session, shown=False):
    """Fail if the session shows itself while this runs."""
    probe = subprocess.Popen([BUILD/'background',str(session.process.pid),'watch',*(['visible'] if shown else [])],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
    start = time.monotonic()
    try: yield
    finally:
        elapsed = time.monotonic()-start
        said = probe.communicate(timeout=5)[0].strip()
    assert probe.returncode==0, said
    # Far fewer samples than time allows would mean that it was not watching.
    assert int(said)>elapsed*25, (said,elapsed)
