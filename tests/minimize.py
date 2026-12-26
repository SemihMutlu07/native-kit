"""An action and a stylesheet are both redundant. Verify the emitted artifact independently."""
from pathlib import Path
import json
import os
import subprocess
import tempfile

cli = Path(os.environ.get('DORMER_CLI', 'build/dormer')).resolve()


def check(*args, code=1):
    out = subprocess.run([cli,'check',*args,'--json'], text=True, capture_output=True, timeout=60)
    assert out.returncode == code, (out.stdout[:800], out.stderr[:800])
    return json.loads(out.stdout)


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    page = root/'index.html'
    page.write_text("""<!doctype html><style>
        #unrelated {color:red} .unused {font-size:147px}
        #lost {position:absolute;left:2000px}
    </style><h2 id="unrelated">Not needed</h2>
    <button id="noop">Extra</button>
    <button id="show" onclick="document.querySelector('#lost').hidden=false">Show</button>
    <input type="password" aria-label="Password" value="never-export-this">
    <button id="lost" hidden>Lost</button>
    <script>window.sensitive='must-not-leak'</script>""")
    recorded = root/'recorded.json'
    trigger = dict(page='index.html', selector='#lost', check='offscreen', variant='original',
                   width=390, height=844, widths=[[390,390]],
                   steps=[dict(action='click',selector=s) for s in ['#noop','#show']])
    recorded.write_text(json.dumps(dict(version=1,issues=[trigger])))
    target = root/'proof'
    report = check(page,'--replay',recorded,'--minimize','--save',target)
    reduced = json.loads((target/'repro.json').read_text())
    assert report['minimized'] == reduced['issues']
    assert reduced['networkMocked'] is False
    copies = [p.read_bytes() for p in target.glob('repro-*.html')]
    assert len(copies) == len(set(copies))
    case, = [f for f in report['minimized'] if f['selector']=='#lost']
    assert case['steps']==[trigger['steps'][1]], case
    assert case['widths']==[[390,390]]
    artifact = target/case['html']
    source = artifact.read_text()
    for unwanted in ['must-not-leak','never-export-this','<script','onclick','unrelated','.unused','Not needed']:
        assert unwanted not in source, (unwanted,source)
    assert any(i['check']=='offscreen' and i['selector']=='#lost' for i in check(artifact)['issues'])
    assert any(i['selector']=='#lost' for i in check(page,'--replay',target/'repro.json')['issues'])
    page.write_text(page.read_text().replace('left:2000px','left:22px;top:155px'))
    assert check(page,'--replay',target/'repro.json',code=0)['status']=='pass'
    page.write_text("""<!doctype html><button id="bad" onclick="throw Error('private')">Try</button>""")
    failed = check(page, '--minimize', '--save', root/'scripts')
    failure, = failed['minimized']
    assert failure['check']=='script_error' and failure['selector']=='#bad'
    assert failure['steps']==[{'action':'click','selector':'#bad'}]
    assert not list((root/'scripts').glob('*.html')) and 'private' not in json.dumps(failed)
print('Minimized HTML, CSS, shortest path, redaction and replay passed')
