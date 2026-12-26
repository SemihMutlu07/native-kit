"""Milestone 1 acceptance cases for identity and observation. Most fail today.

    python3 -B tests/future.py           every case must pass. Exits 1 until Milestone 1 lands
    python3 -B tests/future.py --known   exits 0 only while the failures are exactly KNOWN

Measured on 2026-12-27:

replaced  Scene keys a node by its HTML id. The observed scene-node=#b clicks the replacement
          and the patch renames the old row. WebKit holds the element: aria-ref is rejected
          as stale and the patch removes one key and adds another.
state     No row carries ARIA state on either backend, so aria-expanded changes nothing in a
          full query and the patch is empty. Scene also reports contentChanged false. WebKit
          patches have no contentChanged field.
label     Both full queries name the nav Primary. Both compact rows blank the name of a
          parent that is not interactive.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

CLI = Path(os.environ.get('DORMER_CLI', 'build/dormer')).resolve()
KNOWN = {('scene','replaced'), ('scene','state'), ('wk','state'), ('scene','label'), ('wk','label')}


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
        results = {case.__name__: case(call,page) for case in (replaced,state,label)}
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
