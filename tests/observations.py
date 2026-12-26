"""Agent observations should reconstruct the next compact frame, without sending unchanged rows."""
import json
import os
from pathlib import Path
import subprocess

CLI = Path(os.environ.get('DORMER_CLI', 'build/dormer')).resolve()


def check(backend):
    with subprocess.Popen([CLI, 'session'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
        def call(name, fail=False, **args):
            print(json.dumps(dict(name=name,arguments=args)), file=process.stdin, flush=True)
            data = json.loads(process.stdout.readline())
            assert ('error' in data)==fail, (name, str(data)[:500])
            return data

        opts = dict(backend=backend, url='about:blank',width=900,height=700)
        if backend=='scene': opts['clock']='manual'
        call('preview_open',**opts)
        html = ''.join(f'<button id="b{i}">Button {i:03}</button>' for i in range(60))
        html += '<input id="secret" type="password" value="do-not-expose">'
        call('preview_evaluate',expression='document.body.innerHTML='+json.dumps(html))
        baseline = call('scene_query',compact=True)
        assert not baseline['truncated'] and len(baseline['nodes'])>=60
        assert 'do-not-expose' not in json.dumps(baseline)
        old = baseline['sceneId']
        call('preview_evaluate',expression="document.getElementById('b30').textContent='Edited 030'")
        full=call('scene_query')
        fresh=call('scene_query',compact=True)
        patch=call('scene_query',sinceSceneId=old)
        assert patch['truncated'] is False and patch['fromSceneId']==old
        assert 'Button 003' not in json.dumps(patch), str(patch)[:680]
        assert any(n.get('name')=='Edited 030' for n in patch['changed']),patch
        def rows(frame):
            return {n['nodeKey']:n for n in frame['nodes']}
        def apply(before, delta):
            result=rows(before)
            for k in delta['removed']: del result[k]
            for node in delta['added']: result[node['nodeKey']]=node
            for changed in delta['changed']: result[changed['nodeKey']].update(changed)
            return result
        assert apply(baseline,patch)==rows(fresh)
        size=lambda x:len(json.dumps(x,separators=(',',':')).encode())
        print(backend,'full / compact / delta bytes:',size(full),size(fresh),size(patch),flush=True)
        assert size(patch)<size(full)/4
        same=call('scene_query',sinceSceneId=patch['sceneId'])
        assert same['changed']==same['added']==same['removed']==[]
        call('preview_evaluate',expression="""document.body.innerHTML='<button id="new">New</button>'""")
        delta=call('scene_query',sinceSceneId=fresh['sceneId'])
        assert len(delta['removed'])>=59 and delta['added']
        assert apply(fresh,delta)==rows(call('scene_query',compact=True))
        capped=call('scene_query',sinceSceneId=fresh['sceneId'],maxNodes=1)
        assert capped['truncated'] is True
        assert sum(map(len,[capped['added'],capped['removed'],capped['changed']]))<=1
        call('scene_query',sinceSceneId=old,role='button',fail=True)
        call('preview_open',tabId='second',**opts)
        call('scene_query',tabId='second',sinceSceneId=old,fail=True)
        call('preview_close',tabId='second')
        call('preview_close')
        call('preview_open',**opts)
        call('scene_query',sinceSceneId=old,fail=True)
        call('preview_close')
        process.stdin.close()
        assert process.wait(timeout=8)==0


if __name__=='__main__':
    for engine in ['scene','wk']:
        check(engine)
