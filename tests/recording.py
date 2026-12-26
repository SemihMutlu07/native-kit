"""Portable exports must contain layout data only, with an offline viewer."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

cli = Path(os.environ.get("DORMER_CLI","build/dormer")).resolve()

def exercise(folder):
    site = folder/'private-project'
    site.mkdir()
    html=site/'private-address.html'
    html.write_text("""<!doctype html><style>body{margin:0;padding:24px}button{width:140px;height:36px}
    #private-id{width:220px;height:32px}</style><main><nav><h1>secret text</h1></nav>
    <input id="private-id" type="password" value="password-value">
    <button id="secret-button" onclick="document.querySelector('h1').style.marginLeft='80px'; this.style.position='absolute'; this.style.left='1000px'">Private</button>
    <i role="confidential">never exported</i></main>""")
    output = folder/'recording.html'
    commands = [
        ('preview_open',dict(url='kit://app/'+html.name,root=str(site),clock='manual',backend='scene',width=720,height=300)),
        ('preview_act',dict(action='type',locator='#private-id',text='typed-secret')),
        ('preview_evaluate',dict(expression="globalThis.privateValue='sensitive-script'")),
        ('preview_act',dict(action='click',locator='#secret-button')),
        ('clock_step',dict(mode='manual',deltaMs=125)),
        ('scene_query',{}),
        ('scene_export',dict(output=str(output))),
        ('scene_export',dict(output=str(output))),
        ('scene_query',{}),
        ('scene_seek',dict(step=1)),
        ('scene_export',dict(output=str(folder/'past.html'))),
        ('preview_close',{}),
    ]
    sent=''.join(json.dumps(dict(name=n,arguments=a))+'\n' for n,a in commands)
    replies=list(map(json.loads,subprocess.check_output([cli,'session'],input=sent,text=True,timeout=15).splitlines()))
    assert replies[6].get('steps')==5 and replies[7].get('error'), replies[6:8]
    assert replies[5]==replies[8] and replies[10]['steps']==2
    assert not output.stat().st_mode&0o077
    text=output.read_text()
    for secret in ['private-project','private-address','private-id','secret-button','secret text','password-value',
                   'typed-secret','sensitive-script','confidential','never exported','privateValue','kit://app']:
        assert secret not in text, secret
    data=json.loads(text.split('<script id="session" type="application/json">')[1].split('</script>')[0])
    assert [s['kind'] for s in data]==['load','type','evaluate','click','clock']
    assert data[-1]['time']==125 and data[3]['set'] and not data[4]['set']
    assert data[0]['offscreen']==0 and data[3]['offscreen']==1
    labels=[row[5] for row in data[0]['set']]
    assert 'heading' in labels and 'navigation' not in labels
    assert 'default-src' in text and '<input type="range"' in text
    print('Redaction, private permissions, step order, prefix export, collision and isolation passed')

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp).resolve())
