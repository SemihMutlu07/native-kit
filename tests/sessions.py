"""Who has a tab, how a request is called off, and what a session leaves behind.

human     While the handoff window is shown nothing but reads, handoff and close work on that tab.
closed    A person closing that window gives the tab back, still loaded, with handoff.closed.
profiles  A profile belongs to one process. It can be listed, and removed once nobody has it.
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


# The close button, pressed from inside the process: nothing here may post a system event.
CLOSE = r'''
import ctypes, json, sys, time
lib, objc = ctypes.CDLL(sys.argv[1]), ctypes.CDLL('/usr/lib/libobjc.dylib')
objc.objc_getClass.restype = objc.sel_registerName.restype = ctypes.c_void_p
def send(target, name, *args, kinds=(), result=ctypes.c_void_p):
    call = ctypes.CFUNCTYPE(result,ctypes.c_void_p,ctypes.c_void_p,*kinds)(('objc_msgSend',objc))
    return call(target,objc.sel_registerName(name),*args)
lib.dormer_call.restype = lib.dormer_read.restype = ctypes.c_uint64
lib.dormer_view.restype = ctypes.c_uint64
def call(name, **args):
    name, args, out = name.encode(), json.dumps(args).encode(), ctypes.create_string_buffer(1<<20)
    size = lib.dormer_call(name,ctypes.c_size_t(len(name)),args,ctypes.c_size_t(len(args)),out,ctypes.c_size_t(1<<20))
    result = json.loads(out.raw[:size])
    assert 'error' not in result, result
    return result
app = send(objc.objc_getClass(b'NSApplication'),b'sharedApplication')
send(app,b'setActivationPolicy:',1,kinds=[ctypes.c_long],result=ctypes.c_bool)
call('preview_open',url='about:blank',profile=sys.argv[2])
try:
    call('preview_evaluate',expression='window.kept=42')
    call('preview_events')
    assert call('preview_handoff',show=True)['visible']
    # Python has no autorelease pool, and what AppKit leaves in one here would keep the profile open.
    pool = send(send(objc.objc_getClass(b'NSAutoreleasePool'),b'alloc'),b'init')
    view = lib.dormer_view(b'default',ctypes.c_size_t(7))
    send(send(view,b'window'),b'performClose:',None,kinds=[ctypes.c_void_p],result=None)
    send(pool,b'drain',result=None)
    end = time.monotonic()+3
    while call('preview_status')['handoff'] and time.monotonic()<end: call('preview_wait_for',condition='selector',value='body')
    status = call('preview_status')
    assert not status['handoff'] and not status['visible'], status
    assert not send(app,b'isActive',result=ctypes.c_bool)
    events = [event['type'] for event in call('preview_events')['events']]
    assert events==['handoff.shown','handoff.closed'], events
    assert call('preview_evaluate',expression='kept')['value']==42
    assert call('preview_act',action='press_key',key='Enter')['outcome'] in ('dispatched','ambiguous')
    assert call('preview_handoff',show=True)['visible'] and not call('preview_handoff',show=False)['visible']
finally:
    call('preview_close')
    # Its store belongs to this program, not to dormer.
    call('preview_profiles',remove=sys.argv[2])
'''


def closed():
    with profile() as own:
        done = subprocess.run([sys.executable,'-c',CLOSE,LIB,own],stderr=subprocess.PIPE,text=True,timeout=40)
        assert done.returncode==0, done.stderr[-400:]


def profiles():
    with profile() as own, Session() as a, Session() as b:
        a.ok('preview_open',url='about:blank',profile=own)
        a.ok('preview_open',url='about:blank',profile=own.upper(),tabId='two')
        assert own in a.ok('preview_profiles')['profiles']
        for spelled in (own,own.upper()):
            assert b.call('preview_open',url='about:blank',profile=spelled)['code']=='profile_in_use'
            for s in (a,b): assert s.call('preview_profiles',remove=spelled)['code']=='profile_in_use'
        assert b.call('preview_status')['code']=='unknown_tab'
        for odd in ['','..','../'+own,own+'/..',own+'\n',' '+own,'{'+own+'}',own[:-1],own.replace('-',''),'*','/',7,None,[own]]:
            assert b.call('preview_profiles',remove=odd)['code']=='invalid_arguments', odd
        a.ok('preview_close')
        assert b.call('preview_open',url='about:blank',profile=own)['code']=='profile_in_use', 'the second tab still has it'
        a.ok('preview_close',tabId='two')
        b.ok('preview_open',url='about:blank',profile=own)
        # A process that dies has let go, whatever it left on disk.
        b.process.kill()
        b.process.wait()
        a.ok('preview_open',url='about:blank',profile=own)
        a.ok('preview_close')
        assert a.ok('preview_profiles',remove=own.upper())=={'removed':own}
        assert own not in a.ok('preview_profiles')['profiles']
        # Removed for good: it opens empty.
        a.ok('preview_open',url='about:blank',profile=own)
        a.ok('preview_close')


if __name__=='__main__':
    failed = False
    for case in (human,closed,profiles):
        if sys.argv[1:] and case.__name__ not in sys.argv[1:]: continue
        problem = None
        try: case()
        except (AssertionError,KeyError,TypeError,OSError,subprocess.SubprocessError) as raised: problem = f'{type(raised).__name__}: {raised}'
        print(f"{case.__name__:8} {'FAIL  '+problem[:300] if problem else 'pass'}",flush=True)
        failed |= bool(problem)
    sys.exit(1 if failed else 0)
