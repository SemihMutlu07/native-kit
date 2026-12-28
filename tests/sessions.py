"""Who has a tab, how a request is called off, and what a session leaves behind.

human     While the handoff window is shown nothing but reads, handoff and close work on that tab.
closed    A person closing that window gives the tab back, still loaded, with handoff.closed.
cancel    A cancel answers a waiting request, a running one and an unread one at once, and frees the lane.
acts      A cancelled action says how far it got, and does nothing more.
flood     Cancels for finished, unknown and wrongly typed ids change nothing. Each request answers once.
scene     A queued Scene request is cancelled. A running one finishes and says so.
mcp       notifications/cancelled does the same over MCP.
profiles  A profile belongs to one process. It can be listed, and removed once nobody has it.
crash     A page whose process ends answers what waits on it at once. It works again after a reload, and
          no other tab notices.
embedded  An app that uses the library calls dormer_shutdown for the same, with a window shown to a person.
pictures  A PNG that save wrote without output goes with its tab, or with the process.
leave     End of input, SIGTERM and SIGINT dispose of every tab: no staged upload, no partial download.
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


def cancel():
    with site() as url, Session() as s:
        s.ok('preview_open',url=url,tabId='a')
        cancelled = ('cancelled',None)
        # Running, one of each kind that waits in WebKit. The next command gets its own answer.
        for name, args in [('preview_wait_for',dict(condition='selector',value='#never',timeoutMs=20000)),
                ('preview_evaluate',dict(expression='new Promise(r=>setTimeout(()=>r("late"),500))',timeoutMs=20000)),
                ('preview_navigate',dict(url=url+'slow',timeoutMs=20000)),('preview_snapshot',{})]:
            if name=='preview_snapshot': s.start('preview_evaluate',tabId='a',expression='(()=>{const e=Date.now()+600;while(Date.now()<e);})()',ident='busy')
            running = s.start(name,tabId='a',**args)
            time.sleep(.15)
            start = time.monotonic()
            s.cancel(running)
            assert code(s.answer(running,3))==cancelled, name
            assert time.monotonic()-start<.4, f'{name} took {time.monotonic()-start:.2f} s'
            if name=='preview_snapshot': s.answer('busy')
            assert s.value('new Promise(r=>setTimeout(()=>r("next"),700))',tabId='a')=='next', name
        # A new wait is not the old one: it holds although the first one never did.
        old = s.start('preview_wait_for',tabId='a',condition='selector',value='#never')
        s.cancel(old)
        assert code(s.answer(old,2))==cancelled
        s.value("setTimeout(()=>document.body.id='now',300)",tabId='a')
        s.ok('preview_wait_for',tabId='a',condition='selector',value='#now',timeoutMs=3000)
        # An open that is called off leaves no tab.
        opening = s.start('preview_open',tabId='b',url=url+'slow')
        time.sleep(.2)
        s.cancel(opening)
        assert code(s.answer(opening,2))==cancelled
        s.ok('preview_open',tabId='b',url='about:blank')
        # 32 outstanding, more lines behind them. One line, its request and its cancel, arrive together.
        stuck = [s.start('preview_evaluate',tabId='a',expression=BUSY if not n else f'window.ran={n}',timeoutMs=20000) for n in range(40)]
        time.sleep(.2)
        s.cancel(stuck[20],stuck[39])
        for ident in (stuck[20],stuck[39]): assert code(s.answer(ident,1))==cancelled, 'not while the session is full'
        s.cancel(stuck[0])
        assert code(s.answer(stuck[0],1))==cancelled
        values = [s.answer(ident)['value'] for ident in stuck[1:39] if ident!=stuck[20]]
        assert values==[n for n in range(1,39) if n!=20], values
        assert s.value('ran',tabId='a')==38
        # An untagged request holds back what follows, but not a cancel.
        running = s.start('preview_wait_for',tabId='a',condition='selector',value='#never')
        s.write(dict(name='preview_wait_for',arguments=dict(tabId='b',condition='selector',value='#never',timeoutMs=1500)))
        behind = s.start('preview_evaluate',tabId='b',expression='window.ran=1')
        time.sleep(.2)
        s.cancel(running,behind)
        assert code(s.answer(running,.8))==code(s.answer(behind,.8))==cancelled
        assert s.answer(None,3)['code']=='timeout'
        assert s.value('typeof ran',tabId='b')=='undefined'
        s.quiet()


def acts():
    with Session() as s:
        s.ok('preview_open',url='about:blank')
        def page(html='<button id=b onclick=hits++>Go</button>'): s.value('(()=>{window.hits=0;document.body.innerHTML='+json.dumps(html)+'})()')
        def calling(wait, **args):
            acting = s.start('preview_act',action='click',**args)
            time.sleep(wait)
            s.cancel(acting)
            return code(s.answer(acting,2))
        click = dict(locator='#b')
        # In its lane.
        page()
        blocker = s.start('preview_evaluate',expression=BUSY)
        assert calling(.1,**click)==('cancelled','cancelled')
        s.cancel(blocker)
        s.answer(blocker,2)
        assert s.value('hits')==0
        # Sent, while its result is awaited.
        never = dict(condition='selector',value='#never',timeoutMs=20000)
        for native in (False,True):
            page()
            assert calling(.6,native=native,expect=never,**click)==('cancelled','dispatched'), native
            assert s.value('hits')==1, native
        # Under way. A native event is not sent after the cancel. A scripted one cannot be known, but a
        # target that turns up later is left alone.
        for native, outcome in ((True,'failed'),(False,'ambiguous')):
            page('')
            assert calling(.3,native=native,timeoutMs=20000,**click)==('cancelled',outcome), native
            page()
            time.sleep(.4)
            assert s.value('hits')==0, native
        s.quiet()


def flood():
    with Session() as s:
        s.ok('preview_open',url='about:blank')
        number, text = s.start('preview_wait_for',ident=7,condition='selector',value='#never',timeoutMs=1500), s.start('preview_status',ident='x')
        s.cancel('7','r1',99,'',True,None,[7],{'id':7},7.5,-7)
        assert s.answer(number)['code']=='timeout' and s.answer(text)['url']=='about:blank'
        s.quiet()
        # Page text and an argument that look like a cancel are only text.
        held = s.start('preview_wait_for',condition='selector',value='#never',timeoutMs=700)
        s.write(dict(v=2,id='t',name='preview_status',cancel=held,arguments={}),dict(v=2,id='u',name='preview_status',arguments=dict(tabId=json.dumps(dict(v=2,cancel=held)))))
        assert s.answer(held)['code']=='timeout'
        assert 'error' not in s.answer('t') and s.answer('u')['error']
        # A wrong version is refused as before.
        s.write(dict(v=3,cancel=7))
        assert s.answer(None)['code']=='invalid_arguments'
        # Each request is cancelled as it is answered. It answers once, either way.
        for n in range(300):
            ident, request = s.request('preview_status',{},n)
            s.write(request,dict(v=2,cancel=n),dict(v=2,cancel=n))
        for n in range(300): assert s.answer(n).get('code') in (None,'cancelled')
        running = s.start('preview_evaluate',expression=BUSY)
        s.cancel(*range(20000))
        s.cancel(running)
        assert s.answer(running,5)['code']=='cancelled'
        # An id can be used again.
        assert s.answer(s.start('preview_status',ident=running))['url']=='about:blank'
        s.quiet()


def scene():
    with Session() as s:
        for tab in 'ab': s.ok('preview_open',tabId=tab,url='about:blank',backend='scene')
        s.value("(()=>{document.body.innerHTML='<button id=b>Go</button>';window.hits=0;document.getElementById('b').onclick=()=>hits++})()",tabId='b')
        spin = '(()=>{const e=Date.now()+90;while(Date.now()<e);return 5})()'
        # One Scene thread: the act waits there behind the other tab, though it is first in its own lane.
        running = [s.start('preview_evaluate',tabId='a',expression=spin) for _ in range(6)]
        waiting = s.start('preview_wait_for',tabId='a',condition='selector',value='#never',timeoutMs=9000)
        act = s.start('preview_act',tabId='b',action='click',locator='#b')
        queued = s.start('preview_evaluate',tabId='b',expression='hits=9')
        s.cancel(act,queued)
        told, later = s.answer(act,3), s.answer(queued,3)
        hits = s.value('hits',tabId='b')
        assert later['code']=='cancelled'
        assert (code(told),hits) in [(('cancelled','cancelled'),0),((None,'dispatched'),1)], (told,hits)
        for ident in running: s.answer(ident)
        s.cancel(waiting)
        assert s.answer(waiting,1)['code']=='cancelled'
        s.ok('preview_status',tabId='a')
        s.quiet()


def mcp():
    with Session('mcp') as s:
        s.ok('preview_open',url='about:blank')
        running = s.start('preview_wait_for',condition='selector',value='#never',ident=5)
        waiting = s.start('preview_act',action='click',x=1,y=1)
        s.cancel('5',waiting,5)
        assert code(s.answer(waiting,2))==('cancelled','cancelled')
        assert code(s.answer(running,2))==('cancelled',None)
        s.write(dict(jsonrpc='2.0',method='notifications/cancelled'),dict(jsonrpc='2.0',method='notifications/cancelled',params=[5]))
        assert s.value('1')==1
        s.quiet()


def profiles():
    with profile() as own, Session() as a, Session() as b:
        a.ok('preview_open',url='about:blank',profile=own)
        a.ok('preview_open',url='about:blank',profile=own.upper(),tabId='two')
        assert own in a.ok('preview_profiles')['profiles']
        for spelled in (own,own.upper()):
            assert b.call('preview_open',url='about:blank',profile=spelled)['code']=='profile_in_use'
            for s in (a,b): assert s.call('preview_profiles',remove=spelled)['code']=='profile_in_use'
        waiting = b.start('preview_open',url='about:blank',profile=own)
        b.cancel(waiting)
        assert b.answer(waiting,.5)['code']=='cancelled'
        assert b.call('preview_status')['code']=='unknown_tab'
        for odd in ['','..','../'+own,own+'/..',own+'\n',' '+own,'{'+own+'}',own[:-1],own.replace('-',''),'*','/',7,None,[own]]:
            assert b.call('preview_profiles',remove=odd)['code']=='invalid_arguments', odd
        a.ok('preview_close')
        assert b.call('preview_open',url='about:blank',profile=own)['code']=='profile_in_use', 'the second tab still has it'
        a.ok('preview_close',tabId='two')
        # WebKit takes two seconds to write what a page saved. The next process waits for that and then gets the profile.
        start = time.monotonic()
        b.ok('preview_open',url='about:blank',profile=own)
        assert time.monotonic()-start>2.5, 'the profile was read before what its pages saved could be on disk'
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


def crash():
    # WebKit's selector parser runs out of stack, as a hostile page can have it do.
    die = "document.querySelector(':is('.repeat(60000)+'b'+')'.repeat(60000))"
    with tempfile.TemporaryDirectory() as root, Session() as s:
        (Path(root)/'index.html').write_text('<title>Here</title><button id=b>Go</button>')
        assert s.ok('preview_open',url='kit://app/index.html',root=root)['crashed'] is False
        s.ok('preview_open',url='about:blank',tabId='other')
        s.value('window.kept=7',tabId='other')
        never = dict(condition='text',value='never',timeoutMs=20000)
        waiting = [('preview_evaluate',dict(expression=BUSY,timeoutMs=20000),None),('preview_wait_for',never,None),
            ('preview_act',dict(action='click',locator='#b',expect=never),'ambiguous'),
            ('preview_act',dict(action='click',locator='#none',timeoutMs=20000),'ambiguous'),
            ('preview_act',dict(action='press_key',key='Tab',locator='#none',timeoutMs=20000),'failed'),
            ('preview_act',dict(action='click',locator='#die',native=True,expect=never),'ambiguous'),
            ('preview_act',dict(action='click',locator='#die',native=False),'ambiguous'),
            ('preview_evaluate',dict(expression=die),None)]
        for turn, (name, args, outcome) in enumerate(waiting):
            s.ok('preview_events')
            if args.get('locator')=='#die': s.value("(()=>{document.body.innerHTML='<button id=die>End</button>';document.getElementById('die').onclick=()=>{"+die+"}})()")
            elif args.get('expression')!=die: s.value('setTimeout(()=>{'+die+'},300)')
            start = time.monotonic()
            first = s.start(name,**args)
            # What is queued behind it finds the page gone.
            second = s.start('preview_act',action='click',locator='#b')
            answer = s.answer(first,within=10)
            assert code(answer)==('process_terminated',outcome), (name,answer)
            assert code(s.answer(second))==('process_terminated','rejected')
            assert time.monotonic()-start<8, f'{name} took {time.monotonic()-start:.1f} s'
            assert s.ok('preview_status')['crashed'] is True
            for tool, more in [('preview_evaluate',dict(expression='1')),('preview_snapshot',{}),('preview_capture',{}),('preview_wait_for',never),
                    ('scene_query',{}),('scene_audit',{}),('scene_render',{}),('preview_back',{}),('preview_resize',dict(width=300,height=300)),('preview_cookies',{})]:
                refused = s.call(tool,**more)
                assert code(refused)==('process_terminated',None), (tool,refused)
            assert [e['type'] for e in s.ok('preview_events')['events']].count('process.terminated')==1
            assert s.value('window.kept',tabId='other')==7 and s.ok('preview_status',tabId='other')['crashed'] is False
            # A load that is refused brings nothing back.
            assert 'error' in s.call('preview_navigate',url='https://example.invalid/')
            assert s.ok('preview_status')['crashed'] is True
            back = s.ok('preview_navigate',url='kit://app/index.html') if turn%2 else s.ok('preview_reload')
            assert back['crashed'] is False and s.value('document.title')=='Here', back
            acted = s.ok('preview_act',action='click',locator='#b')
            assert acted['outcome']=='dispatched' and s.ok('scene_query',selector='#b')['nodes'], acted
        s.value('setTimeout(()=>{'+die+'},100)')
        time.sleep(1.5)
        assert s.ok('preview_status')['crashed'] is True, 'nothing was asked of the page when it went'
        s.ok('preview_close')


def leave():
    with site() as url, tempfile.TemporaryDirectory() as directory:
        root, saved = Path(directory).resolve()/'root', Path(directory).resolve()/'saved'
        root.mkdir()
        saved.mkdir()
        # The host stages a copy in a folder of its own under the user's temporary folder.
        name = uuid.uuid4().hex+'.txt'
        (root/'index.html').write_text('<!doctype html><input type=file id=f>')
        (root/name).write_text('private')
        staged = lambda: [path for path in Path(os.confstr(65537)).glob('*/'+name)]
        def opened(s): s.ok('preview_open',url='kit://app/index.html',root=str(root),uploadRoot=str(root))
        for ending in (None,'closed',signal.SIGTERM,signal.SIGINT):
            with Session() as s:
                opened(s)
                s.ok('preview_act',action='upload_file',locator='#f',path=name)
                s.ok('preview_open',tabId='d',url=url,downloadDirectory=str(saved))
                s.ok('preview_act',tabId='d',action='click',locator='#save')
                end = time.monotonic()+5
                while not (any(saved.iterdir()) and staged()) and time.monotonic()<end: time.sleep(.05)
                assert any(saved.iterdir()) and staged(), 'nothing to clean up'
                start = time.monotonic()
                if ending is None: s.process.stdin.close()
                elif ending=='closed':
                    ending = None
                    s.start('preview_close',tabId='d')
                    s.process.stdin.close()
                else:
                    # Queued work is not waited for.
                    for _ in range(3): s.start('preview_evaluate',expression=BUSY,timeoutMs=20000)
                    time.sleep(.1)
                    s.process.send_signal(ending)
                assert s.process.wait(timeout=8)==(-ending if ending else 0), s.process.returncode
                assert time.monotonic()-start<4, f'{ending} took {time.monotonic()-start:.1f} s'
            assert not staged(), f'{ending} left a staged upload'
            assert not list(saved.iterdir()), f'{ending} left a partial download'
        # During the upload itself, at any point of it.
        for wait in (0,.01,.03,.06,.1):
            with Session() as s:
                opened(s)
                s.start('preview_act',action='upload_file',locator='#f',path=name)
                time.sleep(wait)
                s.process.send_signal(signal.SIGTERM)
                assert s.process.wait(timeout=5)==-signal.SIGTERM
            assert not staged(), f'left a staged upload after {wait} s'
        # A client that dies with a request open takes both ends with it.
        with subprocess.Popen([CLI,'session'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as gone:
            def tell(name, **args): print(json.dumps(dict(name=name,arguments=args)),file=gone.stdin,flush=True)
            for tool, args in [('preview_open',dict(url='kit://app/index.html',root=str(root),uploadRoot=str(root))),
                    ('preview_act',dict(action='upload_file',locator='#f',path=name))]:
                tell(tool,**args)
                assert 'error' not in json.loads(gone.stdout.readline())
            assert staged(), 'nothing to clean up'
            tell('preview_evaluate',expression='new Promise(done=>setTimeout(done,300))')
            gone.stdout.close()
            gone.stdin.close()
            gone.wait(timeout=6)
        assert not staged(), 'a dead client left a staged upload'
        # A client that reads nothing cannot hold the process.
        with subprocess.Popen([CLI,'session'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as stuck:
            stuck.stdin.write(''.join(json.dumps(dict(v=2,id='x'*900,name='preview_status',arguments={}))+'\n' for _ in range(400)))
            stuck.stdin.flush()
            time.sleep(.5)
            stuck.send_signal(signal.SIGTERM)
            assert stuck.wait(timeout=6)==-signal.SIGTERM


TEMPORARY = Path(os.confstr(65537))


EMBEDDED = r'''
import ctypes, json, pathlib, sys, threading, time
lib = ctypes.CDLL(sys.argv[1])
url, root, saved, name, own = sys.argv[2:]
lib.dormer_call.restype = lib.dormer_shutdown.restype = ctypes.c_uint64
def call(tool, code=None, **args):
    tool, args, out = tool.encode(), json.dumps(args).encode(), ctypes.create_string_buffer(1<<20)
    size = lib.dormer_call(tool,ctypes.c_size_t(len(tool)),args,ctypes.c_size_t(len(args)),out,ctypes.c_size_t(1<<20))
    result = json.loads(out.raw[:size])
    assert result.get('code')==code, result
    return result
call('preview_open',url='about:blank')
call('preview_close')
try:
    call('preview_open',url='kit://app/index.html',root=root,uploadRoot=root)
    call('preview_act',action='upload_file',locator='#f',path=name)
    call('preview_open',tabId='d',url=url,downloadDirectory=saved)
    call('preview_act',tabId='d',action='click',locator='#save')
    call('preview_open',tabId='s',url='about:blank',backend='scene')
    pictures = [pathlib.Path(call('preview_snapshot',tabId=tab,save=True)['screenshotPath']) for tab in ('d','s')]
    end = time.monotonic()+5
    while not any(pathlib.Path(saved).iterdir()) and time.monotonic()<end: call('preview_wait_for',tabId='d',condition='selector',value='body')
    staged = lambda: [*pathlib.Path(saved).iterdir(),*pathlib.Path(TEMPORARY).glob('*/'+name),*(p for p in pictures if p.exists())]
    assert len(staged())==4, staged()
    call('preview_open',tabId='p',url='about:blank',profile=own)
    told = []
    def away(): lib.blood_thread_enter(); told.append(lib.dormer_shutdown()); lib.blood_thread_leave()
    other = threading.Thread(target=away)
    other.start()
    other.join()
    assert told==[0] and len(staged())==4, (told,staged())
    assert call('preview_handoff',tabId='p',show=True)['visible']
    start = time.monotonic()
    assert lib.dormer_shutdown()==1
    took = time.monotonic()-start
    assert took<2.5 and not staged(), (took,staged())
    for tab in ('default','d','s','p'): call('preview_status',code='unknown_tab',tabId=tab)
    assert lib.dormer_shutdown()==1
    call('preview_open',url='about:blank')
    assert call('preview_evaluate',expression='6*7')['value']==42 and lib.dormer_shutdown()==1
finally:
    lib.dormer_shutdown()
    # Its store belongs to this program, not to dormer.
    call('preview_profiles',remove=own)
'''


def embedded():
    with site() as url, tempfile.TemporaryDirectory() as directory:
        root, saved, name = Path(directory).resolve()/'root', Path(directory).resolve()/'saved', uuid.uuid4().hex+'.txt'
        root.mkdir()
        saved.mkdir()
        (root/'index.html').write_text('<!doctype html><input type=file id=f>')
        (root/name).write_text('private')
        done = subprocess.run([sys.executable,'-c',EMBEDDED.replace('TEMPORARY',repr(str(TEMPORARY))),LIB,url,root,saved,name,str(uuid.uuid4())],
            stderr=subprocess.PIPE,text=True,timeout=60)
        assert done.returncode==0, done.stderr[-600:]


def pictures():
    for backend in ('wk','scene'):
        for ending in ('close','end',signal.SIGTERM):
            with Session() as s:
                for tab in 'ab': s.ok('preview_open',tabId=tab,url='about:blank',backend=backend,width=80,height=60)
                paths = [Path(s.ok('preview_snapshot',tabId=tab,save=True)['screenshotPath']) for tab in 'aab']
                assert all(path.parent==TEMPORARY.resolve() or path.parent==TEMPORARY for path in paths), paths
                assert len(set(paths))==3 and all(path.read_bytes().startswith(b'\x89PNG') for path in paths), paths
                s.call('preview_snapshot',tabId='none',save=True)
                if ending=='close':
                    s.ok('preview_close',tabId='a')
                    assert [path.exists() for path in paths]==[False,False,True], paths
                    s.ok('preview_close',tabId='b')
                    assert not paths[2].exists(), paths
                elif ending=='end': s.process.stdin.close()
                else: s.process.send_signal(ending)
                if ending!='close': s.process.wait(timeout=8)
            assert not any(path.exists() for path in paths), f'{backend} {ending} left a picture'
        # A file the caller named is the caller's.
        with tempfile.TemporaryDirectory() as directory, Session() as s:
            kept = Path(directory)/'kept.png'
            s.ok('preview_open',url='about:blank',backend=backend)
            s.ok('preview_snapshot',save=True,output=str(kept))
            s.ok('preview_close')
            assert kept.exists()


if __name__=='__main__':
    failed = False
    for case in (human,closed,cancel,acts,flood,scene,mcp,profiles,crash,embedded,pictures,leave):
        if sys.argv[1:] and case.__name__ not in sys.argv[1:]: continue
        problem = None
        try: case()
        except (AssertionError,KeyError,TypeError,OSError,subprocess.SubprocessError) as raised: problem = f'{type(raised).__name__}: {raised}'
        print(f"{case.__name__:8} {'FAIL  '+problem[:300] if problem else 'pass'}",flush=True)
        failed |= bool(problem)
    sys.exit(1 if failed else 0)
