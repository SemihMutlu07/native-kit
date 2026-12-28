"""Compare two built trees at real browser breakpoints without launching a server."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

cli = Path(os.environ.get("DORMER_CLI", "build/dormer")).resolve()

def compare(a, b, *args, code=1):
    run = subprocess.run([cli, 'compare', a, b, *args, '--json'], text=True, capture_output=True, timeout=60)
    assert run.returncode==code, (run.returncode, run.stdout[:800],run.stderr)
    return json.loads(run.stdout)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    old,new=(root/'before',root/'after')
    old.mkdir()
    new.mkdir()
    source = """<!doctype html><style>body{margin:0}button{width:140px;height:36px;color:#123456}
    @media (max-width:500px) {#pay{margin-left:12px}}</style>
    <button id="pay">Pay</button><input id="pin" aria-label="PIN" type="password" value="private-code">"""
    (old/'index.html').write_text(source)
    (new/'index.html').write_text(source)
    assert compare(old,new,code=0)['issues']==[]
    assert compare(old,new,code=0)['baselineIssues']==[]
    assert compare(old,old,code=0)['status']=='pass'
    (root/'link').symlink_to(old)
    assert compare(root/'link',new,code=2)['error']
    (new/'index.html').write_text(source.replace('12px','34px').replace('#123456','#993311'))
    output = root/'proof'
    report = compare(old,new,'--save',output)
    assert 'private-code' not in json.dumps(report)
    paint, = [i for i in report['issues'] if i['selector']=='#pay' and i['check']=='style']
    assert 'color' in paint['properties'] and (output/paint['screenshot']).is_file(),paint
    moved, = [i for i in report['issues'] if i['selector']=='#pay' and i['check']=='geometry']
    assert moved['widths']==[[390,390]] and moved['before'][0]==12 and moved['after'][0]==34, moved
    (new/'index.html').write_text(source.replace('id="pay"','id="other"'))
    (old/'gone.html').write_text('<p>Gone</p>')
    (new/'added.html').write_text('<p>New</p>')
    changes=compare(old,new)['issues']
    assert {'element_added','element_removed','page_added','page_removed'} <= {i['check'] for i in changes},changes
    assert compare(old,root/'missing',code=2)['error']
    inactive = root/'before.html'
    inactive.write_text('<p>OK</p><script>throw Error("baseline failure")</script>')
    # A baseline that broke still has a layout to compare. Its own problems stay apart from the differences.
    (new/'index.html').write_text('<p>OK</p>')
    report = compare(inactive,new/'index.html')
    assert report['status']=='fail' and report['issues']==[], report
    broke, = report['baselineIssues']
    assert (broke['page'],broke['check'],broke['selector'],broke['widths'])==('before.html','script_error','window',[[390,390],[768,768],[1280,1280]]), broke
    odd = root/'before\x1b[31m.html'
    odd.write_text(inactive.read_text())
    assert '\x1b' not in compare(odd,new/'index.html')['warnings'][0]
    plain = subprocess.run([cli,'compare',inactive,new/'index.html'],text=True,capture_output=True,timeout=60)
    assert plain.returncode==1 and 'baseline' in plain.stdout.lower() and 'exception' in plain.stdout, plain
    (new/'index.html').write_text('<p>OK</p><p>Loaded</p><script>Promise.reject(1)</script>')
    inactive.write_text('<p>OK</p><img src="gone.png"><script>throw Error("baseline failure")</script>')
    report = compare(inactive,new/'index.html')
    assert {i['check'] for i in report['baselineIssues']}=={'script_error','resource'}, report
    assert {'rejection','element_added'} <= {i['check'] for i in report['issues']} and 'script_error' not in {i['check'] for i in report['issues']}, report
    # What was not measured cannot be compared.
    for partial in ['', '<p aria-busy=true>Loading</p>', '<p>OK</p><img src="https://example.com/a.png">']:
        inactive.write_text(partial)
        assert 'incomplete' in compare(inactive,new/'index.html',code=2)['error'], partial
    inactive.write_text(source)
    (new/'index.html').write_text(source)
    assert compare(inactive,new/'index.html','--deep',code=0)['layouts']==8
    request = dict(jsonrpc='2.0',id='inspect',method='tools/call',
                   params=dict(name='preview_compare',arguments=dict(baseline=str(old),path=str(new))))
    reply = json.loads(subprocess.check_output([cli,'mcp'],input=json.dumps(request)+'\n',text=True,timeout=15))
    assert reply['result']['structuredContent']['comparison'] is True
print('Build comparison, responsive movement, styles, added and removed content passed')
