"""One defect from discovery to a verified fix, through the shipped commands alone.

A check saves a report. Each finding keeps its id through the reduced cases, opens on a Scene timeline
by that id, and gets its own verdict when the report is replayed against a later build. A fix that only
removes the element never passes, and a new defect does not hide that the recorded ones are gone.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

CLI = Path(os.getenv('DORMER_CLI', 'build/dormer')).resolve()

PAGE = """<!doctype html><style>body{{margin:0}}</style>
<div style="overflow:hidden;width:{box}px;height:40px">{pay}</div>
<button id="more">More</button><button id="late" style="position:absolute;top:100px;left:10px">Late</button>{extra}
<script>document.getElementById('more').onclick=()=>{{document.getElementById('late').style.left='{left}px'}}</script>"""
PAY = '<button id="pay" style="width:200px;height:30px">Pay</button>'


def build(folder, box=100, left=-1800, pay=PAY, extra=''):
    folder.mkdir()
    (folder/'index.html').write_text(PAGE.format(box=box,left=left,pay=pay,extra=extra))
    return folder


def check(*args, code):
    done = subprocess.run([CLI,'check',*args,'--json'],text=True,capture_output=True,timeout=120)
    assert done.returncode==code, (args,done.returncode,done.stdout[:1500],done.stderr[:600])
    report = json.loads(done.stdout)
    assert report['status']==('pass','fail','incomplete')[code], report
    return report


def verdicts(report): return {row['selector']:row['verdict'] for row in report['replayed']}


def main():
    with tempfile.TemporaryDirectory(prefix='dormer repair ') as directory:
        root = Path(directory)
        old = build(root/'old')
        # Discovery: one finding at load and one behind a click.
        found = check(old,'--save',root/'found',code=1)
        seen = {(issue['check'],issue['selector']):issue for issue in found['issues']}
        assert set(seen)=={('clipped','#pay'),('offscreen','#late')}, found
        assert seen['offscreen','#late']['steps']==[dict(action='click',selector='#more')] and seen['clipped','#pay']['steps']==[], found
        ids = {key:issue['id'] for key, issue in seen.items()}
        assert all(re.fullmatch('[0-9a-f]{12}',text) for text in ids.values()) and len(set(ids.values()))==2, ids
        saved = root/'found/report.json'
        assert [issue['id'] for issue in json.loads(saved.read_text())['issues']]==[issue['id'] for issue in found['issues']]
        again = check(old,code=1)
        assert {(issue['check'],issue['selector']):issue['id'] for issue in again['issues']}==ids, 'an id changed between two runs'

        # Minimisation keeps each id, and the reduced file replays as the report does.
        reduced = check(old,'--replay',saved,'--minimize','--save',root/'reduced',code=1)
        assert set(verdicts(reduced).values())=={'reproduced'}, reduced
        cases = json.loads((root/'reduced/repro.json').read_text())['issues']
        assert {(case['check'],case['selector']):case['id'] for case in cases}==ids, cases
        assert set(verdicts(check(old,'--replay',root/'reduced/repro.json',code=1)).values())=={'reproduced'}

        # Investigation: either file opens the same finding by its id. Scene describes it and judges nothing.
        for source in (saved,root/'reduced/repro.json'):
            for (kind, selector), ident in ids.items():
                done = subprocess.run([CLI,'debug',old,'--replay',source,'--issue',ident,'--json'],input='',text=True,capture_output=True,timeout=30)
                assert done.returncode==0, (source.name,kind,done.stdout[:600],done.stderr[:600])
                view = json.loads(done.stdout.splitlines()[0])
                assert (view['source'],view['id'],view['check'],view['selector'],view['match'])==('scene',ident,kind,selector,'one'), view
                assert view['audit']['result']==('reported' if kind=='clipped' else 'not_comparable'), view
                assert not any(word in done.stdout for word in ('reproduced','fixed')), done.stdout

        # A fix that only takes the element away is not a pass, with or without the other finding.
        removed = check(build(root/'removed',pay=''),'--replay',saved,code=1)
        assert verdicts(removed)=={'#pay':'target_missing','#late':'reproduced'}, removed
        half = check(build(root/'half',pay='',left=10),'--replay',saved,code=2)
        assert verdicts(half)=={'#pay':'target_missing','#late':'not_reproduced'} and half['issues']==[], half
        # Hiding the control leaves it untested, which is not a pass either.
        hidden = check(build(root/'hidden',pay=PAY.replace('style="','style="display:none;'),left=10),'--replay',saved,code=2)
        assert verdicts(hidden)=={'#pay':'not_tested','#late':'not_reproduced'}, hidden
        # The fix: both recorded findings are tested and gone, and a full check agrees.
        fixed = build(root/'fixed',box=220,left=10)
        passed = check(fixed,'--replay',saved,code=0)
        assert verdicts(passed)=={'#pay':'not_reproduced','#late':'not_reproduced'} and passed['issues']==[], passed
        assert [row['id'] for row in passed['replayed']]==[issue['id'] for issue in found['issues']], passed
        assert check(fixed,code=0)['issues']==[]
        # A fix that breaks something else fails, and still says that the recorded findings are gone.
        worse = build(root/'worse',box=220,left=10,extra='<button id="far" style="position:absolute;top:140px;left:-1900px">Far</button>')
        broke = check(worse,'--replay',saved,code=1)
        assert set(verdicts(broke).values())=={'not_reproduced'}, broke
        assert [(issue['selector'],issue.get('new')) for issue in broke['issues']]==[('#far',True)], broke

        # A file name from the build cannot steer the terminal that prints the summary.
        odd = build(root/'odd')
        (odd/'index.html').rename(odd/'a\x1b[31m\x07.html')
        plain = subprocess.run([CLI,'check',odd],text=True,capture_output=True,timeout=120)
        assert plain.returncode==1 and '#pay' in plain.stdout and not re.search(r'[\x00-\x08\x0b-\x1f\x7f]',plain.stdout), repr(plain.stdout[:400])

        # The controlled experiment: the two builds differ, and the old one loaded cleanly.
        done = subprocess.run([CLI,'compare',old,fixed,'--json'],text=True,capture_output=True,timeout=60)
        compared = json.loads(done.stdout)
        assert done.returncode==1 and compared['comparison'] is True and compared['baselineIssues']==[] and compared['issues'], compared

        # What an agent is told names the verdicts a replay gives and only tools that exist.
        requests = [dict(jsonrpc='2.0',id=1,method='initialize',params={}),dict(jsonrpc='2.0',id=2,method='tools/list')]
        lines = subprocess.check_output([CLI,'mcp'],input=''.join(json.dumps(r)+'\n' for r in requests),text=True,timeout=15).splitlines()
        replies = {reply['id']:reply['result'] for reply in map(json.loads,lines)}
        guide, tools = replies[1]['instructions'], {tool['name'] for tool in replies[2]['tools']}
        told = set(re.findall(r'not_reproduced|reproduced|target_missing|not_tested|unreached',guide))
        assert told=={'reproduced','not_reproduced','target_missing','not_tested','unreached'}, guide
        assert told>={row['verdict'] for report in (reduced,removed,half,hidden,passed,broke) for row in report['replayed']}
        assert set(re.findall(r'\b(?:preview|scene)_\w+',guide))<=tools and 'dormer debug' in guide, guide
    print('Repair loop: ids, reduced cases, timeline, verdicts, a false fix, a new defect and comparison passed')


if __name__=='__main__':
    main()
