"""Milestone 1 acceptance cases for identity and observation. Scene passes them all.

    python3 -B tests/future.py           every case must pass. Exits 1 until WebKit does too
    python3 -B tests/future.py --known   exits 0 only while the failures are exactly KNOWN

Measured on 2026-12-27:

replaced  Both backends reject a reference to a node that was replaced, and the patch removes
          one key and adds another.
state     WebKit rows carry no ARIA state, so aria-expanded leaves the patch empty. WebKit
          patches have no contentChanged field.
label     WebKit names the nav Primary in a full query and blanks it in the compact row.
reused    One node is given another item. WebKit refuses every sceneId, changed or not.
moved     WebKit does not take a scene-node= locator. Its nodeKey already stays with the node.
document  WebKit does not return documentId.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

CLI = Path(os.environ.get('DORMER_CLI', 'build/dormer')).resolve()
KNOWN = {('wk','state'), ('wk','label'), ('wk','reused'), ('wk','moved'), ('wk','document')}


def replaced(call, page):
    page("""document.body.innerHTML='<button id="b">Archive A</button>';
            document.getElementById('b').onclick=()=>{window.hit='A'}""")
    target = call('preview_snapshot')['interactiveElements'][0]['locator']
    before = call('scene_query',compact=True)
    old, = [n['nodeKey'] for n in before['nodes'] if n['name']=='Archive A']
    page("""const next=document.createElement('button'); next.id='b'; next.textContent='Archive B';
            next.onclick=()=>{window.hit='B'}; document.getElementById('b').replaceWith(next)""")
    acted = call('preview_act',action='click',locator=target)
    hit = call('preview_evaluate',expression='window.hit||null')['value']
    if 'error' not in acted or hit: return f'{target} dispatched to Archive {hit}'
    patch = call('scene_query',sinceSceneId=before['sceneId'])
    if old not in patch['removed'] or not any(n['name']=='Archive B' and n['nodeKey']!=old for n in patch['added']):
        return 'the patch kept the old key for the new node'


def state(call, page):
    page("""document.body.innerHTML='<button id="m" aria-expanded="false">Menu</button>'""")
    before = call('scene_query',compact=True)
    key, = [n['nodeKey'] for n in before['nodes'] if n['name']=='Menu']
    page("document.getElementById('m').setAttribute('aria-expanded','true')")
    patch = call('scene_query',sinceSceneId=before['sceneId'])
    if not any(n['nodeKey']==key for n in patch['changed']):
        return f"empty patch, contentChanged={patch.get('contentChanged')}"


def label(call, page):
    page("""document.body.innerHTML='<nav aria-label="Primary"><a href="#x">Home</a></nav>'""")
    name = lambda frame: next(n['name'] for n in frame['nodes'] if n['tag']=='nav')
    assert name(call('scene_query'))=='Primary'
    compact = name(call('scene_query',compact=True))
    if compact!='Primary': return f'compact name is {compact!r}'


def key_of(frame, name):
    key, = [n['nodeKey'] for n in frame['nodes'] if n['name']==name]
    return key


def click(call, key, **args):
    call('preview_evaluate',expression='window.hit=null')
    acted = call('preview_act',action='click',locator='scene-node='+key,**args)
    return acted, call('preview_evaluate',expression='window.hit')['value']


def reused(call, page):
    page("""document.body.innerHTML='<button id="r">Item 1</button>';
            document.getElementById('r').onclick=e=>{window.hit=e.target.textContent}""")
    before = call('scene_query',compact=True)
    key = key_of(before,'Item 1')
    acted, hit = click(call,key,sceneId=before['sceneId'])
    if hit!='Item 1': return f"unchanged target refused: {acted.get('error')}"
    page("document.getElementById('r').textContent='Item 2'")
    acted, hit = click(call,key,sceneId=before['sceneId'])
    if hit: return f'the reference to Item 1 dispatched to {hit}'
    if acted.get('code')!='stale_target': return f'expected stale_target, got {acted}'


def moved(call, page):
    page("""document.body.innerHTML='<button>One</button><button>Two</button><button>Three</button>';
            for (const b of document.body.children) b.onclick=()=>{window.hit=b.textContent}""")
    key = key_of(call('scene_query',compact=True),'Two')
    page("document.body.prepend(document.body.lastChild)")
    acted, hit = click(call,key)
    if hit!='Two': return f"the key for Two hit {hit}: {acted.get('error')}"


def document(call, page):
    build = """document.body.innerHTML='<button id="d">Go</button>';
               document.getElementById('d').onclick=()=>{window.hit='Go'}"""
    page(build)
    before = call('scene_query',compact=True)
    again = call('scene_query',sinceSceneId=before['sceneId'])
    assert 'error' not in call('preview_reload')
    page(build)
    after = call('scene_query',compact=True)
    # The new document has the same button. A reference to the old one must not reach it,
    # with or without the observation it came from.
    for extra in [dict(sceneId=before['sceneId']), {}]:
        acted, hit = click(call,key_of(before,'Go'),**extra)
        if hit or 'error' not in acted: return 'a reference outlived its document'
    if key_of(after,'Go')==key_of(before,'Go'): return 'the new document reissued a key'
    if call('scene_query',sinceSceneId=before['sceneId']).get('code')!='unknown_scene':
        return 'a patch crossed two documents'
    ids = [frame.get('documentId') for frame in (before,again,after)]
    if not all(ids) or ids[0]!=ids[1] or ids[0]==ids[2]: return f'documentId was {ids}'


def run(backend):
    with subprocess.Popen([CLI,'session'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as process:
        def call(name, **args):
            print(json.dumps(dict(name=name,arguments=args)),file=process.stdin,flush=True)
            return json.loads(process.stdout.readline())
        def page(script):
            done = call('preview_evaluate',expression='(()=>{'+script+'})()')
            assert 'error' not in done, done
        options = dict(backend=backend,url='about:blank',width=600,height=400)
        if backend=='scene': options['clock']='manual'
        assert 'error' not in call('preview_open',**options)
        results = {case.__name__: case(call,page) for case in (replaced,state,label,reused,moved,document)}
        process.stdin.close()
        assert process.wait(timeout=8)==0
    return results


if __name__=='__main__':
    failed = set()
    for backend in ['scene','wk']:
        for case, problem in run(backend).items():
            print(f"{backend:5} {case:8} {'FAIL  '+problem if problem else 'pass'}")
            if problem: failed.add((backend,case))
    if '--known' in sys.argv[1:]:
        assert failed==KNOWN, f'Known failures changed. Update KNOWN and the notes above: {sorted(failed^KNOWN)}'
        print('Observation baseline unchanged:',len(failed),'known failures')
    else: sys.exit(1 if failed else 0)
