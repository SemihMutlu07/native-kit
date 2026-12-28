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
        """The harm that the library inside the session saw since the last call."""
        time.sleep(.05)
        return [line for line in self.log.read().split('\n')[:-1] if not line.startswith('session clipboard')]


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


PICKERS = {
    'select': f'<select id=b {WIDE}><option>a<option>b</select>',
    'date': f'<input type=date id=b {WIDE}>',
    'colour': f'<input type=color id=b {WIDE}>',
    'suggestions': f'<input list=l id=b {WIDE}><datalist id=l><option value=aa><option value=ab></datalist>',
    'validation': f'<form><input required><button id=b {WIDE}>Go</button></form>',
    'date script': f'<input type=date id=s><button id=b {WIDE} onclick="s.showPicker()">Go</button>',
    'colour script': f'<input type=color id=s><button id=b {WIDE} onclick="s.showPicker()">Go</button>',
    'select script': f'<select id=s><option>a</select><button id=b {WIDE} onclick="s.showPicker()">Go</button>',
    'file': f'<input type=file id=b {WIDE}>',
    'read': f'<button id=b {WIDE} onclick="navigator.clipboard.readText()">Go</button>',
    'paste': f'<textarea id=t></textarea><button id=b {WIDE} onclick="t.focus();document.execCommand(\'paste\')">Go</button>',
    'share': f'<button id=b {WIDE} onclick="navigator.share({{url:location.href}})">Go</button>',
    'screen': f'<button id=b {WIDE} onclick="navigator.mediaDevices.getDisplayMedia()">Go</button>',
    'dialogs': f'<button id=b {WIDE} onclick="alert(1);confirm(2);prompt(3)">Go</button>',
}


def pickers(call, url, pages):
    """Each control that WebKit gives a menu, a panel or a bubble. None may appear or stop the session."""
    for name, body in PICKERS.items():
        pages['/picker'] = (200,{},'<!doctype html>'+body)
        for options in [{},dict(offscreen=True)]:
            with watched(call):
                call.ok('preview_open',url=url+'/picker',**options)
                call.act('click',native=True)
                if name=='suggestions':
                    call.act('type',text='a')
                    call.act('press_key',key='ArrowDown')
                time.sleep(.3)
                assert call.value('6*7')==42
                call.ok('preview_close')
            assert call.notes()==[], (name,options)


def work(call, url, pages, root):
    """The rest of what a tab does, in one go."""
    pages['/work'] = (200,{},f'''<!doctype html><title>Work</title><button id=b {WIDE}>Go</button><input id=i>
        <input type=file id=f><a id=p href=/next target=_blank>Popup</a><br><a id=d href=/data download>Save</a>
        <div style="height:3000px"></div><script>let hits=[];for(const t of ['click','keydown','mousemove','wheel'])
        addEventListener(t,e=>hits.push(t+e.isTrusted),true)</script>''')
    pages['/next'] = (200,{},'<!doctype html>Next')
    pages['/data'] = (200,{'Content-Type':'application/octet-stream'},b'data')
    (root/'up.txt').write_text('up')
    for options in [{},dict(offscreen=True)]:
        with watched(call):
            call.ok('preview_open',url=url+'/work',popups=True,lockOrigin=True,uploadRoot=str(root),downloadDirectory=str(root),**options)
            call.act('click',native=False)
            call.act('click',native=True)
            call.act('double_click',native=True)
            call.act('right_click')
            call.act('type',locator='#i',text='words')
            call.act('press_key',locator='#i',key='Enter')
            call.act('press_key',locator='#i',key='Escape')
            call.act('hover')
            call.act('hover',native=True)
            call.ok('preview_act',action='scroll',deltaY=200,native=True)
            call.act('upload_file',locator='#f',path='up.txt')
            call.act('click',locator='#d')
            assert Path(call.event('download.finished')['path']).read_bytes()==b'data'
            call.act('click',locator='#p')
            popup = call.event('popup.opened')['tabId']
            call.ok('preview_capture',tabId=popup)
            call.ok('preview_close',tabId=popup)
            hits = call.value('hits')
            assert {'clickfalse','clicktrue','keydowntrue','wheeltrue'}<=set(hits), hits
            call.ok('preview_capture')
            call.ok('preview_navigate',url=url+'/next')
            call.ok('preview_back')
            call.ok('preview_resize',width=500,height=400)
            call.ok('preview_close')
        assert call.notes()==[]


def main():
    pages = {}
    with tempfile.TemporaryDirectory() as directory, site(pages) as (url,_):
        root = Path(directory).resolve()
        for case in (pickers,work):
            with Session() as call: case(call,url,pages,*([root] if case is work else []))
            print(f'{case.__name__:8} pass')


if __name__=='__main__':
    sys.exit(main())
