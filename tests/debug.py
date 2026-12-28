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


def commands(result):
    """What the commands printed, after the status line and the six lines of the Scene block."""
    lines = result.stdout.splitlines()
    assert lines[0].startswith('default  step') and lines[1].startswith("Scene's view of the finding"), lines
    assert [line.split()[0] for line in lines[2:7]]==['id','check','selector','element','audit'], lines
    return lines[7:]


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
    lines = commands(result)
    assert result.returncode==0 and [l.split()[-1] for l in lines[:5]]==['load','clock','scroll','#go','clock'], result
    first, second = [json.loads(line) for line in lines if line.startswith('{')]
    assert all(first[k]==second[k] for k in ('contentHash','nodes','clockMs')) and first['nodes'][0]['name']=='Done' and first['nodes'][0]['box']['y']==826, first
    # Like the browser's nearest alignment, a control that already spans the viewport or
    # starts before the page origin needs no scroll, so none is recorded.
    for style in ['top:-100px;height:2000px','top:-10px;height:40px','left:-10px;width:60px']:
        result = below(f'<button id="go" style="position:absolute;{style}" onclick="this.textContent=`Done`">Go</button>')
        lines = commands(result)
        assert result.returncode==0 and [l.split()[-1] for l in lines[:4]]==['load','clock','#go','clock'], (style,result)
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
        lines = commands(result)
        assert result.returncode==0 and [l.split()[-1] for l in lines[:6]]==['load','clock','#list','scroll','#go','clock'], (overflow,result)
        assert lines[2].endswith('scroll #list'), lines
        first, second = [json.loads(line) for line in lines if line.startswith('{')]
        assert all(first[k]==second[k] for k in ('contentHash','nodes','clockMs')) and first['nodes'][0]['name']=='Done', (overflow,first)
    (site/'index.html').write_text(HTML)
    for invalid in ['{}', '[]', '{', json.dumps(dict(version=1,issues=[issue])) + ' trailing']:
        saved.write_text(invalid)
        failure=subprocess.run(cmd,input='exit\n',text=True,capture_output=True,timeout=5)
        assert failure.returncode==2 and failure.stderr and not failure.stdout, failure


def quiet(text):
    """No character that a terminal acts on, apart from the end of a line."""
    return not any(ord(c)<32 and c!='\n' or 127<=ord(c)<160 for c in text)


def choose(site):
    """An issue opens by its id in either file. The id is data from a file, so it is never trusted in print."""
    (site/'index.html').write_text('<!doctype html><button id="a">First</button><button id="b">Second</button>')
    saved = site/'ids.json'
    def issue(name, **fields):
        return dict(page='index.html',variant='original',width=390,height=844,steps=[],check='unnamed',selector=name,detail='',widths=[[390,390]],**fields)
    def run(issues, pick, *more):
        saved.write_text(json.dumps(dict(version=1,issues=issues)))
        return subprocess.run([CLI,'debug',site,'--replay',saved,'--issue',pick,*more],input='',text=True,capture_output=True,timeout=8)
    def opened(issues, pick):
        result = run(issues, pick, '--json')
        assert result.returncode==0, result
        return json.loads(result.stdout)['selector']
    named = [issue('#a',id='0123456789ab'),issue('#b',id='ba9876543210')]
    assert opened(named,'ba9876543210')=='#b' and opened(named[::-1],'ba9876543210')=='#b'
    assert opened(named,'2')=='#b' and opened([issue('#a'),issue('#b')],'2')=='#b'
    # An id that reads as a number wins over the position with that number.
    assert opened([issue('#a',id='2'),issue('#b',id='1')],'2')=='#a'
    assert opened([issue('#a',id=2),issue('#b',id=None)],'2')=='#b'
    for issues, pick, said in [
            (named,'nothing',['"0123456789ab"','"ba9876543210"']), (named,'3',['"0123456789ab"']), (named,'0',['"0123456789ab"']),
            ([issue('#a'),issue('#b')],'3',['from 1 to 2']), ([issue('#a')],'abc',['from 1 to 1']),
            ([issue('#a',id='x'),issue('#b'),issue('#b',id='x')],'x',['1, 3']),
            ([issue('#a',id=f'id{n}') for n in range(30)],'none',['"id7"','22 more']), ([],'1',['no issues'])]:
        failed = run(issues, pick)
        assert failed.returncode==2 and not failed.stdout and all(word in failed.stderr for word in said), (pick,failed)
        assert '"id8"' not in failed.stderr, failed
        told = run(issues, pick, '--json')
        assert told.returncode==2 and all(word in json.loads(told.stdout)['error'] for word in said), told
    hostile = ['\x1b]0;owned\x07','two\nlines\r','\x9b31m\x7f','\u00e9'*150000]
    failed = run([issue('#a',id=text) for text in hostile],'none')
    assert failed.returncode==2 and len(failed.stderr)<800 and quiet(failed.stderr) and failed.stderr.count('\n')==1, failed
    for text in hostile[:3]:
        for more in [(),('--json',)]:
            result = run([issue('#a',id=text)],text,*more)
            assert result.returncode==0 and quiet(result.stdout), result
    assert json.loads(result.stdout)['id']==text
    unused = subprocess.run([CLI,'debug',site,'--issue','abc'],input='',text=True,capture_output=True,timeout=8)
    assert unused.returncode==2 and '--replay' in unused.stderr, unused


def scene_view(site):
    """After the recorded steps, one block says what Scene has at the selector. It never judges the finding."""
    saved = site/'view.json'
    wide = 'white-space:nowrap;overflow:hidden;width:60px;display:block'
    (site/'index.html').write_text(f"""<!doctype html><style>body{{margin:0}}</style>
        <div style="overflow:hidden;width:100px;height:40px"><button id="cut" style="width:200px;height:30px">Pay</button></div>
        <a id="long" href="#" style="{wide}">Continue to the payment page</a>
        <div style="position:relative;height:40px"><button id="under" style="position:absolute;left:0;top:0;width:80px;height:30px">Under</button>
        <div style="position:absolute;left:0;top:0;width:90px;height:40px;background:#fff"></div></div>
        <p class="twin">One</p><p class="twin">Two</p><button id="gone" style="display:none">Gone</button>
        <button id="odd" aria-label="a&#27;[31m\x9bb">Odd</button>""")
    def view(check, selector, *more, **fields):
        issue = dict(id='0123456789ab',page='index.html',variant='original',width=390,height=844,steps=[],check=check,selector=selector,detail='',widths=[[390,390]])
        saved.write_text(json.dumps(dict(version=1,issues=[{**issue,**fields}])))
        result = subprocess.run([CLI,'debug',site,'--replay',saved,*more],input='',text=True,capture_output=True,timeout=8)
        assert result.returncode==0 and quiet(result.stdout), result
        assert not any(word in result.stdout.lower() for word in ('reproduced','fixed')), result
        return result.stdout if not more else json.loads(result.stdout)
    seen = view('clipped','#cut','--json')
    assert seen['source']=='scene' and seen['id']=='0123456789ab' and seen['check']=='clipped' and seen['selector']=='#cut', seen
    assert (seen['page'],seen['width'],seen['height'],seen['match'])==('index.html',390,844,'one'), seen
    assert seen['element']['role']=='button' and seen['element']['name']=='Pay' and seen['element']['box']['w']==200, seen
    assert seen['audit']==dict(kind='clip',result='reported',detail='clipped by ancestor bounds'), seen
    assert "check --replay" in seen['note'], seen
    for check, selector, kind, result in [
            ('text_clipped','#long','clip','reported'), ('text_clipped','#cut','clip','other'), ('clipped','#under','clip','none'),
            ('occluded','#under','occluded','reported'), ('occluded','#cut','occluded','none'),
            *[(check,'#cut',None,'not_comparable') for check in ('overflow','unnamed','keyboard','offscreen','resource','later')]]:
        audit = view(check,selector,'--json')['audit']
        assert (audit['kind'],audit['result'])==(kind,result), (check,selector,audit)
    for selector, match in [('.twin','many'),('#gone','none'),('#missing','none'),('a[','unreadable'),('','unreadable'),
                            (':is('*40+'a'+')'*40,'unreadable'),('#a'*200000,'unreadable')]:
        seen = view('clipped',selector,'--json')
        assert (seen['match'],seen['element'],seen['audit']['result'])==(match,None,'not_run'), (selector[:40],seen)
        assert len(json.dumps(seen))<6000, selector[:40]
    assert view('script_error','window','--json')['match']=='none'
    assert view('unnamed','#odd','--json')['element']['name']=='a\x1b[31m\x9bb'
    text = view('clipped','#cut')
    for line in ['id        "0123456789ab"','check     "clipped"','selector  "#cut" on "index.html" at 390 x 844','element   one match, "button" named "Pay", at 0.0,0.0 size 200.0 x 30.0',
                 'audit     Scene\'s clip audit reports "clipped by ancestor bounds"']:
        assert '  '+line in text.splitlines(), (line,text)
    assert 'not comparable' in view('unnamed','#cut') and 'more than one' in view('clipped','.twin') and 'cannot read' in view('clipped','a[')
    # The viewport is the failing one, and an old report without an id still opens.
    seen = view('clipped','#cut','--json',width=800,startWidth=390,id=None)
    assert seen['width']==800 and seen['id'] is None, seen
    odd = view(7,None,'--json')
    assert (odd['check'],odd['selector'],odd['match'])==('','','unreadable'), odd
    alone = subprocess.run([CLI,'debug',site,'--json'],input='',text=True,capture_output=True,timeout=8)
    assert alone.returncode==2 and '--replay' in json.loads(alone.stdout)['error'], alone
    # A page cannot steer the terminal through the other commands either.
    (site/'index.html').write_text('<!doctype html><button id="x&#27;[31m">a&#27;[31m\x9bb</button><div style="position:fixed;inset:0;background:#fff"></div>')
    result = subprocess.run([CLI,'debug',site],input='show\nquery button\nclick button\n',text=True,capture_output=True,timeout=8)
    assert result.returncode==1 and 'occluded' in result.stderr and quiet(result.stdout) and quiet(result.stderr), result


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
        choose(site)
        scene_view(site)
        keys(site)
        (site/'index.html').write_text(HTML)
        time_travel(site, os.environ)
        for engine in ['quickjs','jsc']:
            time_travel(site, dict(os.environ,DORMER_SCENE_WORKER=str(CLI.with_name('dormer-worker')),
                                    DORMER_SCENE_ROOT=str(site),DORMER_SCENE_JS=engine))
    print('Command, timeline and isolated worker replay passed')
