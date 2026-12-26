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
    for error in ['use missing', 'fork default', 'seek 999', 'back', 'step -2', 'frames 3.5', 'type #field']:
        failed = subprocess.run([CLI, 'debug'], input=error+'\neval 12345\n', text=True,
                                capture_output=True, timeout=5)
        assert failed.returncode == 1 and failed.stderr and '12345' not in failed.stdout, failed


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
    ], env)
    log=outputs[4]
    assert log['step']==log['lastStep']==3 and 'never-in-timeline' not in json.dumps(log)
    assert outputs[6]['nodes'][0]['name']=='Wait' and outputs[8]['value']==''
    assert outputs[10]['nodes'][0]['name']=='Ready'
    assert outputs[11]['code']==outputs[12]['code']=='invalid_arguments'
    assert outputs[13]['closed']=='default' and outputs[14]['closed']=='branch'


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dormer debug ') as folder:
        site=Path(folder).resolve()
        (site/'index.html').write_text(HTML)
        debug(site)
        time_travel(site, os.environ)
        for engine in ['quickjs','jsc']:
            time_travel(site, dict(os.environ,DORMER_SCENE_WORKER=str(CLI.with_name('dormer-worker')),
                                    DORMER_SCENE_ROOT=str(site),DORMER_SCENE_JS=engine))
    print('Command, timeline and isolated worker replay passed')
