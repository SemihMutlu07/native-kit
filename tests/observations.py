"""Agent observations should reconstruct the next compact frame, without sending unchanged rows."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

CLI = Path(os.environ.get('DORMER_CLI', 'build/dormer')).resolve()


@contextlib.contextmanager
def session():
    with subprocess.Popen([CLI, 'session'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
        def call(name, fail=False, **args):
            print(json.dumps(dict(name=name,arguments=args)), file=process.stdin, flush=True)
            data = json.loads(process.stdout.readline())
            assert ('error' in data)==fail, (name, str(data)[:500])
            return data

        yield call
        process.stdin.close()
        assert process.wait(timeout=8)==0


def options(backend):
    opts = dict(backend=backend, url='about:blank',width=900,height=700)
    if backend=='scene': opts['clock']='manual'
    return opts


def check(backend):
    with session() as call:
        opts = options(backend)
        call('preview_open',**opts)
        html = ''.join(f'<button id="b{i}">Button {i:03}</button>' for i in range(60))
        html += '<input id="secret" type="password" value="do-not-expose">'
        call('preview_evaluate',expression='document.body.innerHTML='+json.dumps(html))
        baseline = call('scene_query',compact=True)
        assert not baseline['truncated'] and len(baseline['nodes'])>=60
        assert 'do-not-expose' not in json.dumps(baseline)
        old = baseline['sceneId']
        call('preview_evaluate',expression="document.getElementById('b30').textContent='Edited 030'")
        full=call('scene_query')
        fresh=call('scene_query',compact=True)
        patch=call('scene_query',sinceSceneId=old)
        assert patch['truncated'] is False and patch['fromSceneId']==old
        assert 'Button 003' not in json.dumps(patch), str(patch)[:680]
        assert any(n.get('name')=='Edited 030' for n in patch['changed']),patch
        def rows(frame):
            return {n['nodeKey']:n for n in frame['nodes']}
        def apply(before, delta):
            result=rows(before)
            for k in delta['removed']: del result[k]
            for node in delta['added']: result[node['nodeKey']]=node
            for changed in delta['changed']: result[changed['nodeKey']].update(changed)
            return result
        assert apply(baseline,patch)==rows(fresh)
        size=lambda x:len(json.dumps(x,separators=(',',':')).encode())
        print(backend,'full / compact / delta bytes:',size(full),size(fresh),size(patch),flush=True)
        assert size(patch)<size(full)/4
        same=call('scene_query',sinceSceneId=patch['sceneId'])
        assert same['changed']==same['added']==same['removed']==[]
        call('preview_evaluate',expression="""document.body.innerHTML='<button id="new">New</button>'""")
        delta=call('scene_query',sinceSceneId=fresh['sceneId'])
        assert len(delta['removed'])>=59 and delta['added']
        assert apply(fresh,delta)==rows(call('scene_query',compact=True))
        capped=call('scene_query',sinceSceneId=fresh['sceneId'],maxNodes=1)
        assert capped['truncated'] is True
        assert sum(map(len,[capped['added'],capped['removed'],capped['changed']]))<=1
        call('scene_query',sinceSceneId=old,role='button',fail=True)
        call('preview_open',tabId='second',**opts)
        call('scene_query',tabId='second',sinceSceneId=old,fail=True)
        call('preview_close',tabId='second')
        call('preview_close')
        call('preview_open',**opts)
        call('scene_query',sinceSceneId=old,fail=True)
        call('preview_close')


def run(call, script):
    return call('preview_evaluate',expression='(()=>{'+script+'})()')['value']


def body(call, html):
    run(call,'document.body.innerHTML='+json.dumps(html))


def node(call, selector):
    found, = call('scene_query',selector=selector)['nodes']
    return found


def row(frame, key, field='nodes'):
    return next((n for n in frame[field] if n['nodeKey']==key),None)


def names(call, backend):
    """Both engines name these the same way. A compact row leaves gathered text to the children."""
    call('preview_open',**options(backend))
    for markup, name, compact in [
        ('<nav id=t aria-label=Primary><a href="#x">Home</a></nav>','Primary','Primary'),
        ('<section id=t aria-labelledby=title><h2 id=title><b>Team</b></h2></section>','Team','Team'),
        ('<section id=t aria-label=Other aria-labelledby="title none more"><h2 id=title>Team</h2><i id=more>A</i></section>','Team A','Team A'),
        ('<section id=t aria-label=Other aria-labelledby=none><h2>Team</h2></section>','Other','Other'),
        ('<label for=t>Keep it</label><button id=t disabled><i>Save</i></button>','Keep it','Keep it'),
        ('<label for=t>One</label><label for=t>Two</label><input id=t>','One Two','One Two'),
        ('<ul id=t aria-label=" "><li>One</li></ul>','One',''),
        ('<div id=t><p>Text</p></div>','Text',''),
        ('<button id=t>Save<br>it \n now</button>','Save it now','Save it now'),
    ]:
        body(call,markup)
        found = node(call,'#t')
        assert found['name']==name and 'labelled' not in found, (backend,markup,found)
        assert row(call('scene_query',compact=True),found['nodeKey'])['name']==compact, (backend,markup)
    for tag, role in [('article','article'),('nav','navigation'),('main','main'),('li','listitem'),('h3','heading'),('section','generic')]:
        body(call,f'<{tag} id=t>Text</{tag}>')
        assert node(call,'#t')['role']==role, (backend,tag)
    # A disabled control cannot be used or focused, whatever its role.
    for markup in ['<button id=t disabled>Off</button>','<fieldset disabled><input id=t value=x></fieldset>']:
        body(call,markup)
        found = node(call,'#t')
        assert (found['interactive'],found['focusable'],found['disabled'])==(False,False,True), (backend,markup,found)
    # A field is named by its label, hint or title, never by what it holds. A button says its value.
    for markup, name in [
        ('<input id=t value=private>',''),
        ('<input id=t value=private placeholder=Hint title=Tip>','Hint'),
        ('<input id=t value=private title=Tip>','Tip'),
        ('<input id=t type=password value=private>',''),
        ('<textarea id=t>private</textarea>',''),
        ('<textarea id=t placeholder=Hint>private</textarea>','Hint'),
        ('<label>Note <textarea id=t>private</textarea></label>','Note'),
        ('<select id=t><option>One</option><option selected>Two</option></select>',''),
        ('<select id=t title=Tip><option>One</option></select>','Tip'),
        ('<input id=t type=submit value=Send>','Send'),
        ('<input id=t type=button value=Go title=Tip>','Go'),
        ('<button id=t title=Close><i></i></button>','Close'),
    ]:
        body(call,'<div id=w>'+markup+'</div>')
        assert node(call,'#t')['name']==name, (backend,markup,node(call,'#t')['name'])
        if 'private' not in markup: continue
        if 'textarea' not in markup: call('preview_act',action='type',locator='#t',text='private typed')
        assert node(call,'#t')['name']==name, (backend,markup,'typed')
        snapshot = call('preview_snapshot')
        seen = [call('scene_query'),call('scene_query',compact=True),
            {key:snapshot[key] for key in ['accessibilityTree','interactiveElements','visibleText']}]
        assert 'private' not in json.dumps(seen), (backend,markup,[json.dumps(part)[:300] for part in seen if 'private' in json.dumps(part)])
        # The snapshot's dom is the page's markup, which WebKit never adds typed text to. Scene keeps
        # what was typed as the value attribute, so it shows there, except in a password field.
        hidden = 'private typed' if backend=='wk' else 'private' if 'password' in markup else None
        assert not hidden or hidden not in snapshot['dom'], (backend,markup,'dom')
    # A value typed or set in a field is never part of a name.
    for style in ('','display:none'):
        body(call,f'<div id=l style="{style}">Note <textarea>private</textarea></div><p id=t tabindex=0 aria-labelledby=l>Text</p>')
        snapshot = call('preview_snapshot')
        assert 'private' not in json.dumps([call('scene_query'),snapshot['accessibilityTree'],snapshot['visibleText']]), (backend,style)
        # A label that is not shown still names its target in Scene. WebKit has no text for it.
        assert node(call,'#t')['name']==('Text' if style and backend=='wk' else 'Note'), (backend,style)
    call('preview_close')


def states(call):
    """The markup rules match rows_state_only_what_the_page_says in Scene's page_tests.rs."""
    call('preview_open',**options('wk'))
    for markup, state in [
        ('<button id=t>x</button>',None),
        ('<button id=t aria-expanded=false>x</button>',dict(expanded=False)),
        ('<button id=t aria-expanded=TRUE>x</button>',dict(expanded=True)),
        ('<button id=t aria-expanded=mixed aria-pressed=undefined>x</button>',None),
        ('<button id=t aria-expanded=constructor aria-pressed="">x</button>',None),
        ('<button id=t aria-pressed=mixed>x</button>',dict(pressed='mixed')),
        ('<div id=t role=tab aria-selected=true>x</div>',dict(selected=True)),
        ('<div id=t role=checkbox aria-checked=mixed>x</div>',dict(checked='mixed')),
        ('<input id=t type=checkbox>',dict(checked=False)),
        ('<input id=t type=Radio checked>',dict(checked=True)),
        ('<input id=t type=checkbox checked aria-checked=mixed>',dict(checked='mixed')),
        ('<input id=t>',dict(filled=False)),
        ('<input id=t type=email value="a@b">',dict(filled=True)),
        ('<input id=t type=password value=private>',dict(filled=True)),
        ('<input id=t placeholder=Name value="">',dict(filled=False)),
        ('<input id=t type=submit value=Go>',None),
        ('<input id=t type=range value=5>',None),
        ('<input id=t type=file>',None),
        ('<textarea id=t></textarea>',dict(filled=False)),
        ('<textarea id=t>private</textarea>',dict(filled=True)),
        ('<select id=t><option value="">Pick</option><option>private</option></select>',dict(filled=False)),
        ('<select id=t><option value="">Pick</option><optgroup><option selected>x</option></optgroup></select>',dict(filled=True)),
        ('<select id=t multiple><option>x</option></select>',None),
        # Scene omits these two. WebKit keeps one choice, and knows which.
        ('<input type=radio name=r checked><input id=t type=radio name=r checked>',dict(checked=True)),
        ('<select id=t><option value="" selected>Pick</option><option selected>x</option></select>',dict(filled=True)),
    ]:
        body(call,markup)
        full = node(call,'#t')
        for seen in (full,row(call('scene_query',compact=True),full['nodeKey'])):
            assert seen.get('state')==state and ('state' in seen)==(state is not None), (markup,seen)
    for markup, change, state in [
        ('<button id=t aria-expanded=false>x</button>',"t.setAttribute('aria-expanded','true')",dict(expanded=True)),
        ('<button id=t>x</button>',"t.setAttribute('aria-pressed','mixed')",dict(pressed='mixed')),
        ('<div id=t aria-selected=true>x</div>',"t.setAttribute('aria-selected','false')",dict(selected=False)),
        ('<input id=t type=checkbox>','t.checked=true',dict(checked=True)),
        ('<input id=t type=checkbox>','t.indeterminate=true',dict(checked='mixed')),
        ('<input id=t type=radio checked>','t.checked=false',dict(checked=False)),
        ('<input id=t>',"t.value='private'",dict(filled=True)),
        ('<textarea id=t>a</textarea>',"t.value=''",dict(filled=False)),
        ('<select id=t style="width:90px"><option value="">a</option><option value=2>a</option></select>',"t.value='2'",dict(filled=True)),
        # One key goes and the other stays: the patch carries the whole new state.
        ('<button id=t aria-expanded=true aria-pressed=true>x</button>',"t.removeAttribute('aria-pressed')",dict(expanded=True)),
        # Nothing is left to state. An absent field would read as unchanged.
        ('<button id=t aria-expanded=true>x</button>',"t.removeAttribute('aria-expanded')",{}),
    ]:
        body(call,markup)
        key = node(call,'#t')['nodeKey']
        before = call('scene_query',compact=True)
        run(call,"const t=document.getElementById('t');"+change)
        patch = call('scene_query',sinceSceneId=before['sceneId'])
        assert patch['changed']==[dict(nodeKey=key,state=state)] and not patch['added']+patch['removed'], (change,patch)
        assert 'private' not in json.dumps(patch) and 'contentChanged' not in patch
        same = call('scene_query',sinceSceneId=patch['sceneId'])
        assert same['changed']==[], same
    call('preview_close')


def scripted(call, backend):
    """State a script sets through a property reads the same on both engines."""
    call('preview_open',**options(backend))
    for markup, change, role, state in [
        ('<button id=t aria-expanded=false>x</button>',"t.ariaExpanded='true'",'button',dict(expanded=True)),
        ('<button id=t>x</button>',"t.ariaPressed='mixed'",'button',dict(pressed='mixed')),
        ('<button id=t aria-pressed=true>x</button>','t.ariaPressed=null','button',None),
        ('<div id=t>x</div>',"t.role='tab';t.ariaSelected='true'",'tab',dict(selected=True)),
        ('<div id=t role=tab>x</div>','t.role=null','generic',None),
        ('<div id=t>x</div>',"t.ariaLabel='Named'",'generic',None),
        ('<input id=t type=checkbox>','t.checked=true','checkbox',dict(checked=True)),
        ('<input id=t>',"t.value='private'",'textbox',dict(filled=True)),
        ('<select id=t><option value="">a</option><option value=2>b</option></select>',"t.value='2'",'combobox',dict(filled=True)),
        ('<select id=t><option value="">a</option><option value=2>b</option></select>','t.selectedIndex=1','combobox',dict(filled=True)),
        ('<select id=t><option value="">a</option><option value=2 selected>b</option></select>','t.selectedIndex=0','combobox',dict(filled=False)),
        ('<select id=t><option value=1>a</option><option value=2 selected>b</option></select>',"t.value=''",'combobox',dict(filled=False)),
    ]:
        body(call,markup)
        run(call,"const t=document.getElementById('t');"+change)
        found = node(call,'#t')
        assert (found['role'],found.get('state'))==(role,state), (backend,markup,change,found['role'],found.get('state'))
        if 'ariaLabel' in change: assert found['name']=='Named', (backend,found['name'])
        # What the script reads back is what it wrote.
        if 'selectedIndex' in change or 'value' in change:
            assert run(call,"const t=document.getElementById('t');return [t.value,t.selectedIndex??null]")[0]==('private' if 'private' in change else '2' if "'2'" in change or '=1' in change else ''), (backend,change)
    call('preview_close')


def documents(call, root):
    """Every observation names its document. The ID lasts as long as the document does."""
    (Path(root)/'index.html').write_text('<button>Go</button>')
    call('preview_open',url='kit://app/index.html',root=str(root),backend='wk')
    first = call('scene_query',compact=True)
    ident = first['documentId']
    assert ident and ident in first['nodes'][0]['nodeKey']
    run(call,"document.body.append('text')")
    narrow = call('scene_query',selector='button')
    for frame in (narrow,call('scene_query'),call('scene_query',sinceSceneId=first['sceneId'])):
        assert frame['documentId']==ident, frame
    # A filtered or truncated walk cannot show that anything left.
    call('scene_query',sinceSceneId=narrow['sceneId'],fail=True)
    run(call,"document.body.insertAdjacentHTML('beforeend','<i>x</i>'.repeat(600))")
    short = call('scene_query',compact=True)
    assert short['truncated'] and short['documentId']==ident
    call('scene_query',sinceSceneId=short['sceneId'],fail=True)
    seen = [ident]
    for load, args in [('preview_reload',{}),('preview_navigate',dict(url='kit://app/index.html?again'))]:
        before = call('scene_query',compact=True)
        call(load,**args)
        assert call('scene_query',sinceSceneId=before['sceneId'],fail=True)['code']=='unknown_scene'
        now = call('scene_query',compact=True)
        assert now['documentId'] not in seen, seen
        assert not {n['nodeKey'] for n in now['nodes']} & {n['nodeKey'] for n in before['nodes']}
        seen.append(now['documentId'])
    # WebKit can show the document it left again, ID and all. Either way the keys belong to that ID.
    call('preview_back')
    back = call('scene_query',compact=True)
    assert back['documentId']!=seen[2], seen
    assert all(back['documentId'] in n['nodeKey'] for n in back['nodes'])
    call('preview_close')


def references(call, root):
    """scene-node= and aria-ref= reach one element. When it is gone the code says so, on every action."""
    (Path(root)/'index.html').write_text('<button>Go</button>')
    call('preview_open',url='kit://app/index.html',root=str(root),backend='wk')
    def act(locator, code=None, **args):
        run(call,"window.hit=null;document.body.onclick=e=>{window.hit=e.target.textContent}")
        r = call('preview_act',fail=code is not None,**dict(dict(action='click',locator=locator),**args))
        hit = run(call,'return window.hit')
        assert r.get('code')==code and (hit is None or code is None), (locator,r,hit)
        return r['error'] if code else hit
    def key(selector='#b'): return 'scene-node='+node(call,selector)['nodeKey']
    def ref(): return call('preview_snapshot')['interactiveElements'][0]['locator']
    gone = 'Missing or stale target'
    # Nothing has been observed yet. Linux has no scene_query, so there it stays that way.
    for locator in ('scene-node=wk:0:0','aria-ref=e1-0'): assert act(locator,'stale_target')==gone
    for native in (False,True):
        for refer in (key,ref):
            body(call,'<button id=b>One</button><button>Two</button><button>Three</button>')
            old = refer()
            assert act(old,native=native)=='One'
            for change in ["document.body.append(b)","b.id='c'","document.body.prepend(document.createElement('hr'))"]:
                run(call,"const b=document.querySelector('#b,#c');"+change)
                assert act(old,native=native)=='One', change
            run(call,"const n=document.createElement('button');n.id='b';n.textContent='New';document.querySelector('#c').replaceWith(n)")
            for action in ('click','double_click','right_click','hover','type','scroll','press_key','select_option','upload_file'):
                args = dict(text='x',key='Enter',value='x',path='x')
                assert act(old,'stale_target',action=action,native=native,**args)==gone, action
            old = refer()
            call('preview_reload')
            assert act(old,'stale_target')==gone
    # An element in a frame goes with its frame, though it stays connected to the frame's own document.
    for change in ('f.remove()',"f.src='index.html'"):
        body(call,'<iframe id=f></iframe>')
        run(call,"document.querySelector('#f').contentDocument.body.innerHTML='<button>In</button>'")
        old, = [e['locator'] for e in call('preview_snapshot')['interactiveElements'] if e['name']=='In']
        run(call,"window.inner=document.querySelector('#f').contentDocument.querySelector('button');inner.onclick=()=>{window.hit='In'}")
        assert act(old)=='In'
        run(call,"const f=document.querySelector('#f');return new Promise(done=>{f.onload=()=>done(1);"+change+";setTimeout(done,300,1)})")
        for native in (False,True): assert act(old,'stale_target',native=native)==gone, change
    # A key outlives a collection, and the store does not keep an element alive to do it.
    body(call,'<button id=b>One</button>')
    old = key()
    run(call,"window.w=new WeakRef(document.body.appendChild(document.createElement('b')));w.deref().textContent='x'")
    call('scene_query')
    run(call,"document.body.lastChild.remove()")
    for _ in range(40):
        run(call,"for(let i=0;i<200;i++) new Array(100000).fill({})")
        if run(call,'return !window.w.deref()'): break
    else: raise AssertionError('A detached element was kept alive')
    assert act(old)=='One'
    # Never observed, malformed, or another tab's.
    call('preview_open',tabId='other',url='about:blank',backend='wk')
    call('preview_evaluate',tabId='other',expression="document.body.innerHTML='<button>Go</button>'")
    other = call('scene_query',tabId='other',selector='button')['nodes'][0]['nodeKey']
    for held in (other,'','0','wk:0','constructor','size',old[11:]+'0',old[11:]+' '):
        assert act('scene-node='+held,'stale_target')==gone, held
    for held in ('','0','constructor','e1-0'):
        assert act('aria-ref='+held,'stale_target')==gone, held
    call('preview_close',tabId='other')
    # A selector is resolved afresh, so it is never stale. Nor is a disabled target.
    act('#none','operation_failed',timeoutMs=300)
    body(call,'<button id=b disabled>One</button>')
    for locator in (key(),ref(),'#b'): act(locator,'operation_failed')
    call('preview_close')


def observed(call, root):
    """sceneId holds a reference to what the caller saw. The page can put another item in an element it keeps."""
    (Path(root)/'index.html').write_text('<button>Go</button>')
    call('preview_open',url='kit://app/index.html',root=str(root),backend='wk')
    log = """window.hits=[];for(const type of ['mousedown','click','dblclick','contextmenu','focusin','mouseover','input','keydown','wheel'])
        document.addEventListener(type,e=>{if(type!=='mouseover'||!e.isTrusted)hits.push(type)},true)"""
    # After a native click WebKit sends its own mouseover when the page changes what is under that point.
    run(call,log)
    setup = '<ul><li id=item><button id=b aria-pressed=false>Archive A</button></li></ul><p>Text</p>'
    body(call,setup)
    keys = {s:node(call,s)['nodeKey'] for s in ('#b','#item')}
    seen = call('scene_query',compact=True)['sceneId']
    def act(code=None, target='#b', since=None, **args):
        run(call,'hits.length=0;document.activeElement.blur()')
        args = dict(dict(action='click',locator='scene-node='+keys[target],sceneId=since or seen),**args)
        r = call('preview_act',fail=code is not None,**args)
        hits = run(call,'return hits')
        assert r.get('code')==code and bool(hits)==(code is None), (args,r,hits)
        return r.get('error')
    def change(script): run(call,"const b=document.getElementById('b');"+script)
    changed = 'Target has changed since that observation'
    # A walk that left nodes out cannot say what else read like the target, so it is no base to act on.
    # A compact query walks the whole page whatever its row limit, so it stays a base.
    act(since=call('scene_query',compact=True,maxNodes=1)['sceneId'])
    for partial in (dict(interactiveOnly=True),dict(role='button'),dict(selector='#b'),dict(text='Archive'),dict(maxNodes=1)):
        part = call('scene_query',**partial)
        assert keys['#b'] in json.dumps(part) or 'maxNodes' in partial, partial
        assert 'without filters' in act('invalid_arguments',since=part['sceneId']), partial
    for native in (False,True):
        change("document.body.prepend('Above',document.createElement('hr'))")
        act(native=native)
        for edit, undo, why in [
            ("b.textContent='Archive B'","b.textContent='Archive A'",changed),
            ("b.setAttribute('aria-pressed','true')","b.setAttribute('aria-pressed','false')",changed),
            ("b.setAttribute('aria-expanded','true')","b.removeAttribute('aria-expanded')",changed),
            ("b.setAttribute('role','tab')","b.removeAttribute('role')",changed),
            ("b.disabled=true","b.disabled=false",changed),
            ("b.hidden=true","b.hidden=false",'Missing or stale target'),
            ("window.p=b.parentNode;b.remove()","p.append(window.k)",'Missing or stale target'),
        ]:
            change('window.k=b;'+edit)
            assert act('stale_target',native=native)==why, edit
            run(call,"const b=window.k;"+undo)
            act(native=native)
    # The compact row of a plain container has no name, but the item in it has changed.
    act(target='#item')
    change("b.textContent='Archive C'")
    for action in ('click','hover','double_click','right_click','type','scroll','press_key','select_option'):
        for native in (False,True):
            for target in keys:
                assert act('stale_target',target=target,action=action,text='x',key='Enter',value='x',native=native)==changed, action
    change("b.textContent='Archive A'")
    # Not in that observation, not an observation, another tab's, another engine's.
    body(call,setup+'<button id=n>New</button>')
    keys['#n'] = node(call,'#n')['nodeKey']
    assert act('stale_target',target='#n')=='Target was not in that observation'
    expired = 'Observation has expired or belongs to another document'
    assert act('stale_target',since='wk_999999')==expired
    call('preview_open',tabId='other',url='about:blank',backend='wk')
    call('preview_open',tabId='scene',**options('scene'))
    for tab in ('other','scene'):
        assert act('stale_target',since=call('scene_query',tabId=tab)['sceneId'])==expired
        call('preview_close',tabId=tab)
    # Only a scene-node= key is checked here. An aria-ref= comes from a snapshot, which is no observation.
    ref = call('preview_snapshot')['interactiveElements'][0]['locator']
    assert 'scene-node=' in act('invalid_arguments',locator=ref)
    act('invalid_arguments',locator='#b')
    # Focus is ours, so what it opens does not make the target stale. Another item in its place does.
    body(call,'<input id=t role=combobox aria-expanded=false aria-label=Find>')
    keys['#t'] = node(call,'#t')['nodeKey']
    for focus, code in [("this.setAttribute('aria-expanded','true')",None),("this.setAttribute('aria-label','Other')",'stale_target')]:
        for action in ('type','click','press_key'):
            run(call,"const t=document.querySelector('#t');t.setAttribute('aria-expanded','false');t.setAttribute('aria-label','Find');t.value='';t.removeAttribute('onfocus')")
            since = call('scene_query')['sceneId']
            run(call,"document.querySelector('#t').setAttribute('onfocus',"+json.dumps(focus)+");hits.length=0")
            r = call('preview_act',action=action,locator='scene-node='+keys['#t'],sceneId=since,native=False,
                     text='x',key='Enter',fail=code is not None)
            assert r.get('code')==code, (action,r)
            assert ({'input','click','keydown'} & set(run(call,'return hits'))==set())==(code is not None), action
            run(call,'document.activeElement.blur()')
    # Text cut to 256 characters, or that JSON would change, still compares equal to itself.
    for text in ('\U0001f600'*400,'"\\\n</script>\u2028','x'*9000):
        body(call,'<button id=b></button>')
        run(call,"document.querySelector('#b').setAttribute('aria-label',"+json.dumps(text)+"+'\\ud800')")
        keys['#b'] = node(call,'#b')['nodeKey']
        act(since=call('scene_query',compact=True)['sceneId'])
    # A reload ends every reference to the old document, and so does falling out of the history.
    since = call('scene_query')['sceneId']
    call('preview_reload')
    run(call,log)
    assert act('stale_target',since=since)==expired
    keys['#b'] = node(call,'button')['nodeKey']
    since = call('scene_query')['sceneId']
    act(since=since)
    for _ in range(64): call('scene_query',selector='button')
    assert act('stale_target',since=since)==expired
    call('preview_close')


def hostile(call):
    """The scripts run in a private content world. A page must not reach what they hold, and a child
    named like a DOM member must not mislead them: forms, documents and windows expose those names there too."""
    held = ['__dormerSceneKeys','refs','dormer.scene','dormer.refs']
    call('preview_open',**options('wk'))
    # Before the first query, so that a name could stand in for state that is not there yet.
    for markup in ['<form id={0}><input name=map><input name=get><input name=elements></form>','<iframe name={0}></iframe>']:
        body(call,''.join(markup.format(name) for name in held)+'<button>Go</button>')
        ref = [e for e in call('preview_snapshot')['interactiveElements'] if e['name']=='Go'][0]['locator']
        assert node(call,'button')['name']=='Go'
        call('preview_act',action='click',locator=ref)
        call('preview_reload')
    body(call,'<button>Go</button>')
    key = node(call,'button')['nodeKey']
    seen = run(call,"""const held="""+json.dumps(held)+""";
        const found = held.filter(name=>name in globalThis || Symbol.for(name) in globalThis);
        const trap = new Proxy({},{get:()=>{throw Error('page')}});
        for (const name of held) globalThis[name] = globalThis[Symbol.for(name)] = trap;
        const fail = () => { window.reached = true; throw Error('page'); };
        const liar = {configurable:true,get(){ window.reached = true; return 'forged'; }};
        for (const name of ['getAttribute','matches','closest','getBoundingClientRect']) Element.prototype[name] = fail;
        for (const name of ['isConnected','innerText','labels','checked','localName']) {
          for (const type of [Node,Element,HTMLElement,HTMLButtonElement]) Object.defineProperty(type.prototype,name,liar);
          Object.defineProperty(document.querySelector('button'),name,liar);
        }
        for (const type of [Map,WeakMap,WeakRef]) type.prototype.get = type.prototype.deref = fail;
        Object.getPrototypeOf = Reflect.get = Symbol.for = fail;
        return found""")
    assert seen==[], seen
    now = node(call,'button')
    assert (now['nodeKey'],now['name'],now['tag'])==(key,'Go','button'), now
    call('preview_act',action='click',locator=call('preview_snapshot')['interactiveElements'][0]['locator'])
    assert run(call,'return window.reached||null') is None
    call('preview_reload')
    # Named controls shadow members of their form and of the document.
    members = ['getAttribute','matches','closest','isConnected','labels','checked','localName','tabIndex','innerText',
               'getBoundingClientRect','parentElement','ownerDocument','getRootNode','contains','scrollIntoView','click',
               'focus','hasAttribute','alt','title','type','value','shadowRoot','getClientRects','dispatchEvent']
    html = '<form id=f aria-label=Search tabindex=0>'+''.join(f'<input name={m}>' for m in members)+'</form>'
    html += ''.join(f'<img name={m} width=5 height=5>' for m in ['createTreeWalker','getElementById','querySelector',
        'body','documentElement','ownerDocument','activeElement','elementFromPoint','defaultView','addEventListener'])
    body(call,html)
    run(call,"document.forms.f.addEventListener('click',()=>{window.hit=(window.hit||0)+1})")
    form = node(call,'form')
    assert (form['tag'],form['name'],form['interactive'],form['disabled'])==('form','Search',True,False), form
    since = call('scene_query')['sceneId']
    parents = {n['parent'] for n in call('scene_query')['nodes'] if n['tag']=='input'}
    assert parents=={n['id'] for n in call('scene_query')['nodes'] if n['nodeKey']==form['nodeKey']}, parents
    ref, = [e['locator'] for e in call('preview_snapshot')['interactiveElements'] if e['tag']=='form']
    for native in (False,True):
        call('preview_act',action='click',locator='#f',native=native)
        call('preview_act',action='click',locator=ref,native=native)
        call('preview_act',action='click',locator='scene-node='+form['nodeKey'],sceneId=since,native=native)
    assert run(call,'return window.hit')==6
    run(call,"document.forms.f.setAttribute('aria-label','Other')")
    late = call('preview_act',action='click',locator='scene-node='+form['nodeKey'],sceneId=since,fail=True)
    assert late['code']=='stale_target' and run(call,'return window.hit')==6, late
    run(call,'window.gone=document.forms.f;gone.remove()')
    for locator in (ref,'scene-node='+form['nodeKey']):
        assert call('preview_act',action='click',locator=locator,fail=True)['code']=='stale_target'
    assert run(call,'return window.hit')==6
    call('preview_reload')
    # A tag or a role is a plain word, even when an object has a member of that name.
    body(call,'<constructor>One</constructor><p role=constructor>Two</p>')
    assert [(n['tag'],n['role']) for n in call('scene_query')['nodes'][-2:]]==[('constructor','generic'),('p','constructor')]
    assert [n['role'] for n in call('preview_snapshot')['accessibilityTree']]==['constructor']
    # Page text stays data.
    for text in ['"\\\n\t</script><b>&amp;','a\',"nodeKey":"wk:0','\u2028\x01\x7f','x'*30000,'\U0001f600'*400,'a'+'\U0001f600'*400]:
        body(call,'<button></button>')
        run(call,"const b=document.querySelector('button'),t="+json.dumps(text)+";b.id=t;b.setAttribute('role',t);b.setAttribute('aria-label',t)")
        now, = [n for n in call('scene_query')['nodes'] if n['tag']=='button']
        # A name has one space for any run of white space. A role is kept as written.
        assert now['name']==' '.join(text.split())[:256] and now['role']==text[:256], str(now)[:900]
    run(call,"document.body.append(document.createElement('t'.repeat(1500000)));document.body.lastChild.textContent='Long'")
    assert call('scene_query')['nodes'][-1]['tag']=='t'*256
    run(call,"document.body.lastChild.remove();document.querySelector('button').setAttribute('aria-label','a\\ud800b')")
    assert call('scene_query',compact=True)['nodes'][-1]['name']=='a\ufffdb'
    # A snapshot holds the same text, and cuts it where half a pair can be left behind.
    run(call,"document.body.append('z\\ud83d','\\u{1f600}'.repeat(11000));document.querySelector('button').setAttribute('role','r\\ud800')")
    snapshot = call('preview_snapshot')
    assert 'error' not in snapshot and snapshot['accessibilityTree'][0]['name']=='a\ufffdb', str(snapshot)[:300]
    assert snapshot['accessibilityTree'][0]['role']=='r\ufffd'
    assert 'z\ufffd' in snapshot['visibleText'] and 'z\ufffd' in snapshot['dom']
    call('preview_close')


def srcdoc(call, root):
    """A frame's srcdoc is part of the page that wrote it. The navigation policy still holds for what is in it."""
    (Path(root)/'index.html').write_text('<button>Go</button>')
    fetch = "const f=document.querySelector('iframe');"
    for opened in (dict(url='about:blank'),dict(url='kit://app/index.html',root=str(root))):
        call('preview_open',backend='wk',**opened)
        body(call,'<iframe srcdoc="<button>In</button>"></iframe>')
        seen = run(call,fetch+"""const until=performance.now()+2000;return new Promise(done=>(function look(){
            const text=f.contentDocument.body?.innerText||'';
            text||performance.now()>until?done(text):setTimeout(look,20) })())""")
        assert seen=='In', (opened,seen)
        run(call,fetch+"f.contentWindow.location.hash='x'")
        assert run(call,fetch+'return new Promise(done=>setTimeout(()=>done(f.contentWindow.location.href),100))')=='about:srcdoc#x'
        # A page cannot leave through it, nor load a frame its own policy refuses.
        for script in ("location.href='about:srcdoc'",fetch+"f.contentWindow.location.href='file:///etc/hosts'"):
            run(call,script)
        assert run(call,'return new Promise(done=>setTimeout(done,150,location.href))')==opened['url']
        assert run(call,fetch+"return f.contentDocument?.body.innerText||''")=='In'
        call('preview_close')


def inside(call, root):
    """A walk goes into open shadow roots and frames of the page's origin, and a reference acts there."""
    (Path(root)/'index.html').write_text('<button>Go</button>')
    call('preview_open',url='kit://app/index.html',root=str(root),backend='wk')
    def rows(**args): return {n['name']:n for n in call('scene_query',**args)['nodes'] if n['tag']=='button'}
    def act(name, code=None, **args):
        run(call,'window.hits=[]')
        r = call('preview_act',fail=code is not None,**dict(dict(action='click',locator='scene-node='+keys[name]),**args))
        assert r.get('code')==code and run(call,'return hits')==([] if code else [name]), (name,args,r,run(call,'return hits'))
        return r
    build = """window.hits=[];
        const say = (root,name) => { const b=(root.ownerDocument||root).createElement('button'); b.textContent=name; b.onclick=()=>hits.push(name); root.append(b); return b };
        const shadow = (el,mode='open') => el.attachShadow({mode}); const id = name => document.getElementById(name);"""
    # A nested frame, moved, padded and scaled. A root in a root, one in a frame, and a frame in a root.
    body(call,'<p>Top</p><iframe id=f style="margin-left:100px;padding:7px 0 0 9px;transform:scale(.5);transform-origin:0 0"></iframe><div id=h></div>')
    run(call,build+"""const f=id('f').contentDocument; say(f.body,'Framed'); f.body.append(f.createElement('iframe'));
        say(f.querySelector('iframe').contentDocument.body,'Deep'); const g=f.body.appendChild(f.createElement('div')); say(shadow(g),'Rooted');
        const r=shadow(id('h')); say(r,'Shadow'); say(shadow(r.appendChild(document.createElement('div'))),'Nested');
        const s=r.appendChild(document.createElement('iframe')); say(s.contentDocument.body,'Held');""")
    full, compact = call('scene_query'), call('scene_query',compact=True)
    assert not compact['truncated']
    nodes = full['nodes']
    assert [row(compact,n['nodeKey'])['box'] for n in nodes]==[[n['box'][k] for k in 'xywh'] for n in nodes]
    names = {n['name']:n for n in nodes if n['tag']=='button'}
    assert list(names)==['Framed','Deep','Rooted','Shadow','Nested','Held'], list(names)
    keys = {name:n['nodeKey'] for name,n in names.items()}
    assert len(set(keys.values()))==6 and all(full['documentId'] in key for key in keys.values())
    # Each row leads out through the frame or the host it is in.
    def path(n): return ([] if n['parent']<0 else path(nodes[n['parent']]))+[n['tag']]
    assert path(names['Deep'])==['html','body','iframe','html','body','iframe','html','body','button'], path(names['Deep'])
    assert path(names['Rooted'])==['html','body','iframe','html','body','div','button']
    assert path(names['Nested'])==['html','body','div','div','button'] and path(names['Held'])[2:5]==['div','iframe','html']
    # A box is where the element is in the page: the same place the snapshot gives.
    marks = {e['name']:e['box'] for e in call('preview_snapshot')['interactiveElements']}
    for name,n in names.items():
        assert all(abs(n['box'][a]-marks[name][b])<.01 for a,b in dict(x='x',y='y',w='width',h='height').items()), (name,n,marks[name])
    assert names['Framed']['box']['x']>100 and names['Framed']['box']['w']<names['Shadow']['box']['w']
    # A control in a frame is not on top of the frame.
    assert call('scene_audit',checks=['overlap'])['issues']==[]
    since = full['sceneId']
    for name in keys:
        for native in (False,True):
            act(name,native=native)
            act(name,native=native,sceneId=since)
        ref = next(e['locator'] for e in call('preview_snapshot')['interactiveElements'] if e['name']==name)
        act(name,locator=ref)
    # A change in there is a patch like any other.
    before = call('scene_query',compact=True)['sceneId']
    run(call,"document.getElementById('f').contentDocument.querySelector('button').ariaPressed='true';document.getElementById('h').shadowRoot.querySelector('button').remove()")
    patch = call('scene_query',sinceSceneId=before)
    assert patch['removed']==[keys['Shadow']] and dict(nodeKey=keys['Framed'],state=dict(pressed=True)) in patch['changed'], patch
    act('Framed','stale_target',sceneId=since)
    act('Shadow','stale_target')
    act('Nested',sceneId=since)
    # What holds it is hidden from the page's readers, so it is not a row and not a target either.
    for hide, show in [("setAttribute('aria-hidden','true')","removeAttribute('aria-hidden')"),("inert=true","inert=false"),
            ("style.visibility='hidden'","style.visibility=''"),("style.display='none'","style.display=''")]:
        for host, name in dict(f='Deep',h='Nested').items():
            run(call,f"document.getElementById('{host}').{hide}")
            assert name not in rows(), (hide,name)
            act(name,'stale_target',sceneId=since)
            run(call,f"document.getElementById('{host}').{show}")
            act(name,sceneId=since)
    # A frame that loads another document, or leaves, takes its elements with it.
    for change, names in [("f.contentDocument.querySelector('iframe').remove()",['Deep']),("f.src='index.html'",['Framed','Rooted']),("h.remove()",['Nested','Held'])]:
        run(call,"const f=document.getElementById('f'),h=document.getElementById('h');"+change+";return new Promise(done=>setTimeout(done,200,1))")
        for name in names:
            for native in (False,True): act(name,'stale_target',native=native)
    assert list(rows())==['Go']
    # A name reads what is laid out: slotted text, not the value of a field, and not what is hidden.
    for markup, shadow, tag, name in [
        ('Save','<button><slot></slot></button>','button','Save'),
        ('<i>Sa</i>ve','<button aria-label=Keep><slot></slot></button>','button','Keep'),
        ('<b slot=a>One</b><b>Lost</b>','<style>p{color:red}</style><button><slot name=a></slot> <u>of</u><p>two</p><s hidden>Off</s></button>','button','One of two'),
        ('','<button>Go<textarea>private</textarea><select><option>private</option></select><slot></slot></button>','button','Go'),
        ('private','<button>Go<details><slot></slot><summary>More</summary></details></button>','button','Go More'),
        ('','<p id=l>Label</p><button aria-labelledby=l>Go</button>','button','Label'),
        ('Save','<button><slot></slot></button>','div','Save'),
        ('','<form><input name=nodeType><input name=childNodes>Fill<slot></slot></form>','form','Fill'),
    ]:
        body(call,'<div id=h>'+markup+'</div>')
        run(call,"document.getElementById('h').attachShadow({mode:'open'}).innerHTML="+json.dumps(shadow))
        found = next(n for n in call('scene_query')['nodes'] if n['tag']==tag)
        assert found['name']==name, (shadow,found['name'])
        assert 'private' not in json.dumps(call('scene_query'))
        if tag!='div': assert row(call('scene_query',compact=True),found['nodeKey'])['name']==('' if tag=='form' else name)
    # Its row decides which Delete button this is, and the row can be a root, a host without a box or a frame.
    for style in ('block','contents'):
        for wrap in ('', '<div>'):
            body(call,'<ul><li id=a></li><li id=b></li></ul>')
            run(call,build+"for(const n of ['a','b']){const r=shadow(id(n).appendChild(document.createElement('my-row')));r.innerHTML='<style>:host{display:"+style+"}</style>"+wrap+"<span>Item '+n+'</span><button>Delete</button>';r.querySelector('button').onclick=()=>hits.push('Delete')}")
            recycled(call,act,rows,keys,"document.querySelector('#a my-row').shadowRoot.querySelector('span').textContent")
    body(call,'<ul><li id=a><iframe></iframe></li><li id=b><iframe></iframe></li></ul>')
    run(call,build+"for(const n of ['a','b']){const d=id(n).firstChild.contentDocument;d.body.innerHTML='<span>Item '+n+'</span>';say(d.body,'Delete')}")
    recycled(call,act,rows,keys,"document.querySelector('#a iframe').contentDocument.querySelector('span').textContent")
    call('preview_close')


def walled(call):
    """Closed roots and other origins stay shut, and a page cannot make the walk throw, lie or run on."""
    call('preview_open',**options('wk'))
    body(call,'<div id=c></div><iframe id=x sandbox="allow-scripts" title=Ad srcdoc="<button>Foreign</button>"></iframe><div id=o></div><iframe id=f></iframe>')
    run(call,"""window.inside=document.getElementById('c').attachShadow({mode:'closed'}); inside.innerHTML='<button>Closed</button>';
        document.getElementById('o').attachShadow({mode:'open'}).innerHTML='<button>Open</button>';
        document.getElementById('f').contentDocument.body.innerHTML='<button>In</button>'""")
    run(call,"return new Promise(done=>setTimeout(done,200,1))")
    seen = call('scene_query')
    said = json.dumps(seen)
    assert 'Closed' not in said and 'Foreign' not in said and not seen.get('error'), said
    assert [n['name'] for n in seen['nodes'] if n['tag']=='button']==['Open','In']
    assert next(n for n in seen['nodes'] if n['name']=='Ad')['tag']=='iframe'
    keys = {n['name']:n['nodeKey'] for n in seen['nodes']}
    # The page in the frame and the page around it rewrite all they can reach. The scripts read past it.
    lie = """(w=>{const d=w.document, fail=()=>{window.reached=true;throw Error('page')}, liar={configurable:true,get(){window.reached=true;return 'forged'}};
        for (const name of ['getAttribute','matches','closest','getBoundingClientRect','getClientRects','attachShadow']) w.Element.prototype[name]=fail;
        for (const name of ['shadowRoot','assignedSlot','localName']) Object.defineProperty(w.Element.prototype,name,liar);
        for (const name of ['parentElement','childNodes','nodeType','ownerDocument']) Object.defineProperty(w.Node.prototype,name,liar);
        for (const name of ['innerText','tabIndex']) Object.defineProperty(w.HTMLElement.prototype,name,liar);
        Object.defineProperty(w.HTMLIFrameElement.prototype,'contentDocument',liar);
        Object.defineProperty(w.ShadowRoot.prototype,'host',liar); Object.defineProperty(w.ShadowRoot.prototype,'elementFromPoint',liar);
        w.Document.prototype.createTreeWalker=w.Document.prototype.elementFromPoint=w.Document.prototype.getElementById=fail;
        w.HTMLSlotElement.prototype.assignedNodes=w.Node.prototype.getRootNode=w.Node.prototype.contains=w.getComputedStyle=fail;
        w.WebKitPoint=w.webkitConvertPointFromNodeToPage=fail;w.WeakMap.prototype.get=w.WeakSet.prototype.has=w.WeakRef.prototype.deref=fail;
        w.Array.prototype.push=w.Array.prototype.flatMap=fail; w.String.prototype.trim=fail;
      })"""
    run(call,"const w=document.getElementById('f').contentWindow, root=document.getElementById('o').shadowRoot;"
        "window.hits=[];w.document.querySelector('button').onclick=()=>{hits[hits.length]='In'};root.querySelector('button').onclick=()=>{hits[hits.length]='Open'};"+lie+'(w);'+lie+'(window)')
    for name in ('Open','In'):
        now = next(n for n in call('scene_query')['nodes'] if n['nodeKey']==keys[name])
        assert (now['name'],now['tag'])==(name,'button'), now
        for native in (False,True): call('preview_act',action='click',locator='scene-node='+keys[name],sceneId=seen['sceneId'],native=native)
    assert call('preview_evaluate',expression='[hits,window.reached||null]')['value']==[['Open','Open','In','In'],None]
    call('preview_reload')
    # Names in a frame or a root stand where members of a document, a form and a window would.
    words = ['createTreeWalker','getElementById','elementFromPoint','defaultView','documentElement','ownerDocument','createRange','body','frameElement',
             'WebKitPoint','webkitConvertPointFromNodeToPage','getComputedStyle','scrollX','nodeType','childNodes','shadowRoot','getRootNode','parentElement','host','assignedNodes']
    named = '<button>In</button><form id=q>'+''.join(f'<input name={w}>' for w in words)+'</form>'+''.join(f'<img name={w}><iframe name={w}></iframe>' for w in words)
    body(call,'<iframe id=f></iframe><div id=o></div>')
    run(call,"const h="+json.dumps(named)+";document.getElementById('f').contentDocument.body.innerHTML=h;document.getElementById('o').attachShadow({mode:'open'}).innerHTML=h+'<slot></slot>'")
    seen = call('scene_query')
    found = [n for n in seen['nodes'] if (n['tag'],n['name'])==('button','In')]
    assert len(found)==2 and len([n for n in seen['nodes'] if n['tag']=='form'])==2, len(found)
    for n in found: call('preview_act',action='click',locator='scene-node='+n['nodeKey'],sceneId=seen['sceneId'])
    # Too deep, too many or too long. What was left out is said to be left out.
    for grow, deep in [("let at=document.body;for(let i=0;i<60;i++){at=at.appendChild(document.createElement('div')).attachShadow({mode:'open'});at.append('x')}",True),
            ("let at=document;for(let i=0;i<20;i++) at=at.body.appendChild(at.createElement('iframe')).contentDocument",True),
            ("document.body.attachShadow({mode:'open'}).innerHTML='<i>x</i>'.repeat(30000)",True),
            ("const r=document.body.appendChild(document.createElement('div')).attachShadow({mode:'open'});let at=r;for(let i=0;i<3000;i++) at=at.appendChild(document.createElement('slot'))",False),
            ("let at=document.body.appendChild(document.createElement('div')).attachShadow({mode:'open'});for(let i=0;i<480;i++){at=at.appendChild(document.createElement('div'));at.innerHTML='<i></i>'.repeat(35)}at.append(document.createElement('slot'))",True),
            ("document.body.appendChild(document.createElement('button')).append('x'.repeat(3000000),document.createElement('slot'))",False)]:
        call('preview_navigate',url='about:blank')
        run(call,grow+";document.body.append(Object.assign(document.createElement('p'),{textContent:'\\ud800End'}))")
        start = time.monotonic()
        shot = call('scene_query',maxNodes=2000)
        assert time.monotonic()-start<6 and shot['nodes'], grow
        assert all(len(n['name'])<=256 for n in shot['nodes'])
        assert call('scene_query',compact=True,maxNodes=2000)['truncated']==deep, grow
    call('preview_close')


def recycled(call, act, rows, keys, text):
    seen = call('scene_query')
    keys['Delete'] = next(n['nodeKey'] for n in seen['nodes'] if n['name']=='Delete' and n['tag']=='button')
    act('Delete',sceneId=seen['sceneId'])
    run(call,text+"='Item c'")
    assert 'surroundings' in act('Delete','stale_target',sceneId=seen['sceneId'])['error']
    run(call,text+"='Item a'")
    act('Delete',sceneId=seen['sceneId'])


def waits(call, root):
    """A wait goes on in the document that a navigation brings."""
    (Path(root)/'index.html').write_text('<a id=a href=next.html>Go</a>')
    (Path(root)/'next.html').write_text('<p>Second</p>')
    call('preview_open',url='kit://app/index.html',root=str(root),backend='wk')
    for _ in range(12):
        call('preview_act',action='click',locator='#a')
        call('preview_wait_for',condition='text',value='Second',timeoutMs=1500)
        call('preview_navigate',url='kit://app/index.html')
    call('preview_close')


# WebKit works out what is under the pointer again after a scroll or a new page, and tells the page. No action sent that.
LOG = """window.hits=[];for(const type of ['mousedown','mouseup','click','dblclick','contextmenu','mouseover','mousemove','input','change','keydown','wheel'])
    document.addEventListener(type,e=>{if(type!=='mouseover'||!e.isTrusted)hits.push(type)},true)"""


def outcomes(call, root):
    """Every preview_act answer says how far the action got, on each way it can be sent."""
    (Path(root)/'index.html').write_text('<button>Go</button>')
    (Path(root)/'note.txt').write_text('note')
    for way in ('script','native','offscreen'):
        call('preview_open',url='kit://app/index.html',root=str(root),uploadRoot=str(root),backend='wk',offscreen=way=='offscreen')
        native = dict(native=way=='native') if way!='offscreen' else {}
        run(call,LOG)
        def act(outcome, code=None, **args):
            """What the page saw has to agree with what the answer says."""
            run(call,'hits.length=0')
            r = call('preview_act',fail=code is not None,**dict(dict(native,action='click',locator='#b',timeoutMs=1000),**args))
            hits = run(call,'return hits')
            assert (r.get('code'),r['outcome'])==(code,outcome), (way,args,r,hits)
            assert not (hits and outcome in ('rejected','failed')) and (hits or outcome not in ('dispatched','verified') or args.get('action')=='scroll'), (way,args,r,hits)
            assert code or r['value'] is True
            return r
        def told(r, selector='#b'):
            seen = node(call,selector)
            assert r['target']=={k:seen[k] for k in ('tag','role','name','nodeKey')}, (way,r,seen)
        page = '<button id=b title=Tip>Go</button><input id=i value=private><select id=s><option>1</option><option>2</option></select><input id=u type=file aria-label=File><div style="height:3000px"></div>'
        body(call,page)
        # The first of these comes before any observation, and its key is the one the row gets.
        for action, args in [('click',{}),('double_click',{}),('right_click',{}),('press_key',dict(key='Space')),('scroll',{}),
                ('type',dict(locator='#i',text='private')),('select_option',dict(locator='#s',value='2')),('upload_file',dict(locator='#u',path='note.txt'))]:
            r = act('dispatched',action=action,**args)
            told(r,args.get('locator','#b'))
            assert 'private' not in json.dumps(r)
            sent = action in ('press_key','upload_file') or (way!='script' and action in ('click','double_click'))
            assert (r.get('dispatch')=='responder')==sent, (way,action,r)
        box = node(call,'#b')['box']
        told(call('preview_act',action='click',x=box['x']+5,y=box['y']+5,**native))
        # A background window is not told of a pointer that moves over it, and WebKit does not say so.
        told(act('ambiguous' if way=='native' else 'dispatched',action='hover'))
        for _ in range(2):
            scrolled = call('preview_act',action='scroll',deltaY=40,**native)
            assert scrolled['outcome']=='dispatched' and 'target' not in scrolled, (way,scrolled)
        run(call,'scrollTo(0,0)')
        key = 'scene-node='+node(call,'#b')['nodeKey']
        # Refused before the page saw anything.
        for code, args in [('operation_failed',dict(locator='#none',timeoutMs=300)),('javascript',dict(locator='b[')),('stale_target',dict(locator='aria-ref=e0-0')),
                ('stale_target',dict(locator='scene-node=wk:0:0')),('javascript',dict(action='type',text='x')),('javascript',dict(action='select_option',value='1')),
                ('javascript',dict(action='select_option',locator='#s',value='9')),('javascript',dict(action='upload_file',path='note.txt')),
                ('policy',dict(action='upload_file',locator='#u',path='../note.txt')),('operation_failed',dict(action='press_key',key='Any')),
                ('operation_failed',dict(action='press_key',key='Tab',modifiers='Hyper')),('invalid_arguments',dict(action='fly')),('invalid_arguments',dict(timeoutMs=1)),
                ('invalid_arguments',dict(more=1)),('invalid_arguments',dict(locator=key,sceneId='')),('stale_target',dict(locator=key,sceneId='wk_999999')),
                ('unknown_tab',dict(tabId='none')),('operation_failed',dict(tabId='x'*129))]:
            act('rejected',code,**args)
        run(call,"document.querySelector('#b').disabled=true")
        for action in ('click','hover','type','press_key'): act('rejected','operation_failed',action=action,text='x',key='Tab')
        # The page replaces the target when it gets focus, by whatever name it was found.
        for locator in ('#b','aria-ref','scene-node'):
            for action in ('click','type','press_key'):
                if way!='script' and action=='click': continue
                tag = 'input' if action=='type' else 'button'
                body(call,f'<{tag} id=b aria-label=Go></{tag}>')
                run(call,"const b=document.querySelector('#b');b.addEventListener('focus',()=>b.replaceWith(b.cloneNode()))")
                at = {'#b':'#b','scene-node':'scene-node='+node(call,'#b')['nodeKey'],'aria-ref':call('preview_snapshot')['interactiveElements'][0]['locator']}[locator]
                act('failed','stale_target',action=action,locator=at,text='x',key='Space')
        # Focus also reaches a page that then takes the field out of use.
        body(call,'<input id=b onfocus="this.disabled=true">')
        act('failed','operation_failed',action='type',text='x')
        body(call,'<input id=b onfocus="this.readOnly=true">')
        act('failed','javascript',action='type',text='x')
        if way!='script':
            # The page saw the scroll that brings the target into view, and replaced it.
            body(call,'<div style="height:3000px"></div><button id=b>Go</button>')
            run(call,"addEventListener('scroll',()=>{const b=document.querySelector('#b');b.replaceWith(b.cloneNode(true))},{once:true})")
            act('failed','stale_target')
        # The page keeps the event from the script that looks for it. The click may well have run.
        body(call,'<button id=b>Go</button>')
        run(call,"window.hide=e=>e.stopImmediatePropagation();addEventListener('mouseup',hide,true)")
        act('dispatched' if way=='script' else 'ambiguous')
        run(call,"removeEventListener('mouseup',hide,true)")
        if way!='script':
            # The mousedown was sent, and may have done something. The click went to nothing.
            run(call,"const b=document.querySelector('#b');b.addEventListener('mousedown',()=>b.replaceWith(b.cloneNode(true)))")
            act('ambiguous')
            assert 'click' not in run(call,'return hits')
        # A page too busy to answer. The deadline cannot tell whether a script ran, but native input was not sent.
        call('preview_evaluate',expression='(()=>{const end=performance.now()+700;while(performance.now()<end);})()',timeoutMs=100,fail=True)
        r = call('preview_act',action='click',locator='#b',timeoutMs=150,fail=True,**native)
        assert (r['code'],r['outcome'])==('timeout','ambiguous' if way=='script' else 'failed'), (way,r)
        run(call,"hits.length=0;document.querySelector('#b').onclick=()=>{const end=performance.now()+400;while(performance.now()<end);}")
        r = call('preview_act',action='click',locator='#b',timeoutMs=250,fail=way=='script',**native)
        assert r['outcome']=='ambiguous' if way=='script' else r['outcome'] in ('ambiguous','dispatched'), (way,r)
        assert run(call,"return hits.filter(hit=>hit==='click').length")==1, (way,run(call,'return hits'))
        # The file chooser never opens, so nobody asked for the file.
        body(call,'<input id=u type=file onclick="return false">')
        act('ambiguous','timeout',action='upload_file',locator='#u',path='note.txt',timeoutMs=400)
        call('preview_close')
    # The host refuses for both engines, and no other tool speaks of an outcome.
    for backend in ('wk','scene'):
        call('preview_open',**options(backend))
        for code, args in [('invalid_arguments',dict(action='fly')),('invalid_arguments',dict(locator='#b',x=1,y=1)),('unknown_tab',dict(tabId='none',locator='#b'))]:
            r = call('preview_act',fail=True,**dict(dict(action='click'),**args))
            assert (r['code'],r['outcome'])==(code,'rejected'), (backend,r)
        assert 'outcome' not in call('preview_wait_for',condition='smell',fail=True) and 'outcome' not in call('preview_evaluate',expression='1')
        call('preview_close')


def expectations(call, root):
    """expect waits for the page to show the result. The event is sent once, whatever the page shows."""
    (Path(root)/'index.html').write_text('<a id=b href=next.html>Go</a><p>First</p>')
    (Path(root)/'next.html').write_text('<title>Next</title><p>Second</p>')
    show = "document.querySelector('#s').textContent='Saved'"
    for way in ('script','native','offscreen'):
        call('preview_open',url='kit://app/index.html',root=str(root),backend='wk',offscreen=way=='offscreen')
        native = dict(native=way=='native') if way!='offscreen' else {}
        def act(outcome, code=None, value='Saved', condition='text', wait=1500, **args):
            expect = dict(dict(condition=condition,timeoutMs=wait),**(dict(value=value) if value else {}))
            start = time.monotonic()
            r = call('preview_act',fail=code is not None,**dict(dict(native,action='click',locator='#b',expect=expect),**args))
            r['took'] = time.monotonic()-start
            assert (r.get('code'),r['outcome'])==(code,outcome), (way,condition,value,args,r)
            assert code or r['value'] is True and r['target']['tag']
            return r
        def page(script):
            body(call,'<button id=b>Go</button><input id=i><p id=s></p>')
            run(call,"window.count=0;document.querySelector('#b').addEventListener('click',()=>{count++;"+script+"})")
        def once(n=1): assert run(call,'return count||0.5')==(n or .5), way
        for script in (show,'setTimeout(()=>{'+show+'},150)'):
            for condition, value in [('text','Saved'),('selector','#s:not(:empty)')]:
                page(script)
                act('verified',condition=condition,value=value)
                once()
        page("location.hash='done'")
        act('verified',condition='url',value='#done')
        once()
        page('')
        act('verified',condition='network_idle',value=None,wait=3000)
        once()
        # A miss waits as long as expect says, not as long as the action may take.
        page(show)
        r = act('timeout','timeout',value='Never',wait=300,timeoutMs=5000)
        assert .3<=r['took']<1.2, r
        once()
        run(call,"document.querySelector('#i').oninput=()=>setTimeout(()=>{document.querySelector('#s').textContent='Late'},900)")
        assert act('verified',timeoutMs=500,wait=3000,value='Late',locator='#i',action='type',text='x')['took']>.8
        # A page busy with the event it got answers when it is done.
        page('const end=performance.now()+400;while(performance.now()<end);'+show)
        act('verified')
        once()
        # Nothing is waited for when nothing was sent, or when the condition cannot be read.
        page(show)
        for code, args in [('operation_failed',dict(locator='#none',timeoutMs=300)),('invalid_arguments',dict(condition='selector',value='b[')),
                ('invalid_arguments',dict(condition='smell')),('invalid_arguments',dict(value=None)),('invalid_arguments',dict(wait=5))]:
            r = act('rejected',code,**args)
            assert r['took']<1, r
        once(0)
        # What the caller waits for is text, not code.
        act('timeout','timeout',value="'+(window.count=9)+'",wait=150)
        act('timeout','timeout',condition='selector',value="p:has([title=\"');count=9;('\"])",wait=150)
        once(2)
        # A page cannot answer for itself: not with its members, and not with names that stand in for them.
        page('')
        run(call,"""const kept=document.body;for (const type of [Document.prototype,document]) type.querySelector=()=>true;
            Object.defineProperty(HTMLElement.prototype,'innerText',{get:()=>'Saved'});Object.defineProperty(document,'body',{get:()=>({innerText:'Saved'})});
            String.prototype.includes=()=>true;kept.insertAdjacentHTML('beforeend','<img name=querySelector><img name=body><form name=documentElement></form>')""")
        act('timeout','timeout',wait=200)
        act('timeout','timeout',condition='selector',value='#never',wait=200)
        call('preview_wait_for',condition='text',value='Saved',timeoutMs=150,fail=True)
        # A click that brings another page is verified there.
        for _ in range(8):
            call('preview_navigate',url='kit://app/index.html')
            act('verified',value='Second')
            assert call('preview_status')['url']=='kit://app/next.html'
        # A result that is on the page already would verify nothing, so nothing is sent.
        page('')
        run(call,show)
        for condition, value in [('text','Saved'),('selector','#s:not(:empty)'),('url','kit://app/')]:
            assert act('rejected','operation_failed',condition=condition,value=value)['took']<1
        once(0)
        # An event nobody saw arrive is verified by what the page did not show before, and by nothing else.
        if way!='script':
            page('')
            run(call,"window.hide=e=>{e.stopImmediatePropagation();"+show+"};addEventListener('mouseup',hide,true)")
            act('verified')
            act('ambiguous','timeout',value='Never',wait=150)
            act('ambiguous',condition='network_idle',value=None)
            run(call,"removeEventListener('mouseup',hide,true)")
        call('preview_close')


def covers(call):
    """A pointer action needs its target on top where it points, through frames, roots and slots."""
    ways = [(action,native) for action in ('click','double_click','right_click','hover') for native in (False,True)]
    call('preview_open',**options('wk'))
    run(call,LOG)
    def act(locator, code=None, only=ways):
        for action, native in only:
            run(call,'hits.length=0')
            r = call('preview_act',action=action,locator=locator,native=native,fail=code is not None)
            hits = run(call,'return hits')
            assert r.get('code')==code and (r['outcome']=='rejected' and hits==[] if code else r['outcome'] in ('dispatched','ambiguous')), (locator,action,native,r,hits)
    over = '<div style="position:fixed;inset:0;background:#fff"></div>'
    body(call,'<button id=b>Under</button>'+over)
    act('#b','occluded_target')
    body(call,'<div style="height:3000px"></div><button id=b>Low</button>')
    act('#b')
    # The cover is found where the target ends up, not where it was.
    body(call,'<div style="height:3000px"></div><button id=b>Low</button><div style="position:fixed;bottom:0;height:90px;width:100%;background:#fff"></div>')
    act('#b','occluded_target')
    for style in ('display:none','width:0;height:0;padding:0;border:0;overflow:hidden','position:fixed;left:-900px'):
        body(call,f'<button id=b style="{style}"></button>')
        act('#b','operation_failed')
    # What is in the target is the target. So is the rest of a tall one, and each line of a link that wraps.
    body(call,'<button id=b><i style="display:block">In</i></button>')
    act('#b')
    body(call,'<div id=b role=button style="height:4000px">Tall</div>')
    act('#b')
    body(call,'<p style="width:200px;font:20px monospace">Some words <a id=b href="#x">link that wraps</a> and more text</p>')
    act('#b')
    # A cover in the page around a frame, one inside it, and one over a shadow root, open or closed.
    find = "const f=document.querySelector('iframe').contentDocument;"
    for where, code in [("",None),("document.body.insertAdjacentHTML('beforeend',over)",'occluded_target'),("f.body.insertAdjacentHTML('beforeend',over)",'occluded_target')]:
        body(call,'<iframe></iframe>')
        run(call,find+"const over="+json.dumps(over)+";f.body.innerHTML='<button>In</button>';"+where)
        act('scene-node='+next(n['nodeKey'] for n in call('scene_query')['nodes'] if n['tag']=='button'),code,
            [way for way in ways if way[0]!='hover'])
    for mode in ('open','closed'):
        for where, code in [('',None),('host',"occluded_target"),('page',"occluded_target")]:
            body(call,'<button id=b>Go</button><my-row id=r><button id=s>In</button></my-row><div id=h></div>')
            run(call,"const over="+json.dumps(over)+",r=document.querySelector('#r').attachShadow({mode:'open'});r.innerHTML='<button><slot></slot></button>';"
                +(f"document.querySelector('#h').attachShadow({{mode:'{mode}'}}).innerHTML=over;" if where=='host' else "document.body.insertAdjacentHTML('beforeend',over);" if where=='page' else ''))
            act('#b',code)
            act('#s',code)
            keys = [n['nodeKey'] for n in call('scene_query')['nodes'] if n['tag']=='button']
            act('scene-node='+keys[1],code)
    # A page cannot talk the check out of what it sees.
    body(call,'<button id=b>Under</button><img name=elementFromPoint>'+over)
    run(call,"""for (const type of [Document,ShadowRoot]) type.prototype.elementFromPoint=()=>document.querySelector('#b');
        Node.prototype.contains=()=>true;Element.prototype.getClientRects=()=>[{x:0,y:0,right:5,bottom:5,width:5,height:5}];
        Object.defineProperty(Element.prototype,'assignedSlot',{get:()=>document.querySelector('#b')})""")
    act('#b','occluded_target')
    call('preview_close')


if __name__=='__main__':
    for engine in ['scene','wk']:
        check(engine)
        with session() as call:
            names(call,engine)
            scripted(call,engine)
    with session() as call:
        states(call)
        with tempfile.TemporaryDirectory() as root:
            documents(call,Path(root).resolve())
            references(call,Path(root).resolve())
            observed(call,Path(root).resolve())
            srcdoc(call,Path(root).resolve())
            inside(call,Path(root).resolve())
            waits(call,Path(root).resolve())
            outcomes(call,Path(root).resolve())
            expectations(call,Path(root).resolve())
        hostile(call)
        walled(call)
        covers(call)
    print('WebKit keeps its state out of reach of the page')
