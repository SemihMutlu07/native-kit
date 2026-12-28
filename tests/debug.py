"""Exercise the public debugger and Scene timeline on a fresh local document."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

CLI = Path(os.getenv('DORMER_CLI', 'build/dormer')).resolve()
HTML = """<!doctype html><button id="go">Wait</button><input id="password" type="password">
<script>document.getElementById('go').onclick = () =>
    setTimeout(() => document.getElementById('go').textContent = 'Ready', 50)</script>"""


def session(commands, env=None):
    data = ''.join(json.dumps(dict(name=n, arguments=a)) + '\n' for n, a in commands)
    replies = subprocess.check_output([CLI, 'session'], input=data, text=True, env=env, timeout=30)
    values = list(map(json.loads, replies.splitlines()))
    assert len(values) == len(commands), values
    return values


def debug(site):
    script = """click #go
step 50
timeline
show
back
show
fork earlier
step 49
show
use default
forward
show
exit
"""
    result = subprocess.run([CLI, 'debug', './index.html'], input=script, text=True,
                            cwd=site, capture_output=True, timeout=10)
    assert result.returncode == 0, result
    lines = result.stdout.splitlines()
    assert [line for line in lines if line in ('Wait', 'Ready')] == ['Ready','Wait','Wait','Ready'], lines
    assert any('click' in line and '#go' in line for line in lines), lines
    assert any('earlier' in line for line in lines), lines
    repeated = 'resize 390 844\n' + 'fork probe\nclose probe\n' * 35 + 'timeline\nexit\n'
    reopened = subprocess.run([CLI,'debug'], input=repeated, text=True, capture_output=True, timeout=15)
    assert reopened.returncode == 0 and 'resize' in reopened.stdout and reopened.stdout.count('"closed":"probe"')==35, reopened
    random = subprocess.run([CLI, 'debug'], input="eval crypto.getRandomValues(new Uint8Array(1)).length\ntimeline\nback\n",
                            text=True, capture_output=True, timeout=5)
    assert random.returncode == 1 and 'randomness' in random.stderr and '> 0' not in random.stdout, random
    for error in ['use missing', 'fork default', 'seek 999', 'back', 'step -2', 'frames 3.5', 'type #field',
                  'close default', 'resize 0 90', 'scroll x', 'scroll -9223372036854775809']:
        failed = subprocess.run([CLI, 'debug'], input=error+'\neval 12345\n', text=True,
                                capture_output=True, timeout=5)
        assert failed.returncode == 1 and failed.stderr and '12345' not in failed.stdout, failed


def experiments(site):
    (site/'trial.html').write_text('<style>button{width:1800px;height:36px}</style><button id="go">Go</button>')
    commands = ['compare ["#go{display:none}","#go{width:100px}"]',
                'try narrow #go{width:100px}', 'query #go', 'use default', 'query #go']
    result = subprocess.run([CLI,'debug',site/'trial.html'],input='\n'.join(commands)+'\n',
                            text=True,capture_output=True,timeout=15)
    assert result.returncode == 0, result
    data = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
    assert data[0]['results'][0]['lostControls'] == 1 and data[0]['bestIndex'] == 1, data
    assert [v['nodes'][0]['box']['w'] for v in data[1:]] == [100,1800], data


def reproduce(site):
    folder = site/'catalog'
    folder.mkdir()
    (folder/'index.html').write_text("""<button hidden>First</button><input id=q value=old>
        <button onclick="this.textContent=document.getElementById('q').value">Find</button>""")
    selector = 'html > body:nth-of-type(1) > button:nth-of-type(2)'
    steps = [dict(action='type',selector='#q',text='Dormer test'), dict(action='click',selector=selector)]
    issue = dict(page='catalog/index.html',variant='original',width=864,startWidth=390,height=844,steps=steps)
    saved = site/'report.json'
    saved.write_text(json.dumps(dict(version=1,issues=[dict(issue,steps=[]), issue])))
    cmd = [CLI,'debug',site,'--replay',saved]
    result = subprocess.run([*cmd,'--issue','2'],input=f"timeline\nquery {selector}\nback\nquery {selector}\n",
                            text=True,capture_output=True,timeout=8)
    assert result.returncode==0 and 'click' in result.stdout, result
    states = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
    assert [s['viewport']['width'] for s in states]==[864,390]
    assert all(s['nodes'][0]['name']=='Dormer test' for s in states)
    for changes in [dict(steps=[dict(action='eval',selector='1')]),dict(steps=steps*2),
                    dict(width=0),dict(variant='long-text'),dict(page='../index.html'),dict(page='/index.html'),
                    dict(steps=[dict(action='press',key='Tab',selector='#q')]),dict(steps=[dict(action='press',selector='#q')]),
                    dict(steps=[dict(action='select',index=1,selector='#q')])]:
        saved.write_text(json.dumps(dict(version=1,issues=[{**issue,**changes}])))
        failure = subprocess.run(cmd,input='eval 12345\n',text=True,capture_output=True,timeout=5)
        assert failure.returncode==2 and failure.stderr and not failure.stdout, failure
    # A report is data. Encoded traversal and absolute URLs must never choose a file
    # outside the build, and JSON smuggled into a step must stay a literal string.
    inner = [CLI,'debug',folder,'--replay',saved]
    for page in ['%2e%2e/index.html','..%2findex.html','..\\index.html','http://localhost/index.html','//localhost/index.html',
                 'kit://app/index.html','file:///index.html','./index.html','index.html?a=.html','index.html#a.html']:
        saved.write_text(json.dumps(dict(version=1,issues=[dict(issue,page=page,steps=[])])))
        failure = subprocess.run(inner,input='show\n',text=True,capture_output=True,timeout=5)
        assert failure.returncode==2 and failure.stderr and not failure.stdout, (page,failure)
    smuggled = 'x","locator":"#go","clear":false,"native":true,"y":"'
    saved.write_text(json.dumps(dict(version=1,issues=[dict(issue,steps=[dict(steps[0],text=smuggled),steps[1]])])))
    result = subprocess.run(cmd,input=f'query {selector}\n',text=True,capture_output=True,timeout=8)
    assert result.returncode==0 and json.loads(result.stdout.splitlines()[-1])['nodes'][0]['name']==smuggled, result
    saved.write_text(json.dumps(dict(version=1,issues=[dict(issue,steps=[dict(action='click',selector='#q","native":true,"x":"')])])))
    failure = subprocess.run(cmd,input='show\n',text=True,capture_output=True,timeout=5)
    assert failure.returncode==2 and 'target' in failure.stderr and not failure.stdout, failure
    # The checker scrolls before acting. Scene records that scroll and still rejects what it cannot reach.
    saved.write_text(json.dumps(dict(version=1,issues=[dict(issue,page='index.html',width=390,
        steps=[dict(action='click',selector='#go')])])))
    def below(markup, commands='timeline\nquery #go\nback\nback\nforward\nforward\nquery #go\n'):
        (site/'index.html').write_text('<!doctype html>'+markup)
        return subprocess.run(cmd,input=commands,text=True,capture_output=True,timeout=8)
    spacer = '<div style="height:1200px"></div>'
    button = '<button id="go" onclick="this.textContent=`Done`">Go</button>'
    result = below(spacer+button+spacer)
    lines = result.stdout.splitlines()
    assert result.returncode==0 and [l.split()[-1] for l in lines[1:6]]==['load','clock','scroll','#go','clock'], result
    first, second = [json.loads(line) for line in lines if line.startswith('{')]
    assert all(first[k]==second[k] for k in ('contentHash','nodes','clockMs')) and first['nodes'][0]['name']=='Done' and first['nodes'][0]['box']['y']==826, first
    # Like the browser's nearest alignment, a control that already spans the viewport or
    # starts before the page origin needs no scroll, so none is recorded.
    for style in ['top:-100px;height:2000px','top:-10px;height:40px','left:-10px;width:60px']:
        result = below(f'<button id="go" style="position:absolute;{style}" onclick="this.textContent=`Done`">Go</button>')
        lines = result.stdout.splitlines()
        assert result.returncode==0 and [l.split()[-1] for l in lines[1:5]]==['load','clock','#go','clock'], (style,result)
    for markup, reason in [
            (spacer+button+'<div style="position:fixed;inset:0;background:#fff"></div>','occluded'),
            ('<button id="go" style="position:fixed;top:2000px">Go</button>','could not scroll'),
            ('<button id="go" style="position:absolute;left:-500px">Go</button>','could not scroll'),
            ('<div style="height:100px;overflow:clip">'+spacer+button+'</div>','could not scroll')]:
        failure = below(markup,'eval 12345\n')
        assert failure.returncode==2 and reason in failure.stderr and not failure.stdout, (markup,failure)
    # A control inside a box that scrolls needs the box scrolled, then the page. A script can
    # scroll hidden overflow too. Each scroll is its own step, and history rebuilds both.
    for overflow in ['auto','hidden']:
        result = below(spacer+f'<div id="list" style="height:100px;overflow:{overflow}">'+spacer+button+'</div>'+spacer,
            'timeline\nquery #go\nback\nback\nback\nforward\nforward\nforward\nquery #go\n')
        lines = result.stdout.splitlines()
        assert result.returncode==0 and [l.split()[-1] for l in lines[1:7]]==['load','clock','#list','scroll','#go','clock'], (overflow,result)
        assert lines[3].endswith('scroll #list'), lines
        first, second = [json.loads(line) for line in lines if line.startswith('{')]
        assert all(first[k]==second[k] for k in ('contentHash','nodes','clockMs')) and first['nodes'][0]['name']=='Done', (overflow,first)
    (site/'index.html').write_text(HTML)
    for invalid in ['{}', '[]', '{', json.dumps(dict(version=1,issues=[issue])) + ' trailing']:
        saved.write_text(invalid)
        failure=subprocess.run(cmd,input='exit\n',text=True,capture_output=True,timeout=5)
        assert failure.returncode==2 and failure.stderr and not failure.stdout, failure


def keys(site):
    """The checker sends a key to a focused control as two events and no default action."""
    (site/'index.html').write_text("""<!doctype html><button id="tab" role="tab">Tab</button><p id="log"></p><button id="last">Last</button><script>
        const log = text => document.getElementById('log').textContent += text + ';';
        const tab = document.getElementById('tab');
        for (const type of ['focus','keydown','keyup','click']) tab.addEventListener(type, e => log(type + (e.key ? ':' + e.key + ':' + e.code : '')));
        document.getElementById('last').addEventListener('focus', () => tab.focus());
        document.getElementById('last').addEventListener('keydown', () => log('stray'));
    </script>""")
    saved = site/'keys.json'
    def press(*steps):
        saved.write_text(json.dumps(dict(version=1,issues=[dict(page='index.html',variant='original',width=390,height=844,check='clipped',selector='#tab',
            steps=[dict(action='press',selector=selector,key=key) for selector,key in steps])])))
        return subprocess.run([CLI,'debug',site,'--replay',saved],input='query #log\ntimeline\nback\nback\nquery #log\n',text=True,capture_output=True,timeout=8)
    result = press(('#tab','Enter'),('#tab','Space'),('#tab','Escape'))
    assert result.returncode==0 and result.stdout.count('press_key #tab')==3, result
    after, before = [json.loads(line)['nodes'][0]['name'] for line in result.stdout.splitlines() if line.startswith('{')]
    first = 'focus;keydown:Enter:Enter;keyup:Enter:Enter;keydown: :Space;keyup: :Space;'
    assert after==first+'keydown:Escape:Escape;keyup:Escape:Escape;' and before==first, (after,before)
    # Focus moved on, so the key has nowhere to go.
    moved = press(('#last','Enter'))
    assert moved.returncode==2 and 'focus' in moved.stderr.lower() and not moved.stdout, moved


def time_travel(site, env):
    args = dict(url='kit://app/index.html', root=str(site), clock='manual', backend='scene')
    outputs = session([
        ('preview_open',args),
        ('preview_act',dict(locator='#password',action='type',text='never-in-timeline')),
        ('preview_act',dict(locator='#go',action='click')),
        ('clock_step',dict(mode='manual',deltaMs=50)),
        ('scene_timeline',{}),
        ('scene_seek',dict(step=2)),
        ('scene_query',dict(selector='#go')),
        ('tab_fork',dict(newTabId='branch', step=0)),
        ('preview_evaluate',dict(tabId='branch',expression="document.getElementById('password').value")),
        ('scene_seek',dict(step=3)),
        ('scene_query',dict(selector='#go')),
        ('scene_seek',dict(step=4)),
        ('scene_timeline',dict(limit=0)),
        ('preview_close',{}),
        ('preview_close',dict(tabId='branch')),
        ('preview_open',args),
        ('scene_experiment',dict(variants=[f'#go{{width:{n}px}}' for n in range(100,120)])),
        ('scene_timeline',{}),
        ('scene_motion',dict(selector='#go',frameCount=4,fps=20)),
        ('preview_close',{}),
    ], env)
    log=outputs[4]
    assert log['step']==log['lastStep']==3 and 'never-in-timeline' not in json.dumps(log)
    assert outputs[6]['nodes'][0]['name']=='Wait' and outputs[8]['value']==''
    assert outputs[10]['nodes'][0]['name']=='Ready'
    assert outputs[11]['code']==outputs[12]['code']=='invalid_arguments'
    assert outputs[13]['closed']=='default' and outputs[14]['closed']=='branch'
    assert [r['index'] for r in outputs[16]['results']] == list(range(20)), outputs[16]
    assert outputs[17]['lastStep']==0 and outputs[19]['closed']=='default'
    assert [s['clockMs'] for s in outputs[18]['samples']]==[0,50,100,150], outputs[18]


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dormer debug ') as folder:
        site=Path(folder).resolve()
        (site/'index.html').write_text(HTML)
        debug(site)
        experiments(site)
        reproduce(site)
        keys(site)
        (site/'index.html').write_text(HTML)
        time_travel(site, os.environ)
        for engine in ['quickjs','jsc']:
            time_travel(site, dict(os.environ,DORMER_SCENE_WORKER=str(CLI.with_name('dormer-worker')),
                                    DORMER_SCENE_ROOT=str(site),DORMER_SCENE_JS=engine))
    print('Command, timeline and isolated worker replay passed')
