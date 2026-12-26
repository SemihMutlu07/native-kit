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
    assert compare(inactive,new/'index.html',code=2)['error']
    inactive.write_text(source)
    (new/'index.html').write_text(source)
    assert compare(inactive,new/'index.html','--deep',code=0)['layouts']==8
    request = dict(jsonrpc='2.0',id='inspect',method='tools/call',
                   params=dict(name='preview_compare',arguments=dict(baseline=str(old),path=str(new))))
    reply = json.loads(subprocess.check_output([cli,'mcp'],input=json.dumps(request)+'\n',text=True,timeout=15))
    assert reply['result']['structuredContent']['comparison'] is True
print('Build comparison, responsive movement, styles, added and removed content passed')
