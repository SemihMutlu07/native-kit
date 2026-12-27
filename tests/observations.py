"""Agent observations should reconstruct the next compact frame, without sending unchanged rows."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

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
        document.addEventListener(type,()=>hits.push(type),true)"""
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
        hostile(call)
    print('WebKit keeps its state out of reach of the page')
