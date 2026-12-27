"""Milestone 2 acceptance cases for the life of an action. They fail until it is built.

    python3 -B tests/future.py           every case must pass
    python3 -B tests/future.py --known   exits 0 only while the failures are exactly KNOWN

Every preview_act answer says how far the action got:

    rejected    nothing was sent to the page. Safe to send again.
    failed      it began, so the page may have seen focus or a scroll, but its event was not sent.
    dispatched  the event was sent. No expectation was given.
    verified    the event was sent and the condition in expect held.
    timeout     the event was sent and the condition did not hold in time. Do not send it again blindly.
    ambiguous   it was sent and nothing says whether it arrived. Do not send it again blindly.

A success also names its target as {tag, role, name}, with nodeKey where the engine has one.

below     A click reaches a control below the fold by scrolling to it.
covered   A click on a covered control is rejected as occluded_target, however it is dispatched.
outcome   Success says dispatched and names the target. Each refusal says rejected.
verified  expect waits for the page to show the result. A miss is a timeout, and the click ran once.
          A result that is on the page before the click cannot verify it, so that is rejected.
toggle    A click checks a checkbox, moves a radio choice and follows a label, with change events.
focus     A click or type moves focus, with blur and focus events.
rerender  A target replaced while the action is under way is not clicked: stale_target, failed.
inside    WebKit only. scene_query sees into open shadow roots and same-origin frames, and
          scene-node= acts there. Scene has neither.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

CLI = Path(os.environ.get('DORMER_CLI', 'build/dormer')).resolve()
KNOWN = set()
LOG = """window.hits=[];
for (const type of ['click','change','focus','blur']) document.addEventListener(type,e=>{
  if (e.target.id) hits.push(type+':'+e.target.id) },true);"""


def below(call, page):
    page('<div style="height:900px"></div><button id=b>Low</button>')
    acted = call('preview_act',action='click',locator='#b')
    if call.clicks()!=['click:b']: return f'not clicked: {acted}'


def covered(call, page):
    page('<button id=b>Under</button><div style="position:fixed;inset:0;background:#fff"></div>')
    ways = [{}] if call.backend=='scene' else [{},{'native':True}]
    for way in ways:
        acted = call('preview_act',action='click',locator='#b',**way)
        if call.clicks(): return f'a covered button was clicked {way}'
        if (acted.get('code'),acted.get('outcome'))!=('occluded_target','rejected'): return f'{way} answered {acted}'


def outcome(call, page):
    page('<button id=b>Go</button><button id=d disabled>Off</button>')
    acted = call('preview_act',action='click',locator='#b')
    if acted.get('outcome')!='dispatched': return f'a click answered {acted}'
    target = acted.get('target') or {}
    if {key:target.get(key) for key in ('tag','role','name')}!=dict(tag='button',role='button',name='Go'):
        return f'target was {target}'
    key = next(row['nodeKey'] for row in call('scene_query',compact=True)['nodes'] if row['name']=='Go')
    if target.get('nodeKey')!=key: return f'target key was {target.get("nodeKey")}, the row has {key}'
    page('<button id=b>Go</button><button id=d disabled>Off</button>')
    for refused in [dict(locator='#d'),dict(locator='#none'),dict(locator='scene-node='+key),dict(locator='#b',action='fly')]:
        acted = call('preview_act',**dict(dict(action='click',timeoutMs=300),**refused))
        if 'error' not in acted or acted.get('outcome')!='rejected': return f'{refused} answered {acted}'
    if call.clicks(): return f'a refusal reached the page: {call.clicks()}'
    typed = call('preview_act',action='type',locator='#b',text='x')
    if typed.get('outcome')!='rejected': return f'typing in a button answered {typed}'


def verified(call, page):
    later = "document.getElementById('b').onclick=()=>setTimeout(()=>{document.getElementById('s').textContent='Saved'},60)"
    page('<button id=b>Go</button><p id=s></p>',"document.getElementById('b').onclick=()=>{document.getElementById('s').textContent='Saved'}")
    acted = call('preview_act',action='click',locator='#b',expect=dict(condition='text',value='Saved',timeoutMs=1000))
    if acted.get('outcome')!='verified' or call.clicks()!=['click:b']: return f'a result on the page answered {acted}'
    # Saved is on the page now, so seeing it again would say nothing about a second click.
    again = call('preview_act',action='click',locator='#b',expect=dict(condition='text',value='Saved',timeoutMs=1000))
    if (again.get('code'),again.get('outcome'))!=('operation_failed','rejected') or call.clicks()!=['click:b']:
        return f'a result that was there already answered {again} after {call.clicks()}'
    page('<button id=b>Go</button><p id=s></p>',later)
    acted = call('preview_act',action='click',locator='#b',expect=dict(condition='text',value='Never',timeoutMs=200))
    if (acted.get('code'),acted.get('outcome'))!=('timeout','timeout'): return f'a missing result answered {acted}'
    if call.clicks()!=['click:b']: return f'the click ran {call.clicks()}'
    if call.backend=='wk':
        page('<button id=b>Go</button><p id=s></p>',later)
        acted = call('preview_act',action='click',locator='#b',expect=dict(condition='selector',value='#s:not(:empty)',timeoutMs=2000))
        if acted.get('outcome')!='verified' or call.clicks()!=['click:b']: return f'a late result answered {acted}'
    bad = call('preview_act',action='click',locator='#b',expect=dict(condition='smell'))
    if bad.get('code')!='invalid_arguments' or call.clicks()!=['click:b']: return f'a bad expectation answered {bad}'


def toggle(call, page):
    page('<input id=c type=checkbox><input id=r1 type=radio name=g checked><input id=r2 type=radio name=g><label id=l for=c>Agree</label>')
    read = lambda: call('preview_evaluate',expression="['c','r1','r2'].map(id=>document.getElementById(id).checked)")['value']
    for locator, checks, hits in [('#c',[True,True,False],['click:c','change:c']),('#r2',[True,False,True],['click:r2','change:r2']),
            ('#r2',[True,False,True],['click:r2']),('#l',[False,False,True],['click:l','click:c','change:c'])]:
        call('preview_evaluate',expression='hits.length=0')
        acted = call('preview_act',action='click',locator=locator)
        seen = [hit for hit in call.hits() if not hit.startswith(('focus','blur'))]
        if read()!=checks or seen!=hits: return f'{locator} left {read()} with {seen}: {acted}'
    row = next(row for row in call('scene_query',compact=True)['nodes'] if row['role']=='checkbox')
    if row.get('state')!={'checked':False}: return f'the row says {row.get("state")}'


def focus(call, page):
    page('<input id=a><input id=b><button id=c>Go</button>')
    active = lambda: call('preview_evaluate',expression='document.activeElement.id')['value']
    call('preview_act',action='click',locator='#a')
    if active()!='a': return f'a click left focus on {active()!r}'
    call('preview_act',action='type',locator='#b',text='x')
    if active()!='b': return f'typing left focus on {active()!r}'
    call('preview_act',action='click',locator='#c')
    moves = [hit for hit in call.hits() if hit.startswith(('focus','blur'))]
    if moves!=['focus:a','blur:a','focus:b','blur:b','focus:c']: return f'focus moved as {moves}'


def rerender(call, page):
    page('<input id=a><button id=b>Go</button>',"""document.getElementById('b').addEventListener('focus',()=>{
        document.getElementById('b').replaceWith(Object.assign(document.createElement('button'),{id:'b',textContent:'Go'})) })""")
    acted = call('preview_act',action='click',locator='#b',timeoutMs=500)
    if 'click:b' in call.hits(): return 'the replacement was clicked'
    if (acted.get('code'),acted.get('outcome'))!=('stale_target','failed'): return f'answered {acted}'


def inside(call, page):
    if call.backend=='scene':
        has = call('preview_evaluate',expression="typeof document.body.attachShadow")['value']
        return None if has=='undefined' else 'Scene has shadow roots now. Give it this case.'
    page('<p>Top</p><iframe id=f style="margin-left:100px"></iframe><div id=h></div>',
        """const root=document.getElementById('h').attachShadow({mode:'open'});
        root.innerHTML='<button>Shadow</button>'; root.firstChild.onclick=()=>hits.push('shadow');
        const inner=document.getElementById('f').contentDocument;
        inner.body.innerHTML='<button>In</button>'; inner.body.firstChild.onclick=()=>hits.push('frame')""")
    rows = {row['name']:row for row in call('scene_query',compact=True)['nodes']}
    for name, hit in [('Shadow','shadow'),('In','frame')]:
        if name not in rows: return f'no row for {name}: {sorted(rows)}'
        call('preview_evaluate',expression='hits.length=0')
        acted = call('preview_act',action='click',locator='scene-node='+rows[name]['nodeKey'])
        # The page's own log hears the click too, retargeted to the host or the frame.
        own = [seen for seen in call.hits() if ':' not in seen]
        if own!=[hit]: return f'{name} got {call.hits()}: {acted}'
    if rows['In']['box'][0]<100: return f"the frame's button is at {rows['In']['box']}, as if the frame were at the corner"


def run(backend):
    with subprocess.Popen([CLI,'session'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as process:
        def call(name, **args):
            print(json.dumps(dict(name=name,arguments=args)),file=process.stdin,flush=True)
            return json.loads(process.stdout.readline())
        def page(html, script=''):
            done = call('preview_evaluate',expression='(()=>{document.body.innerHTML='+json.dumps(html)+';hits.length=0;'+script+'})()')
            assert 'error' not in done, done
        call.backend = backend
        call.hits = lambda: call('preview_evaluate',expression='hits')['value']
        call.clicks = lambda: [hit for hit in call.hits() if hit.startswith('click')]
        options = dict(backend=backend,url='about:blank',width=600,height=400)
        if backend=='scene': options['clock']='manual'
        results = {}
        for case in (below,covered,outcome,verified,toggle,focus,rerender,inside):
            # Each case has its own page: a failed step in Scene asks for a reload.
            call('preview_close')
            assert 'error' not in call('preview_open',**options)
            assert 'error' not in call('preview_evaluate',expression='(()=>{'+LOG+'})()')
            try: results[case.__name__] = case(call,page)
            except (AssertionError,KeyError,StopIteration,TypeError) as problem: results[case.__name__] = f'{type(problem).__name__}: {problem}'[:200]
        process.stdin.close()
        assert process.wait(timeout=8)==0
    return results


if __name__=='__main__':
    failed = set()
    for backend in ['scene','wk']:
        for case, problem in run(backend).items():
            print(f"{backend:5} {case:8} {'FAIL  '+str(problem)[:150] if problem else 'pass'}")
            if problem: failed.add((backend,case))
    if '--known' in sys.argv[1:]:
        assert failed==KNOWN, f'Known failures changed. Update KNOWN and the notes above: {sorted(failed^KNOWN)}'
        print('Interaction baseline unchanged:',len(failed),'known failures')
    else: sys.exit(1 if failed else 0)
