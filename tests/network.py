"""Shared offline fetch fixtures across manual Scene, workers, and WebKit checks."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

cli=Path(os.getenv("DORMER_CLI","build/dormer")).resolve()
site_html="""<!doctype html><p>Loading</p><button id="ready" hidden style="position:absolute;left:1800px">Ready</button>
<script>fetch('/data').then(r=>r.json()).then(data=>{
    if(data.title==='Ready')document.getElementById('ready').hidden=false
})</script>"""

def run(*args,code=0,**kw):
    result=subprocess.run([cli,*args],capture_output=True,text=True,timeout=35,**kw)
    assert result.returncode==code,(result.stdout[:500],result.stderr[:500])
    return result.stdout

with tempfile.TemporaryDirectory() as directory:
    root=Path(directory).resolve()
    site=root/'site'
    site.mkdir()
    page=site/'index.html'
    page.write_text(site_html)
    rules=[dict(url='/data',body=json.dumps({'title':'Ready','other':'sensitive-payload'}),delayMs=120)]
    mock=root/'routes.json'
    mock.write_text(json.dumps(rules))
    text=run('debug',page,'--network',mock,input="step 119\nshow\nstep 1\nshow\nback\nshow\nexit\n")
    assert text.count('Ready')==1,text
    for engine in (None,'quickjs','jsc'):
        env=dict(os.environ)
        if engine:
            env.update(DORMER_SCENE_WORKER=str(cli.with_name('dormer-worker')),
                       DORMER_SCENE_ROOT=str(site),DORMER_SCENE_JS=engine)
        ops=[
            ('preview_open',dict(backend='scene',clock='manual',url='kit://app/',root=str(site),network=rules)),
            ('clock_step',dict(mode='manual',deltaMs=119)),
            ('scene_query',dict(selector='#ready')),
            ('clock_step',dict(mode='manual',deltaMs=1)),
            ('scene_query',dict(selector='#ready')),
            ('preview_trace',{}),('scene_seek',dict(step=1)),('preview_trace',{}),
            ('tab_fork',dict(newTabId='again')),('clock_step',dict(tabId='again',mode='manual',deltaMs=1)),
            ('scene_query',dict(tabId='again',selector='#ready')),('preview_close',dict(tabId='again')),
            ('preview_reload',{}),('clock_step',dict(mode='manual',deltaMs=120)),
            ('scene_query',dict(selector='#ready')),('preview_close',{}),
        ]
        lines=''.join(json.dumps(dict(name=name,arguments=args))+'\n' for name,args in ops)
        results=list(map(json.loads,run('session',input=lines,env=env).splitlines()))
        assert len(results)==len(ops) and not any('error' in r for r in results),results
        assert not results[2]['nodes']
        for k in [4,10,14]: assert results[k]['nodes'][0]['name']=='Ready',results[k]
        assert 'sensitive-payload' not in json.dumps(results[5])
        assert [e['phase'] for e in results[7]['networkEntries'] if e['type']=='fixture']==['start']
    proof=root/'evidence'
    report=json.loads(run('check',site,'--network',mock,'--json','--minimize','--save',proof,code=1))
    assert report['networkMocked'] is True and any(i['selector']=='#ready' for i in report['issues']),report
    assert json.loads((proof/'repro.json').read_text())['networkMocked'] is True
    for source in ['report.json','repro.json']:
        run('debug',site,'--replay',proof/source,input='exit\n',code=2)
        replayed=run('debug',site,'--replay',proof/source,'--network',mock,input='query #ready\nexit\n')
        current=json.loads(replayed.splitlines()[-1])
        assert current['nodes'][0]['name']=='Ready' and 120<=current['clockMs']<165, current
    slow=root/'slow.json'
    slow.write_text(json.dumps([dict(rules[0],delayMs=60000)]))
    assert not run('debug',site,'--replay',proof/'report.json','--network',slow,input='eval 12345\n',code=2)
    assert 'sensitive-payload' not in json.dumps(report)
    assert json.loads(run('check',site,'--replay',proof/'report.json','--json',code=2))['error']
    rerun=json.loads(run('check',site,'--replay',proof/'report.json','--network',mock,'--json',code=1))
    assert any(i['selector']=='#ready' for i in rerun['issues'])
    mock.write_text('[{"url":"/data","offline":true,"delayMs":10}]')
    page.write_text("""<p>Working offline</p><script>fetch('/data').then(()=>{throw Error('online')},()=>{})</script>""")
    assert json.loads(run('check',site,'--network',mock,'--json'))['status']=='pass'
    mock.write_text('[{"url":"/data","delayMs":-1}]')
    assert json.loads(run('check',site,'--network',mock,'--json',code=2))['error']
    for url in ('https://','http://[bad]','//'):
        mock.write_text(json.dumps([dict(url=url)]))
        assert json.loads(run('check',site,'--network',mock,'--json',code=2))['code']=='invalid_arguments'
        run('debug',site,'--network',mock,input='exit\n',code=2)
    for opts in [{}, {'backend':'scene'}, {'backend':'auto','clock':'manual'}]:
        assert json.loads(run('preview_open',json.dumps(dict(url='about:blank',network=rules,**opts)),code=1))['error']
print('Fetch startup, clocks, trace, abort policy, workers and WebKit repeatability passed')
