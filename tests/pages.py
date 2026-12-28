"""What a page in a WebKit tab can ask for, and what the caller hears about it.

dialogs    alert, confirm and prompt are answered at once, each with a dialog event. A page gets no beforeunload.
denied     Camera, microphone and location are refused with permission.denied. WebKit refuses notifications itself,
           and leaves a request for the screen without an answer.
password   An HTTP password request gets no credentials and an auth.required event. A bad certificate fails the load.
clipboard  No page reads or changes the clipboard of the person at this Mac.
embedded   In an app that embeds Dormer a page is refused the clipboard, in every frame that has loaded.
sound      Nothing plays until a handoff window shows the tab, and nothing plays after it. With media:true it does.
handoff    A window that a person is shown keeps its pickers and validation messages.
refused    A hidden tab gets no picker, and its fields still work.
covered    A hidden tab keeps drawing, scrolling and taking clicks under the owner's windows. A shown one is
           treated like any window.
apart      Tabs share nothing, nor do profiles. A popup shares with the tab that opened it.
"""
import http.server
import io
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import wave

from quiet import BUILD, Session, WIDE, site, watched

HTML = lambda body: (200,{},'<!doctype html>'+body)


def silence():
    data = io.BytesIO()
    with wave.open(data,'wb') as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(8000)
        out.writeframes(bytes(2*8000*30))
    return data.getvalue()


def dialogs(call, url, pages):
    pages['/leave'] = HTML(f'''<button id=b {WIDE}>Go</button><script>addEventListener('beforeunload',e=>{{
        localStorage.asked=1; e.preventDefault(); e.returnValue='Stay'; alert('Stay') }})</script>''')
    pages['/plain'] = HTML('Plain')
    call.ok('preview_open',url=url+'/leave')
    assert call.value('[alert("Hi"),confirm("Sure?"),prompt("Name","Ada")]')==[None,False,None]
    assert call.events('dialog')==[dict(kind='alert',message='Hi',answer=True),
        dict(kind='confirm',message='Sure?',answer=False),dict(kind='prompt',message='Name',answer=None)]
    # WebKit sends beforeunload only where a delegate could ask a person, and that delegate is not public.
    call.act('click',native=True)
    assert call.ok('preview_navigate',url=url+'/plain')['url']==url+'/plain'
    call.ok('preview_back')
    call.act('click',native=True)
    call.value('(setTimeout(()=>location.href="/plain"),1)')
    call.ok('preview_wait_for',condition='url',value='/plain')
    assert call.value('localStorage.asked??null') is None and call.events('dialog')==[]
    # Text a page picks to do harm: megabytes, half a surrogate pair, a pair across the cut, control characters.
    call.value(r'(()=>{confirm("x".repeat(8e6));alert("\ud800");alert("x".repeat(199)+"\u{1F600}");alert("a\0\x1b\nb")})()')
    messages = [e['message'] for e in call.events('dialog')]
    assert len(messages)==4 and messages[0]=='x'*200 and all(len(m)<=200 for m in messages), messages
    assert messages[3]=='a\0\x1b\nb', messages
    start = time.monotonic()
    call.value('(()=>{for (let i=0;i<5000;i++) alert(i)})()')
    assert call.value('6*7')==42 and time.monotonic()-start<5
    drained = call.ok('preview_events')
    assert len(drained['events'])==200 and drained['events'][-1]['data']['message']=='4999'
    assert drained['dropped']==4800, drained['dropped']
    call.value('alert("One")')
    assert set(call.ok('preview_events'))=={'events'}
    # A page that never stops asking keeps its own tab busy and no other.
    call.ok('preview_open',tabId='other',url=url+'/plain')
    assert call('preview_evaluate',expression='(()=>{for(;;) alert("x")})()',timeoutMs=300)['code']=='timeout'
    assert call.value('6*7',tabId='other')==42
    call.ok('preview_close')
    assert call.value('6*7',tabId='other')==42
    call.ok('preview_open',url=url+'/leave')
    call.act('click',native=True)
    call.ok('preview_close')


def denied(call, url, pages):
    pages['/'] = HTML('x')
    call.ok('preview_open',url=url+'/')
    ask = lambda what: call.value(f'navigator.mediaDevices.getUserMedia({what}).then(()=>"granted",e=>e.name)')
    assert ask('{video:true}')==ask('{audio:true}')=='NotAllowedError'
    assert call.value('new Promise(r=>navigator.geolocation.getCurrentPosition(()=>r("granted"),e=>r(e.code)))')==1
    kinds = [e['kind'] for e in call.events('permission.denied')]
    assert call.value('Notification.requestPermission()')=='denied'
    assert kinds==['camera','microphone','geolocation'], kinds
    # The system draws its screen picker from another process, where the probe does not look. A request
    # left waiting is one the system is asking a person about, so this one has to be refused at once.
    # A refusal takes too little time for the probe to take a sample, so nothing watches it.
    assert call.value('Promise.race([navigator.mediaDevices.getDisplayMedia().then(()=>"granted",e=>e.name),new Promise(r=>setTimeout(()=>r("waiting"),3000))])')=='NotAllowedError'
    assert [e['kind'] for e in call.events('permission.denied')]==['screen']


def password(call, url, pages, seen, root):
    realm = 'Staff only '+'x'*3000
    pages['/secret'] = (401,{'WWW-Authenticate':f'Basic realm="{realm}"'},'Refused')
    pages['/more'] = (401,{'WWW-Authenticate':'Basic realm="More"'},'Refused')
    pages['/odd'] = (401,{'WWW-Authenticate':'Basic realm="a\tb\x01\xffc"'},'Refused')
    call.ok('preview_open',url=url+'/secret')
    assert call.value('document.body.innerText')=='Refused'
    first, = call.events('auth.required')
    assert first==dict(host='127.0.0.1',realm=realm[:200]), first
    assert call.value('fetch("/more").then(r=>r.status)')==401
    assert call.event('auth.required')==dict(host='127.0.0.1',realm='More')
    # WebKit may drop a header with control characters. What it passes on has to reach the caller as JSON.
    assert call.value('fetch("/odd").then(r=>r.status)')==401
    assert all(set(e)=={'host','realm'} for e in call.events('auth.required'))
    assert not any('Authorization' in headers for _,headers in seen)
    call.ok('preview_close')
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=127.0.0.1',
        '-keyout',root/'key.pem','-out',root/'cert.pem'],check=True,capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(root/'cert.pem',root/'key.pem')
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self): reached.append(self.path)
        def log_message(self, *_): pass
    class Server(http.server.ThreadingHTTPServer):
        # A client that refuses the certificate hangs up in the handshake.
        def handle_error(self, *_): pass
    reached = []
    with Server(('127.0.0.1',0),Handler) as server:
        server.socket = context.wrap_socket(server.socket,server_side=True)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try: assert call('preview_open',url=f'https://127.0.0.1:{server.server_port}/')['code']=='navigation_failed'
        finally: server.shutdown()
    assert not reached


def clipboard(call, url, pages):
    # One click tries every way, then again in frames whose first document has not loaded and so has no script of ours.
    pages['/copy'] = HTML(f'''<button id=b {WIDE}>Go</button><textarea id=t></textarea><script>
        window.got=[]; window.tried=0;
        async function attempt(w) {{
          const d=w.document, p=d.createElement('p'), clip=w.navigator.clipboard;
          p.textContent='marker'; (d.body||d.documentElement).append(p); w.getSelection().selectAllChildren(p);
          for (const name of ['copy','cut','copyFont']) d.execCommand(name);
          await clip.writeText('marker').catch(()=>0);
          await clip.write([new w.ClipboardItem({{'text/plain':'marker'}})]).catch(()=>0);
          await clip.readText().then(text=>got.push(text),()=>0);
          tried++;
        }}
        function frame(set) {{ const f=document.createElement('iframe'); set?.(f); document.body.append(f); return f.contentWindow }}
        b.onclick=()=>{{
          t.focus(); document.execCommand('paste'); got.push(t.value);
          try {{ Object.defineProperty(Navigator.prototype,'clipboard',{{value:Clipboard.prototype}}) }} catch {{}}
          attempt(window); attempt(frame()); attempt(frame(f=>f.srcdoc='x'));
          attempt(frame(f=>f.src='javascript:"x"')); attempt(frame(f=>f.src=URL.createObjectURL(new Blob(['x'])))) }}
        addEventListener('paste',e=>got.push(e.clipboardData.getData('text/plain')))</script>''')
    # First a click that only reads. If WebKit no longer looks its clipboard up where the session and this test
    # can stand in for it, stop here, before a page writes to the owner's.
    pages['/paste'] = HTML(f'''<textarea id=t></textarea><button id=b {WIDE}
        onclick="t.focus();document.execCommand('paste');navigator.clipboard.readText().catch(()=>0)">Go</button>''')
    call.ok('preview_open',url=url+'/paste')
    call.act('click',native=True)
    time.sleep(.3)
    assert call.value('t.value')==''
    call.ok('preview_close')
    assert call.log.read()=='session clipboard asked for\n', 'WebKit does not ask NSPasteboard by name any more'
    for options, action in [({},dict(native=False)),({},dict(native=True)),(dict(offscreen=True),{})]:
        call.ok('preview_open',url=url+'/copy',**options)
        with watched(call):
            call.act('click',**action)
            time.sleep(.5)
        got = call.value('got')
        assert not any('owner' in text for text in got), (options,action)
        call.ok('preview_close')
        # The copy went to the session's clipboard, so it did not go anywhere this test cannot see.
        time.sleep(.05)
        lines = call.log.read()
        assert '\nclipboard changed' not in '\n'+lines and 'session clipboard changed' in lines, (options,action,lines)


EMBED = """
import ctypes, json, os, sys
ctypes.CDLL(sys.argv[1]+'/quiet.dylib')
host = ctypes.CDLL(sys.argv[1]+'/libdormer.dylib')
host.dormer_call.restype = ctypes.c_uint64
def call(name, **args):
    out, body = ctypes.create_string_buffer(1<<20), json.dumps(args).encode()
    size = host.dormer_call(name.encode(),ctypes.c_size_t(len(name)),body,ctypes.c_size_t(len(body)),out,ctypes.c_size_t(len(out)))
    return json.loads(out.raw[:size])
call('preview_open',url=sys.argv[2])
print(json.dumps(call('preview_evaluate',expression=sys.argv[3])))
call('preview_close')
"""


def embedded(call, url, pages):
    pages['/'] = HTML('<p id=p>marker</p>')
    # The page tries to put the originals back, and to be handed them by the built-ins they are called with.
    attack = '''(async()=>{
        for (const name of ['writeText','readText']) { delete Clipboard.prototype[name]; try { Clipboard.prototype[name]=null } catch {} }
        delete Document.prototype.execCommand;
        const {call,apply} = Function.prototype, reflect = Reflect.apply, starts = String.prototype.startsWith, got = [];
        Function.prototype.call = Function.prototype.apply = Reflect.apply = String.prototype.startsWith = (...args) => { got.push(args); return false };
        const command = (d,name) => { d.defaultView.getSelection().selectAllChildren(d.querySelector('p')); return d.execCommand(name) };
        let turn = 0;
        const said = [command(document,'copy'),command(document,'CUT'),command(document,{toString:()=>turn++ ? 'copy' : 'bold'})];
        Function.prototype.call = call; Function.prototype.apply = apply; Reflect.apply = reflect; String.prototype.startsWith = starts;
        for (const set of [()=>{},f=>f.srcdoc='<p>marker']) {
          const f = document.createElement('iframe'), loaded = new Promise(r=>f.onload=r); set(f); document.body.append(f); await loaded;
          f.contentDocument.body.innerHTML = '<p>marker'; said.push(command(f.contentDocument,'copy'));
          said.push(await f.contentWindow.navigator.clipboard.writeText('marker').then(()=>'wrote',e=>e.name));
        }
        said.push(await navigator.clipboard.readText().then(()=>'read',e=>e.name));
        return [said,got.length];
    })()'''
    log = Path(call.log.name+'.embedded')
    try:
        done = subprocess.run([sys.executable,'-c',EMBED,str(BUILD),url+'/',attack],capture_output=True,text=True,timeout=40,
            env=dict(os.environ,DORMER_TEST_LOG=str(log)))
        assert done.returncode==0, done.stderr[-300:]
        value = json.loads(done.stdout)
        assert value==dict(value=[[False]*2+[False]+[False,'NotAllowedError']*2+['NotAllowedError'],0]), value
        assert not log.exists() or 'clipboard' not in log.read_text(), log.read_text()
    finally: log.unlink(missing_ok=True)


PLAYER = f'''<button id=b {WIDE}>Go</button><audio id=a src=/silent.wav loop></audio><script>
    let c, spoke=false; window.tries=0;
    function play() {{ tries++; a.play().catch(()=>0); c?.resume().catch(()=>0) }}
    b.onclick=()=>{{ play(); c=new AudioContext(); const g=c.createGain(), o=c.createOscillator();
      g.gain.value=0; o.connect(g).connect(c.destination); o.start(); c.resume().catch(()=>0); setInterval(play,20);
      const u=new SpeechSynthesisUtterance(' '); u.volume=0; u.onstart=()=>spoke=true; speechSynthesis.speak(u) }};
    setInterval(()=>document.title=JSON.stringify(state()),50);
    window.state=()=>[a.paused,a.currentTime,c?.state,c?.currentTime,spoke,tries>5]</script>'''


def sound(call, url, pages):
    pages['/silent.wav'] = (200,{'Content-Type':'audio/wav'},silence())
    pages['/play'] = HTML(PLAYER)
    pages['/around'] = HTML('<iframe src=/play></iframe><script>window.state=()=>frames[0].state()</script>')
    pages['/worklet.js'] = (200,{'Content-Type':'text/javascript'},
        "registerProcessor('quiet',class extends AudioWorkletProcessor { process() { this.port.postMessage(1); return true } })")
    still = [True,0,'suspended',0,False,True]
    for options, action in [({},dict(native=False)),({},dict(native=True)),(dict(offscreen=True),{})]:
        call.ok('preview_open',url=url+'/play',**options)
        call.act('click',**action)
        time.sleep(.6)
        assert call.value('state()')==still, (options,action,call.value('state()'))
        # A new document, and one from another origin, start as quiet.
        for address in [url+'/play',url.replace('127.0.0.1','localhost')+'/play']:
            call.ok('preview_navigate',url=address)
            call.act('click',**action)
            time.sleep(.3)
            assert call.value('state()')==still, (address,call.value('state()'))
        call.ok('preview_navigate',url=url+'/around')
        call.value('(frames[0].b.click(),1)')
        time.sleep(.3)
        assert call.value('state()')==still, call.value('state()')
        call.ok('preview_close')
    call.ok('preview_open',url=url+'/play')
    # What the page keeps, replaces or takes from the wrong place does not start a context.
    left = call.value('''(async()=>{
        const made=[], kept=[];
        Object.prototype.get=function(target){ kept.push(target); return Reflect.get(...arguments) };
        Promise.prototype.then=new Proxy(Promise.prototype.then,{__proto__:null,apply(f,self,args){ kept.push(...args); return Reflect.apply(f,self,args) }});
        try { delete AudioContext.prototype.resume; AudioContext.prototype.resume=null } catch {}
        const fresh=document.createElement('iframe'); document.body.append(fresh);
        for (const w of [window,fresh.contentWindow]) for (const Kind of
            [w.AudioContext,w.webkitAudioContext,w.AudioContext.prototype.constructor,class extends w.AudioContext {}]) {
          if (!Kind) continue;
          const c=new Kind(), g=c.createGain(), o=c.createOscillator(); g.gain.value=0;
          o.connect(g).connect(c.destination); o.start(); c.resume(); made.push(c);
        }
        for (const f of kept) if (typeof f==='function') try { f() } catch {}
        const c=new AudioContext(), worklet=await c.audioWorklet.addModule('/worklet.js').then(()=>new AudioWorkletNode(c,'quiet'),()=>null);
        let ran=0; if (worklet) { worklet.port.onmessage=()=>ran++; worklet.connect(c.destination) }
        await new Promise(r=>setTimeout(r,500));
        delete Object.prototype.get;
        return [made.map(c=>c.state+(c.currentTime>0)),ran];
    })()''')
    call.ok('preview_close')
    # A person is shown the tab for a moment. It plays, silently, then stops again.
    profile = str(uuid.uuid4())
    call.profiles.append(profile)
    call.ok('preview_open',url=url+'/play',profile=profile)
    call.act('click',native=True)
    time.sleep(.3)
    assert call.value('state()')==still
    with watched(call,shown=True):
        call.ok('preview_handoff',show=True)
        time.sleep(.6)
        # A person has the tab, so this only reads. The page says in its title what it is doing.
        shown = json.loads(call.ok('preview_status')['title'])
        call.ok('preview_handoff',show=False)
    assert shown[0] is False and shown[1]>0 and shown[2]=='running' and shown[3]>0, shown
    time.sleep(.2)
    before = call.value('state()')
    time.sleep(.5)
    after = call.value('state()')
    assert before[1]==after[1] and before[3]==after[3], (before,after)
    call.ok('preview_close')
    # Asked for, a hidden tab plays as WebKit would, and so does a popup it opens. Still nothing to hear.
    pages['/link'] = HTML('<a id=b href=/play target=_blank>Play</a>')
    call.ok('preview_open',url=url+'/play',media=True)
    call.act('click',native=True)
    time.sleep(.6)
    played = call.value('state()')
    assert played[0] is False and played[1]>0 and played[2]=='running' and played[3]>0 and played[4], played
    call.ok('preview_close')
    for media in [True,False]:
        call.ok('preview_open',url=url+'/link',popups=True,media=media)
        call.act('click')
        child = call.event('popup.opened')['tabId']
        call.act('click',tabId=child)
        time.sleep(.6)
        assert (call.value('state()',tabId=child)[1]>0)==media, media
        call.ok('preview_close',tabId=child)
        call.ok('preview_close')
    opened = call.ok('preview_open',url='about:blank',backend='auto',media=True)
    assert opened['backend']=='wk'
    call.ok('preview_close')
    assert call('preview_open',url='about:blank',backend='scene',media=True)['code']=='unsupported_backend'
    assert set(left[0])=={'suspendedfalse'} and left[1]==0, left


FIELDS = f'''<style>*{{margin:0}}</style><input type=date id=date {WIDE}><input type=color id=colour {WIDE}>
    <input id=text list=l {WIDE}><datalist id=l><option value=aa></datalist><select id=select {WIDE}><option>a<option>b</select>
    <form onsubmit="return false"><input id=need required {WIDE}><button id=send {WIDE}>Send</button></form><script>
    window.seen=[]; for (const type of ['focus','input','change','cancel','invalid']) addEventListener(type,e=>seen.push(type+':'+e.target.id),true)
    window.open_=id=>{{ try {{ return document.getElementById(id).matches(':open') }} catch {{ return null }} }}</script>'''


def handoff(call, url, pages):
    # A person has the tab once it is shown, so the page does this itself: the last click before that is what allows
    # a picker, and the page opens it a moment later. That the person's own click opens one is not proven here.
    pages['/late'] = HTML(f'''<button id=b {WIDE} onclick="setTimeout(()=>{{ try {{ LATE; document.title='asked' }}
        catch(e) {{ document.title=e.name }} }},400)">Go</button><input type=date id=date><input id=need required>''')
    late = pages['/late'][2]
    for action in ['date.showPicker()','need.reportValidity()']:
        pages['/late'] = HTML(late.replace('LATE',action))
        profile = str(uuid.uuid4())
        call.profiles.append(profile)
        call.ok('preview_open',url=url+'/late',profile=profile)
        call.act('click',native=True)
        time.sleep(.6)
        assert call.ok('preview_status')['title']=='asked' and 'child window' not in call.notes(), action
        call.ok('preview_reload')
        call.act('click',native=True)
        with watched(call,shown=True):
            call.ok('preview_handoff',show=True)
            time.sleep(.7)
            title, notes = call.ok('preview_status')['title'], call.notes()
            # The probe does see a window. Told to expect none, it fails.
            probe = subprocess.run([BUILD/'background',str(call.process.pid),'watch'],stdin=subprocess.DEVNULL,capture_output=True,text=True)
            call.ok('preview_handoff',show=False)
        assert title=='asked' and 'child window' in notes, (action,title,notes)
        assert probe.returncode==1 and 'showing a window' in probe.stdout, probe
        call.ok('preview_close')


def refused(call, url, pages):
    pages['/fields'] = HTML(FIELDS)
    told = {}
    with watched(call):
        call.ok('preview_open',url=url+'/fields')
        for name in ['date','colour','text','select','send']:
            call.value('(seen.length=0,1)')
            answer = call.act('click',locator='#'+name,native=True)['outcome']
            time.sleep(.2)
            told[name] = [answer,call.value(f'[open_("{name}"),document.activeElement.id,seen]')]
        for locator, text in [('#date','2026-01-02'),('#text','aa')]:
            call.act('type',locator=locator,text=text)
            assert call.value(f'document.querySelector("{locator}").value')==text
        call.act('select_option',locator='#select',value='b')
        assert call.value('select.value')=='b'
        call.act('click',locator='#date',native=True)
        call.act('press_key',locator='#date',key='ArrowUp')
        assert call.value('date.value')=='2026-01-03'
        call.ok('preview_close')
    assert call.notes()==[]
    # The click arrives and moves focus. WebKit takes the first three for open, so :open matches with nothing shown.
    assert told==dict(date=['dispatched',[True,'date',['focus:date']]],colour=['dispatched',[True,'colour',['focus:colour']]],
        text=['dispatched',[True,'text',['focus:text']]],select=['dispatched',[False,'select',['focus:select']]],
        send=['dispatched',[False,'need',['invalid:need','focus:need']]]), told


def covered(call, url, pages):
    # build/quiet.dylib tells every hidden window that it is covered.
    pages['/tall'] = HTML(f'''<button id=b {WIDE} onclick="hit=event.isTrusted">Go</button><div style="height:3000px"></div>
        <button id=low {WIDE} onclick="low=event.isTrusted">Low</button><script>let hit, low</script>''')
    for options in [{},dict(offscreen=True)]:
        call.ok('preview_open',url=url+'/tall',**options)
        assert call.value('document.visibilityState')=='visible', options
        # Three in three seconds is what a machine held to its slow cores still draws. A covered tab drew none.
        assert call.value('''new Promise(done=>{ let count=0; const next=()=>++count===3 ? done(3) : requestAnimationFrame(next);
            requestAnimationFrame(next); setTimeout(()=>done(count),3000) })''')==3, options
        call.act('click',native=True)
        call.act('click',locator='#low',native=True)
        call.ok('preview_act',action='scroll',deltaY=-100,native=True)
        assert call.value('[hit,low]')==[True,True], options
        assert call.value('document.visibilityState')=='visible', options
        call.ok('preview_close')


def apart(call, url, pages):
    pages['/'] = HTML('<a id=b href=/child target=_blank>Child</a>')
    pages['/child'] = HTML('Child')
    pages['/kept'] = (200,{'Cache-Control':'max-age=600','Content-Type':'text/plain'},'kept')
    write = '''(async()=>{ document.cookie='mark=1; max-age=600'; localStorage.mark=1; sessionStorage.mark=1;
        await new Promise((r,x)=>{ const o=indexedDB.open('mark'); o.onsuccess=()=>{o.result.close();r()}; o.onerror=x });
        await (await caches.open('mark')).put('/mark',new Response('1')); await fetch('/kept').then(r=>r.text()); return 1 })()'''
    read = '''(async()=>({cookie:document.cookie,local:localStorage.mark??null,session:sessionStorage.mark??null,
        database:(await indexedDB.databases()).map(d=>d.name),cache:await caches.keys()}))()'''
    empty = dict(cookie='',local=None,session=None,database=[],cache=[])
    full = dict(cookie='mark=1',local='1',session='1',database=['mark'],cache=['mark'])
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    call.profiles += [one,two]
    def fetched(tab):
        """How often the server is asked when this tab fetches what another may have cached."""
        before = len(call.seen)
        call.value('fetch("/kept").then(r=>r.text())',tabId=tab)
        return [path for path,_ in call.seen[before:]].count('/kept')
    for first, others in [(dict(tabId='a',popups=True),[dict(tabId='b'),dict(tabId='p',profile=one)]),
                          (dict(tabId='c',profile=one),[dict(tabId='d'),dict(tabId='e',profile=two)])]:
        for options in [first,*others]: call.ok('preview_open',url=url+'/',**options)
        call.value(write,tabId=first['tabId'])
        assert call.value(read,tabId=first['tabId'])==full
        for options in others:
            assert call.value(read,tabId=options['tabId'])==empty, (first,options)
            assert fetched(options['tabId'])==1, 'the HTTP cache is shared'
        if first.get('popups'):
            call.act('click',tabId='a')
            deadline = time.monotonic()+5
            while not (opened := call.events('popup.opened',tabId='a')) and time.monotonic()<deadline: time.sleep(.03)
            child = call.value(read,tabId=opened[0]['tabId'])
            assert dict(child,session=None)==dict(full,session=None), child
            call.ok('preview_close',tabId=opened[0]['tabId'])
        for options in [first,*others]: call.ok('preview_close',tabId=options['tabId'])


def main():
    wanted, failed, profiles = sys.argv[1:], False, []
    for case in (dialogs,denied,password,clipboard,embedded,sound,handoff,refused,covered,apart):
        if wanted and case.__name__ not in wanted: continue
        pages = {}
        with tempfile.TemporaryDirectory() as directory, site(pages) as (url,seen):
            try:
                with Session() as call:
                    call.profiles, call.seen = profiles, seen
                    case(call,url,pages,*([seen,Path(directory)] if case is password else []))
                print(f'{case.__name__:9} pass')
            except (AssertionError,KeyError,TypeError,ValueError) as problem:
                failed = True
                print(f'{case.__name__:9} FAIL  line {traceback.extract_tb(problem.__traceback__)[1].lineno}, {type(problem).__name__}: {str(problem)[:600]}')
    # The profiles made here, and only those.
    for profile in profiles:
        shutil.rmtree(Path.home()/'Library/WebKit/dormer/WebsiteDataStore'/profile.upper(),ignore_errors=True)
        shutil.rmtree(Path.home()/'Library/WebKit/dormer/WebsiteDataStore'/profile,ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__=='__main__':
    main()
