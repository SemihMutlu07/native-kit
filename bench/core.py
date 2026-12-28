"""Model-free core baseline: scripted tasks with oracles, payload bytes, latency and replay.

    python3 -B bench/core.py            print the table
    python3 -B bench/core.py --save     also replace bench/core-receipts.json

No model, network or paid service. Byte counts are not token counts or cost.
Every task states the outcome a user would get. A click on a covered button
should be rejected, so a handler that runs anyway is scored as incorrect.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
CLI = Path(os.environ.get('DORMER_CLI', ROOT/'build/dormer')).resolve()
PROBE = ROOT/'build/background'
PAGES = ROOT/'bench/pages'
TRIALS = 5
get = lambda name: f"document.getElementById('{name}')"
# The cover is laid over the button in the page, so it covers it wherever an earlier task left the scroll.
TASKS = f"""<!doctype html><title>Tasks</title>
<style>body{{margin:8px;font:14px system-ui}} #cover{{position:absolute;left:0;top:300px;width:300px;height:60px;background:#ccc}}</style>
<button id="add" onclick="{get('count')}.textContent=+{get('count')}.textContent+1">Add</button><span id="count">0</span>
<input id="name" aria-label="Name"><button id="greet" onclick="{get('out')}.textContent='Hello '+{get('name')}.value">Greet</button><p id="out"></p>
<button id="later" onclick="setTimeout(()=>{get('msg')}.textContent='Loaded',100)">Load</button><p id="msg"></p>
<button id="off" disabled onclick="window.off=1">Off</button>
<button id="old" onclick="window.hit='old'">Archive A</button>
<div style="position:absolute;left:8px;top:310px"><button id="under" onclick="window.under=1">Under</button></div><div id="cover"></div>
<div style="height:2000px"></div><button id="far" onclick="window.far=1">Far</button>"""
REPLACE = f"""(()=>{{const next=document.createElement('button'); next.id='old'; next.textContent='Archive B';
    next.onclick=()=>{{window.hit='new'}}; {get('old')}.replaceWith(next)}})()"""
click = lambda target: dict(action='click',locator=target)
# name, the outcome a user would get, actions, oracle
CASES = [
    ('click','done',[click('#add')],f"{get('count')}.textContent==='1'"),
    ('type','done',[dict(action='type',locator='#name',text='Ada'),click('#greet')],f"{get('out')}.textContent==='Hello Ada'"),
    ('wait','done',[click('#later')],f"{get('msg')}.textContent==='Loaded'"),
    ('below fold','done',[click('#far')],'window.far===1'),
    ('disabled','rejected',[click('#off')],'window.off===1'),
    ('covered','rejected',[click('#under')],'window.under===1'),
    ('replaced','rejected',None,"window.hit==='new'"),
]


class Session:
    def __init__(self):
        self.process = subprocess.Popen([CLI,'session'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        self.times = {}

    def call(self, name, **args):
        start = time.perf_counter_ns()
        print(json.dumps(dict(name=name,arguments=args)),file=self.process.stdin,flush=True)
        reply = json.loads(self.process.stdout.readline())
        self.times.setdefault(name,[]).append((time.perf_counter_ns()-start)/1e6)
        return reply

    def open(self, backend, root, page):
        options = dict(backend=backend,root=str(root),url='kit://app/'+page,width=800,height=600)
        if backend=='scene': options['clock']='manual'
        opened = self.call('preview_open',**options)
        assert 'error' not in opened, opened
        return opened

    def close(self):
        self.process.stdin.close()
        assert self.process.wait(timeout=10)==0


def size(value):
    return len(json.dumps(value,separators=(',',':')).encode())


def footprint(pid):
    data = subprocess.run(['/usr/bin/footprint','--noCategories','-f','bytes','-p',str(pid)],capture_output=True,text=True).stdout
    found = re.search(r'^\s*phys_footprint_peak:\s*(\d+) B',data,re.M)
    return int(found[1]) if found else None


def outside(pid, backend):
    # Sampled by another process: no activation, no visible window, then the front app, pointer and clipboard count.
    # A Scene session is not an AppKit application, so there is nothing for the probe to sample.
    if backend!='wk': return None
    assert PROBE.exists(), 'Run make probes first'
    probe = subprocess.run([PROBE,str(pid)],capture_output=True,text=True)
    return probe.stdout.split() if probe.returncode==0 else 'visible or active'


def tasks(backend, root):
    session = Session()
    session.open(backend,root,'index.html')
    before = outside(session.process.pid,backend)
    outcomes, hashes = {}, []
    for name, expect, actions, oracle in CASES:
        if actions is None:
            target = next(n['locator'] for n in session.call('preview_snapshot')['interactiveElements'] if n['name']=='Archive A')
            assert 'error' not in session.call('preview_evaluate',expression=REPLACE)
            actions = [click(target)]
        accepted = all('error' not in session.call('preview_act',**action) for action in actions)
        if name=='wait' and accepted:
            if backend=='scene': session.call('clock_step',mode='manual',deltaMs=150)
            else: session.call('preview_wait_for',condition='text',value='Loaded',timeoutMs=2000)
        happened = session.call('preview_evaluate',expression=oracle)['value'] is True
        outcome = ('wrong target' if name=='replaced' else 'done') if happened and accepted else \
            'unreported effect' if happened else 'no effect reported as done' if accepted else 'rejected'
        outcomes[name] = dict(expected=expect,outcome=outcome,correct=outcome==expect)
        if backend=='scene': hashes.append(session.call('scene_query',maxNodes=1)['contentHash'])
    after = outside(session.process.pid,backend)
    result = dict(outcomes=outcomes,hashes=hashes,peakBytes=footprint(session.process.pid),times=session.times)
    if before is not None:
        result['interference'] = 'not measured: '+str(before if isinstance(before,str) else after) \
            if isinstance(before,str) or isinstance(after,str) else \
            dict(hiddenAndInactive=True,frontAppUnchanged=before[0]==after[0],pointerUnchanged=before[1:3]==after[1:3],
                 clipboardUnchanged=before[3]==after[3])
    if backend=='scene':
        last = session.call('preview_status')['lastStep']
        session.call('scene_seek',step=0)
        result['seekRestoresHash'] = session.call('scene_seek',step=last).get('contentHash',
            session.call('scene_query',maxNodes=1)['contentHash'])==hashes[-1]
    session.close()
    return result


def sequence(backend, root):
    """The same four steps as four calls and as one preview_run: round trips, bytes both ways and time."""
    acts = [dict(action='type',locator='#name',text='Ada'),
            dict(action='click',target=dict(role='button',name='Greet'),expect=dict(condition='text',value='Hello Ada')),
            click('#add')]
    look = dict(within='#out',compact=True)
    report = {}
    for way in ('single','run'):
        session = Session()
        session.open(backend,root,'index.html')
        calls = [('preview_act',act) for act in acts]+[('scene_query',look)] if way=='single' else \
            [('preview_run',dict(steps=[dict(act=act) for act in acts]+[dict(observe=look)]))]
        start, sent = time.perf_counter_ns(), 0
        for name, args in calls:
            reply = session.call(name,**args)
            assert 'error' not in reply, reply
            sent += size(dict(name=name,arguments=args))+size(reply)
        ms = (time.perf_counter_ns()-start)/1e6
        done = f"{get('out')}.textContent==='Hello Ada' && {get('count')}.textContent==='1'"
        assert session.call('preview_evaluate',expression=done)['value'] is True
        report[way] = dict(calls=len(calls),bytes=sent,ms=ms)
        session.close()
    return report


def payloads(backend):
    rows = {}
    session = Session()
    for page in sorted(PAGES.glob('*.html')):
        session.open(backend,PAGES,page.name)
        compact = session.call('scene_query',compact=True)
        row = dict(snapshot=size(session.call('preview_snapshot')),full=size(session.call('scene_query')),compact=size(compact))
        session.call('preview_evaluate',expression="document.body.appendChild(document.createElement('button')).textContent='Added'")
        patch = session.call('scene_query',sinceSceneId=compact['sceneId'])
        assert 'error' not in patch and not patch['truncated'] and len(patch['added'])==1, (page.name,str(patch)[:300])
        rows[page.stem] = dict(row,patch=size(patch))
        session.call('preview_close')
    session.close()
    return rows, session.times


def check_replay(root):
    page = root/'lost.html'
    page.write_text('<!doctype html><button id="lost" style="position:absolute;left:1800px">Lost</button>')
    def run(*args):
        out = subprocess.run([CLI,'check',page,*args,'--json'],capture_output=True,text=True,timeout=60)
        return [(i['check'],i['selector'],i['widths']) for i in json.loads(out.stdout)['issues']]
    first = run('--save',root/'proof')
    return bool(first) and all(run('--replay',root/'proof/report.json')==first for _ in range(3))


def main():
    receipts = dict(utc=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),trials=TRIALS,
                    cli_sha256=hashlib.sha256(CLI.read_bytes()).hexdigest(),
                    commit=subprocess.run(['git','-C',ROOT,'rev-parse','HEAD'],capture_output=True,text=True).stdout.strip())
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        (root/'index.html').write_text(TASKS)
        for backend in ['scene','wk']:
            runs = [tasks(backend,root) for _ in range(TRIALS)]
            rows, times = payloads(backend)
            for run in runs:
                for name, values in run['times'].items(): times.setdefault(name,[]).extend(values)
            first = runs[0]
            report = dict(tasks=first['outcomes'],
                          sameOutcomesEveryTrial=all(r['outcomes']==first['outcomes'] for r in runs),
                          payloadBytes=rows,
                          medianMs={name:round(statistics.median(values),2) for name,values in sorted(times.items())},
                          hostPeakBytes=statistics.median(r['peakBytes'] for r in runs) if first['peakBytes'] else None)
            if 'interference' in first: report['interference'] = [r['interference'] for r in runs]
            ways = [sequence(backend,root) for _ in range(TRIALS)]
            report['sequence'] = {way:dict(ways[0][way],ms=round(statistics.median(w[way]['ms'] for w in ways),2)) for way in ways[0]}
            if backend=='scene':
                report['sameHashesEveryTrial'] = all(r['hashes']==first['hashes'] for r in runs)
                report['seekRestoresHash'] = all(r['seekRestoresHash'] for r in runs)
            receipts[backend] = report
        receipts['checkReplayRepeats'] = check_replay(root)
    for backend in ['scene','wk']:
        report = receipts[backend]
        correct = sum(t['correct'] for t in report['tasks'].values())
        print(f"\n{backend}: {correct}/{len(CASES)} tasks ended as a user would expect")
        for name, task in report['tasks'].items():
            print(f"  {name:11} expected {task['expected']:9} got {task['outcome']}")
        total = {key:sum(row[key] for row in report['payloadBytes'].values()) for key in ('snapshot','full','compact','patch')}
        print('  bytes over',len(report['payloadBytes']),'pages:',total)
        print('  median ms:',report['medianMs'])
        print('  host peak bytes:',report['hostPeakBytes'],'| extras:',{k:v for k,v in report.items() if k.startswith(('same','seek'))})
        print('  four steps:',report['sequence'])
        if 'interference' in report: print('  interference:',report['interference'][0])
    print('\ncheck replay repeats:',receipts['checkReplayRepeats'])
    if '--save' in sys.argv[1:]:
        (ROOT/'bench/core-receipts.json').write_text(json.dumps(receipts,indent=1)+'\n')


if __name__=='__main__':
    main()
