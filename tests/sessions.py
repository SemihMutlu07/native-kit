"""Who has a tab, how a request is called off, and what a session leaves behind.

human     While the handoff window is shown nothing but reads, handoff and close work on that tab.
"""
import contextlib
import http.server
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

CLI = Path(os.environ.get('DORMER_CLI', 'build/dormer')).resolve()
LIB = Path('build/libdormer.dylib').resolve()
BUSY = 'new Promise(()=>{})'


class Session:
    def __init__(self, mode='session', **env):
        self.mcp = mode=='mcp'
        self.process = subprocess.Popen([CLI,mode],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,env={**os.environ,**env})
        self.lines, self.early, self.count = queue.Queue(), {}, 0
        threading.Thread(target=self.read,daemon=True).start()

    def __enter__(self): return self

    def __exit__(self, *_):
        if self.process.poll() is None and not self.process.stdin.closed: self.process.stdin.close()
        try: self.process.wait(timeout=10)
        finally: self.process.kill()

    def read(self):
        for line in self.process.stdout: self.lines.put(json.loads(line))

    def write(self, *requests):
        self.process.stdin.write(''.join(json.dumps(request)+'\n' for request in requests))
        self.process.stdin.flush()

    def request(self, name, args, ident=None):
        self.count += 1
        ident = 'r%d' % self.count if ident is None else ident
        body = dict(name=name,arguments=args)
        return ident, dict(jsonrpc='2.0',id=ident,method='tools/call',params=body) if self.mcp else dict(v=2,id=ident,**body)

    def start(self, name, ident=None, **args):
        ident, request = self.request(name,args,ident)
        self.write(request)
        return ident

    def cancel(self, *idents):
        self.write(*[dict(jsonrpc='2.0',method='notifications/cancelled',params=dict(requestId=ident)) if self.mcp
                     else dict(v=2,cancel=ident) for ident in idents])

    def answer(self, ident, within=20):
        end = time.monotonic()+within
        while ident not in self.early:
            try: reply = self.lines.get(timeout=max(0,end-time.monotonic()))
            except queue.Empty: raise AssertionError(f'no answer to {ident!r} within {within} s') from None
            assert reply.get('id') not in self.early, f'two answers to {reply.get("id")!r}'
            self.early[reply.get('id')] = reply['result']['structuredContent'] if self.mcp else reply.get('result',reply)
        return self.early.pop(ident)

    def call(self, name, **args): return self.answer(self.start(name,**args))

    def ok(self, name, **args):
        result = self.call(name,**args)
        assert 'error' not in result, (name,result)
        return result

    def value(self, expression, **args): return self.ok('preview_evaluate',expression=expression,**args)['value']

    def quiet(self, seconds=.3):
        time.sleep(seconds)
        assert self.lines.empty() and not self.early, f'an extra answer: {self.early} {self.lines.queue}'


def code(result): return result.get('code'), result.get('outcome')


@contextlib.contextmanager
def profile():
    ident = str(uuid.uuid4())
    try: yield ident
    finally: subprocess.run([CLI,'preview_profiles',json.dumps(dict(remove=ident))],stdout=subprocess.DEVNULL,timeout=30)


@contextlib.contextmanager
def site():
    """A page, a page that never finishes and a download that stops half way."""
    over = threading.Event()
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            if self.path=='/part':
                self.send_header('Content-Disposition','attachment; filename=part.bin')
                self.send_header('Content-Length','1000000')
            self.end_headers()
            self.wfile.write(b'x'*300000 if self.path=='/part' else b'<!doctype html><title>Page</title><a id=save href=/part download>Part</a>')
            if self.path in ('/part','/slow'):
                self.wfile.flush()
                over.wait(30)
        def log_message(self, *_): pass
    server = http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try: yield f'http://127.0.0.1:{server.server_port}/'
    finally:
        over.set()
        server.shutdown()
        server.server_close()


def human():
    with tempfile.TemporaryDirectory() as tmp, site() as url, profile() as own, Session() as s:
        probe = Path(tmp)/'background'
        subprocess.check_call(['clang','-fobjc-arc','tests/background.m','-framework','AppKit','-framework','CoreGraphics','-o',probe])
        s.ok('preview_open',url=url,profile=own)
        s.value("""(()=>{window.hits=0;document.body.innerHTML='<button onclick=hits++>Go</button>';
            setInterval(()=>{window.close();window.moveTo(9999,9999);window.resizeTo(1,1);window.blur()},50)})()""")
        before = s.ok('preview_handoff',show=True)
        assert before['handoff'] and before['visible']
        try:
            for name, args in [('preview_act',dict(action='click',locator='button')),('preview_navigate',dict(url='about:blank')),
                    ('preview_evaluate',dict(expression='hits=9')),('preview_send',dict(message=1)),('preview_set_cookies',dict(cookies={'dormer_test_a':'b'})),
                    ('preview_back',{}),('preview_forward',{}),('preview_reload',{}),('preview_resize',dict(width=300,height=300))]:
                refused = s.call(name,**args)
                assert code(refused)==('human_control','rejected' if name=='preview_act' else None), (name,refused)
            # The other tab is still the agent's.
            s.ok('preview_open',url='about:blank',tabId='other')
            assert s.value('6*7',tabId='other')==42
            for name, args in [('preview_snapshot',{}),('preview_events',{}),('preview_wait_for',dict(condition='selector',value='button')),
                    ('preview_capture',{}),('preview_trace',{}),('preview_cookies',{}),('scene_query',{})]:
                s.ok(name,**args)
            subprocess.check_output([probe,str(s.process.pid),'visible'])
            now = s.ok('preview_status')
            assert now==before, f'the page or a refusal changed {before} to {now}'
        finally: after = s.ok('preview_handoff',show=False)
        assert not after['handoff'] and not after['visible']
        assert s.value('hits')==0
        assert s.ok('preview_act',action='click',locator='button')['outcome'] in ('dispatched','ambiguous')
        assert s.value('hits')==1
        s.ok('preview_handoff',show=True)
        s.ok('preview_close')


if __name__=='__main__':
    failed = False
    for case in (human,):
        if sys.argv[1:] and case.__name__ not in sys.argv[1:]: continue
        problem = None
        try: case()
        except (AssertionError,KeyError,TypeError,OSError,subprocess.SubprocessError) as raised: problem = f'{type(raised).__name__}: {raised}'
        print(f"{case.__name__:8} {'FAIL  '+problem[:300] if problem else 'pass'}",flush=True)
        failed |= bool(problem)
    sys.exit(1 if failed else 0)
