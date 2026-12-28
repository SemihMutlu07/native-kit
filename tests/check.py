"""Offline, black-box checks for the shipped command. No server or browser driver."""
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import tempfile
import time

CLI = Path(os.getenv('DORMER_CLI', 'build/dormer')).resolve()


def run(*args, code=0, **kwargs):
    result = subprocess.run([CLI, 'check', *args], text=True, capture_output=True,
                            timeout=90, **kwargs)
    assert result.returncode == code, (args, result.returncode, result.stdout[:1500], result.stderr)
    return result.stdout

def scan(page, *flags, code=1):
    report = json.loads(run(page, *flags, '--json', code=code))
    assert report['status'] == ('pass', 'fail', 'incomplete')[code], report
    return report


def command(page):
    site = page.parent
    page.write_text('''<!doctype html><style>
        body{margin:0}
        @media (max-width: 420px) { #save {position:absolute;left:430px} }
        </style><button id="save">Save</button>''')
    report = json.loads(run(site, '--json', code=1))
    assert report['status'] == 'fail' and report['pages'] == 1, report
    issue, = [x for x in report['issues'] if x['check'] == 'offscreen']
    assert issue['page'] == 'index.html' and issue['selector'] == '#save', issue
    assert issue['width'] <= 420 and issue['steps'] == [], issue
    # Every sweep starts at 320 px. The text report names a start only where a path depends on it.
    output = run(page, code=1)
    assert '#save' in output and 'start at' not in output and 'resize to' not in output, output
    page.write_text('<button id="save">Save</button>')
    assert json.loads(run(site, '--json'))['status'] == 'pass'

    # The folder command checks nested routes, handles URL punctuation as
    # filename data, and never follows a symlink out of the selected build.
    page.write_text('<!doctype html><p>OK</p>')
    folder = site / 'nested with spaces'
    folder.mkdir()
    bad = folder / '100% #1.html'
    bad.write_text('<button id="bad" style="position:absolute;left:1800px">Save</button>')
    (site / 'alias.html').symlink_to(bad)
    (site / 'cycle').symlink_to(site)
    report = json.loads(run(site, '--json', code=1))
    assert report['pages'] == 2 and {x['page'] for x in report['issues']} == {'nested with spaces/100% #1.html'}, report
    assert 'error' in json.loads(run(site / 'alias.html', '--json', code=2))
    assert 'error' in json.loads(run(site / 'cycle', '--json', code=2))
    assert 'error' in json.loads(run(site / 'missing', '--json', code=2))
    assert 'error' in json.loads(run('https://example.com', '--json', code=2))
    assert 'error' in json.loads(run('--bad', '--json', code=2))
    assert 'error' in json.loads(run('--json', site, page, code=2))
    assert 'Usage' in run('--help')
    assert json.loads(run('--json', cwd=site))['status'] == 'pass'
    dist = site/'dist'
    dist.mkdir()
    (dist/'index.html').write_text('<button style="margin-left:2000px" id="save">Save</button>')
    assert '#save' in run(cwd=site, code=1)

    # Static routers expect directory URLs, including for nested exports.
    (dist/'index.html').write_text('<p>Home</p><script>if(location.pathname!=="/")throw Error()</script>')
    nested = dist/'blog'
    nested.mkdir()
    (nested/'article.js').write_text('if(location.pathname!=="/blog/")throw Error()')
    (nested/'index.html').write_text('<p>Blog</p><script type="module" src="./article.js"></script>')
    assert scan(dist, code=0)['pages'] == 2


def responsive(page):
    # A five-pixel regression between the usual phone and desktop sizes.
    page.write_text('''<!doctype html><style>
        body {margin:0}
        @media (min-width:523px) and (max-width:527px) {
            #go {position:absolute;left:700px}
        }
        </style><button id="go">Pay</button>''')
    report = scan(page)
    issue, = [x for x in report['issues'] if x['selector'] == '#go']
    assert issue['widths'] == [[523, 527]], issue
    assert '523-527px' in run(page, code=1)

    page.write_text('''<!doctype html><style>
        #mask {position:absolute;inset:0;width:160px;height:50px;z-index:1}
        #clamp {margin-top:70px;overflow:hidden;width:55px}
        </style><button id="blocked">Go</button><div id="mask"></div>
        <div id="clamp"><button id="inside" style="width:130px">Next</button></div>
        <button hidden>Hidden</button><button disabled>Disabled</button>
        <main style="overflow-x:auto;max-width:200px"><button style="margin-left:420px">Scroll</button></main>
        <button><span>Nested label</span></button><div style="margin-top:1700px"><button>OK</button></div>''')
    report = scan(page)
    assert {(x['check'], x['selector']) for x in report['issues']} == {
        ('occluded', '#blocked'), ('clipped', '#inside')}, report
    assert any('#mask' in x['detail'] for x in report['issues'])

    page.write_text('''<!doctype html><style>button{overflow:hidden;white-space:nowrap;width:70px}</style>
    <button id="clip">Continue to payment</button>
    <button id="intent" style="text-overflow:ellipsis">Truncated by design</button>''')
    report = scan(page)
    assert [(x['check'], x['selector']) for x in report['issues']] == [('text_clipped', '#clip')], report

    # Property: arbitrary CSS bands round-trip without inferring a single
    # intervening or adjacent pixel, even when several controls share a label.
    randoms = random.Random(73)
    styles, links, expected = [], [], {}
    for n in range(12):
        key = f'band{n}'
        links.append(f'<a id="{key}" href="#{key}">Link</a>')
        covered = expected['#'+key] = set()
        for _ in range(4):
            start = randoms.randint(320,1440)
            end = min(1440, start + randoms.randint(0,90))
            styles.append(f'@media (min-width:{start}px) and (max-width:{end}px) {{#{key}{{position:absolute;left:2000px}}}}')
            covered.update(range(start, end+1))
    page.write_text('<!doctype html><style>a{display:block}' + ''.join(styles) + '</style>' + ''.join(links))
    report = scan(page)
    actual = {}
    for issue in report['issues']:
        if issue['check'] != 'offscreen':
            continue
        spans = issue['widths']
        assert all(a[1]+1 < b[0] for a,b in zip(spans,spans[1:])), spans
        actual[issue['selector']] = {w for a,b in spans for w in range(a,b+1)}
    assert actual == expected, report


def load_replay(page):
    proof = page.parent/'proof'
    def startup(widths):
        page.write_text(f'''<!doctype html><button id="go">Go</button>
            <script>if ({widths}.includes(innerWidth))
                document.getElementById('go').style.cssText='position:absolute;left:1800px'</script>''')

    def failed(report):
        return {w for issue in report['issues'] if issue['selector']=='#go'
                for a,b in issue['widths'] for w in range(a,b+1)}

    startup([390,1280])
    original = scan(page,'--save',proof)
    assert failed(original)=={390,1280}
    for widths in ([1280],[390],[]):
        startup(widths)
        code = 1 if widths else 0
        replayed = scan(page,'--replay',proof/'report.json',code=code)
        assert failed(replayed)==failed(scan(page,code=code))==set(widths)
        assert replayed['states']==2

    # Older reports did not say whether an empty path was loaded or resized.
    legacy = page.parent/'old.json'
    issue = dict(page='index.html',height=844,width=390,steps=[],variant='original',
                 widths=[[390,390],[1280,1280]])
    legacy.write_text(json.dumps(dict(version=1,issues=[issue])))
    startup([1280])
    assert failed(scan(page,'--replay',legacy))=={1280}
    startup([])
    legacy.write_text(json.dumps(dict(version=1,issues=[dict(issue,widths=[[320,1440]])])))
    wide = scan(page,'--replay',legacy,code=2)
    assert wide['incomplete'] and wide['states']<=2
    legacy.write_text(json.dumps(dict(version=1,issues=[dict(issue,page='removed.html')])))
    assert scan(page,'--replay',legacy,code=2)['incomplete']
    for fresh in ([319],[1441],[390],[390,390],['390'],[],None):
        legacy.write_text(json.dumps(dict(version=1,issues=[dict(issue,freshWidths=fresh)])))
        assert 'error' in json.loads(run(page,'--replay',legacy,'--json',code=2))

    # The same selector can fail in the sweep and on an independent page load.
    # Removing the CSS defect must not conceal the remaining startup failure.
    startup([1280])
    css = '<style>@media (min-width:501px) {body.sweep #go {position:absolute;left:1800px}}</style>'
    page.write_text(page.read_text()+css+'<script>if(innerWidth===320)document.body.className="sweep"</script>')
    mixed = page.parent/'mixed'
    assert 501 in failed(scan(page,'--save',mixed))
    sized = scan(page,'--replay',mixed/'report.json')
    assert 501 in failed(sized) and sized['states']<=4
    startup([1280])
    assert failed(scan(page,'--replay',mixed/'report.json'))=={1280}
    startup([])
    scan(page,'--replay',mixed/'report.json',code=0)
    # A different initial height must not be lost to a group at the same width.
    page.write_text('''<button id="go">Go</button>
        <script>if(innerWidth===320)document.getElementById('go').style.cssText='position:fixed;top:1100px'</script>''')
    heights = page.parent/'heights'
    deep = scan(page,'--deep','--save',heights)
    assert {i['height'] for i in deep['issues'] if i['selector']=='#go'}=={568,844}
    page.write_text(page.read_text().replace('innerWidth===320','innerHeight===568'))
    assert failed(scan(page,'--replay',heights/'report.json'))=={320}

    # A startup finding and a later click can affect the same control.
    def combined(widths):
        startup(widths)
        page.write_text(page.read_text()+'''<button id="move" onclick="if(innerWidth===1280)
            document.getElementById('go').style.cssText='position:absolute;left:1800px'">Move</button>''')
    combined([390])
    actions = page.parent/'actions'
    assert failed(scan(page,'--save',actions))=={390,1280}
    combined([])
    assert failed(scan(page,'--replay',actions/'report.json'))=={1280}


def replay(page):
    site = page.parent
    # Only reachable via a menu and a delayed second action. Sibling branches
    # must start from a clean page, and a submit button must never be pressed.
    page.write_text('''<!doctype html>
        <button id="menu" onclick="document.querySelector('#more').hidden=false">Menu</button>
        <button hidden id="more" onclick="setTimeout(()=>document.querySelector('#next').hidden=false,15)">More</button>
        <button hidden id="next" style="position:absolute;left:1500px">Next</button>
        <form><button onclick="document.querySelector('#oops').hidden=false">Buy</button></form>
        <button disabled onclick="document.querySelector('#oops').hidden=false">Disabled</button>
        <button id="sibling" onclick="if(!document.querySelector('#next').hidden)document.querySelector('#oops').hidden=false">Sibling</button>
        <button hidden id="oops" style="position:absolute;left:1600px">Oops</button>''')
    report = scan(page)
    issue, = [x for x in report['issues'] if x['check'] == 'offscreen']
    assert issue['selector'] == '#next' and issue['steps'] == [
        {'action': 'click', 'selector': '#menu'}, {'action': 'click', 'selector': '#more'}], report
    assert report['actions'] >= 2 and report['states'] >= 3, report
    output = run(page, code=1)
    assert 'click #menu' in output and 'click #more' in output, output

    # A report is a replayable regression without extra scaffolding. After a
    # fix, a lost or disabled trigger is inconclusive, never a passing replay.
    saved = site / 'regression.json'
    saved.write_text(json.dumps(report, sort_keys=True))
    repeated = scan(page, '--replay', saved)
    assert {i['selector'] for i in repeated['issues']} == {'html', '#next'}, repeated
    page.write_text(page.read_text().replace('left:1500px', 'left:20px;top:80px'))
    assert json.loads(run(page, '--replay', saved, '--json'))['status'] == 'pass'
    page.write_text('<!doctype html><p>No menu</p>')
    stale = json.loads(run(page, '--replay', saved, '--json', code=2))
    assert stale['status'] == 'incomplete' and stale['incomplete'], stale
    for invalid in ['{}', '[', '{"version":1,"issues":[]}', json.dumps(dict(report, issues=[dict(issue, page='../outside.html')]))]:
        saved.write_text(invalid)
        assert 'error' in json.loads(run(page, '--replay', saved, '--json', code=2))
    assert 'error' in json.loads(run(page, '--json', '--replay', code=2))

    # A control covered once it scrolls into view is a finding in its own right.
    # Replaying it reproduces a failure. It is inconclusive only when the cover
    # hides the trigger of some other recorded finding.
    page.write_text('''<!doctype html><div style="height:1500px"></div>
        <button id="go" onclick="document.querySelector('#lost').hidden=false">Go</button>
        <button id="lost" hidden style="position:absolute;left:1700px">Lost</button>
        <div style="position:fixed;left:0;right:0;bottom:0;height:300px;background:#ccc"></div>''')
    report = scan(page)
    covered, = [x for x in report['issues'] if x['check'] == 'occluded']
    assert covered['selector'] == '#go' and covered['steps'] == [{'action':'click','selector':'#go'}], report
    saved.write_text(json.dumps(report))
    again = scan(page, '--replay', saved)
    assert again['status'] == 'fail' and [(x['check'],x['selector'],x['widths']) for x in again['issues']] == \
        [('occluded','#go',covered['widths'])], again
    page.write_text(page.read_text().replace('height:300px','height:0'))
    report = scan(page)
    assert any(x['selector'] == '#lost' and x['steps'] == covered['steps'] for x in report['issues']), report
    saved.write_text(json.dumps(report))
    page.write_text(page.read_text().replace('height:0','height:300px'))
    stale = scan(page, '--replay', saved)
    assert {r['verdict'] for r in stale['replayed']} == {'unreached'}, stale
    assert stale['incomplete'] and any(x['check'] == 'occluded' and x['new'] for x in stale['issues']), stale

    # These actions cannot be covered by clicking at two fixed viewport sizes.
    page.write_text('''<!doctype html><style>
      #filters {display:none}
      @media (min-width:523px) and (max-width:527px) { #filters {display:block} }
      #apply {position:absolute;left:860px}
    </style><p>Results</p>
    <button id="filters" onclick="document.querySelector('#apply').hidden=false">Filters</button>
    <button id="apply" hidden>Apply</button>''')
    report = scan(page)
    issue, = [x for x in report['issues'] if x['selector'] == '#apply']
    assert 523 <= issue['width'] <= 527 and issue['steps'][0]['selector'] == '#filters'

    page.write_text('''<!doctype html><style>
      @media (min-width:864px) and (max-width:869px) { #copy {position:absolute;left:910px} }
    </style><button id="share" onclick="document.querySelector('#copy').hidden=false">Share</button>
    <button id="copy" hidden>Copy link</button>''')
    report = scan(page)
    issue, = [x for x in report['issues'] if x['selector'] == '#copy']
    assert issue['widths'] == [[864,869]] and issue['startWidth'] == 390, report
    output = run(page, code=1)
    assert 'start at 390px' in output and 'resize to 864-869px' in output, output
    saved.write_text(json.dumps(report))
    replay = scan(page, '--replay', saved)
    assert any(x['selector'] == '#copy' and x['widths'] == issue['widths'] for x in replay['issues'])

    page.write_text('''<!doctype html><style>#extra {display:none}
        @media (width:523px) { #extra {display:inline-block} }
        </style><button id="filter" onclick="document.querySelector('#lost').hidden=false">Filter</button>
        <button id="extra">Options</button><button hidden id="lost" style="position:absolute;left:1600px">Lost</button>''')
    report = scan(page)
    issue, = [x for x in report['issues'] if x['selector'] == '#lost']
    assert issue['widths'] == [[390,390],[523,523],[1280,1280]], report
    saved.write_text(json.dumps(report))
    assert json.loads(run(page, '--json', '--replay', saved, code=1))['status'] == 'fail'


def form_names(page):
    # A form exposes its controls by name, which shadows the form's own DOM
    # properties. Ancestor walks and selectors must not follow a control instead.
    path = 'html > body:nth-of-type(1) > form:nth-of-type(1) > button:nth-of-type(1)'
    for name in ['parentElement','previousElementSibling','localName','id']:
        page.write_text(f'''<!doctype html><form><input name="{name}" aria-label="Field">
            <button type="button" style="position:absolute;left:1800px">Lost</button></form>''')
        report = scan(page,'--save',page.parent/f'form {name}')
        assert [x['selector'] for x in report['issues'] if x['check']=='offscreen']==[path], (name,report)
        again = scan(page,'--replay',page.parent/f'form {name}'/'report.json')
        assert any(x['selector']==path for x in again['issues']), (name,again)


def identity(page):
    broken = """<!doctype html><p>Shop</p><button id="go" style="position:absolute;left:1700px">Go</button>
        <button id="menu" onclick="document.querySelector('#late').hidden=false">Menu</button>
        <button id="late" hidden style="position:absolute;left:1700px;top:90px">Late</button>"""
    page.write_text(broken)
    first = scan(page,'--save',page.parent/'named')
    ids = {(i['check'],i['selector'],len(i['steps'])):i['id'] for i in first['issues']}
    assert len(set(ids.values())) == len(first['issues']) == 3, first
    assert all(len(i) == 12 and set(i) <= set('0123456789abcdef') for i in ids.values()), ids
    assert json.loads((page.parent/'named/report.json').read_text()) == first
    # The rest of the page, the text and the amount of the overflow do not name a finding.
    page.write_text(broken.replace('1700px','1900px').replace('>Go<','>Send<')+'<button id="new"><svg width="9" height="9"></svg></button>')
    again = {(i['check'],i['selector'],len(i['steps'])):i['id'] for i in scan(page)['issues']}
    assert ids.items() < again.items() and len(set(again.values())) == 4, (ids,again)
    call = subprocess.check_output([CLI,'preview_check',json.dumps(dict(path=str(page)))],text=True,timeout=60)
    assert {i['id'] for i in json.loads(call)['issues']} == set(again.values()), call

    # A page can search for two names whose ids agree, as these two do. It gets no quiet report for it.
    page.write_text("""<!doctype html><style>button {position:absolute;left:1700px}</style><p>Shop</p>
        <button id="a21531566">One</button><button id="a39691757">Two</button>""")
    report = scan(page,code=2)
    pair = [i['id'] for i in report['issues'] if i['check'] == 'offscreen']
    assert pair == ['53f644a612b1']*2 and 'Two findings share an id' in report['incomplete'], report

    # A selector holds whatever the page puts in an id. It stays one field of the finding.
    for name in ["'a\\u0001\\n\\u0085b'", """'"\\\\/../\\','""", "'x'.repeat(100000)", "'\\u2028\\u202e'"]:
        page.write_text(f"""<!doctype html><p>Shop</p><button style="position:absolute;left:1700px">Go</button>
            <script>document.querySelector('button').id={name}</script>""")
        report = scan(page)
        saved = page.parent/'hostile.json'
        saved.write_text(json.dumps(report))
        assert [i['id'] for i in scan(page,'--replay',saved)['issues']] == [i['id'] for i in report['issues']], name
    # Half a surrogate pair is not text, and a report cannot hold it.
    page.write_text("""<!doctype html><p>Shop</p><button style="position:absolute;left:1700px">Go</button>
        <script>document.querySelector('button').id='\\ud800'</script>""")
    result = subprocess.run([CLI,'check',page,'--json'],text=True,capture_output=True,timeout=60)
    assert result.returncode in (1,2) and json.loads(result.stdout), result
    # Thousands of findings stop at the limit, each with an id of its own.
    page.write_text('<!doctype html><p>Shop</p>'+'<button><svg width="9" height="9"></svg></button>'*3000)
    report = scan(page,code=2)
    assert len({i['id'] for i in report['issues']}) == len(report['issues']) == 64, report['incomplete']


def verdicts(page):
    # An app can lose a defect by losing the control it was on. That is not a fix.
    saved = page.parent/'saved.json'
    def recording(html, **kwargs):
        page.write_text(html)
        report = scan(page,**kwargs)
        saved.write_text(json.dumps(report))
        return report
    def judge(html, code):
        page.write_text(html)
        report = scan(page,'--replay',saved,code=code)
        assert len(report['replayed']) == len(json.loads(saved.read_text())['issues']), report
        return {r['check']:r['verdict'] for r in report['replayed']}, report

    broken = """<!doctype html><p>Shop</p>
        <button id="menu" onclick="document.querySelector('#lost')?.removeAttribute('hidden')">Menu</button>
        <button id="lost" hidden style="position:absolute;left:1700px">Lost</button>"""
    original = recording(broken)
    assert {(i['check'],i['selector']) for i in original['issues']} == {('overflow','html'),('offscreen','#lost')}, original
    found, report = judge(broken,1)
    assert found == {'overflow':'reproduced','offscreen':'reproduced'}, report
    assert not any('new' in i for i in report['issues']), report
    assert [[r[k] for k in ('id','check','selector','page')] for r in report['replayed']] == \
        [[i[k] for k in ('id','check','selector','page')] for i in original['issues']], report
    fixed = broken.replace('left:1700px','left:20px;top:80px')
    found, report = judge(fixed,0)
    assert found == {'overflow':'not_reproduced','offscreen':'not_reproduced'}, report
    lost = broken[broken.index('<button id="lost"'):]
    for name, html in dict(
            deleted=broken.replace(lost,''),
            renamed=fixed.replace('id="lost"','id="found"'),
            twice=fixed+'<button id="lost" style="position:absolute;top:120px">Lost</button>',
            undisplayed=fixed.replace('left:20px','display:none'),
            invisible=fixed.replace('left:20px','visibility:hidden'),
            inert=fixed.replace(' hidden style',' hidden inert style'),
            disabled=fixed.replace(' hidden style',' hidden disabled style'),
            replaced=broken.replace(lost,'<p id="lost">Lost</p>')).items():
        found, report = judge(html,2)
        # Gone, or there and not tested. Neither says anything about the defect.
        verdict = 'target_missing' if name in ('deleted','renamed','twice') else 'not_tested'
        assert found == {'overflow':'not_reproduced','offscreen':verdict}, (name,report)
        assert report['status'] == 'incomplete' and report['incomplete'], (name,report)
    # Shown at some of the recorded widths only. The others say nothing.
    found, report = judge(fixed+'<style>@media (width:390px) {#lost {display:none}}</style>',2)
    assert found['offscreen'] == 'not_tested', report
    found, report = judge('<!doctype html><p>Shop</p>',2)
    assert set(found.values()) == {'unreached'}, report
    # A step that leaves the page busy did not reach the recorded state.
    found, report = judge(fixed.replace("removeAttribute('hidden')","removeAttribute('hidden');document.body.setAttribute('aria-busy','true')"),2)
    assert set(found.values()) == {'unreached'}, report

    # Something else broke in the same state. The recorded finding is still answered for itself.
    found, report = judge(fixed+'<button id="other"><svg width="18" height="18"></svg></button>',1)
    assert set(found.values()) == {'not_reproduced'}, report
    assert [(i['check'],i['selector'],i['new']) for i in report['issues']] == [('unnamed','#other',True)], report
    page.write_text(broken.replace(lost,''))
    output = run(page,'--replay',saved,code=2)
    row, = [i['id'] for i in original['issues'] if i['check']=='offscreen']
    assert f'target_missing  {row}  index.html  offscreen  #lost\n' in output, output

    # Without an id a control is found by its place. Deleting it hands that place to its neighbour.
    row = """<!doctype html><p>Cart</p><div><button>One</button>
        <button style="position:absolute;left:1800px">Two</button><button>Three</button></div>"""
    recording(row)
    found, report = judge(row.replace('left:1800px','top:90px'),0)
    found, report = judge(row.replace('<button style="position:absolute;left:1800px">Two</button>',''),2)
    assert found == {'overflow':'not_reproduced','offscreen':'target_missing'}, report
    # The same control under a better name is still the same control.
    found, report = judge(row.replace('<button style','<button id="two" style'),1)
    assert found['offscreen'] == 'reproduced' and not any('new' in i for i in report['issues']), report

    # Clicks that pass through a control do not uncover it.
    cover = """<!doctype html><button id="go">Go</button>
        <div id="mask" style="position:absolute;inset:0;height:60px"></div>"""
    recording(cover)
    assert judge(cover.replace('60px','0'),0)[0] == {'occluded':'not_reproduced'}
    assert judge(cover.replace('id="go"','id="go" style="pointer-events:none"'),2)[0] == {'occluded':'not_tested'}
    # Here the cover is met by scrolling to the control before the click.
    cover = """<!doctype html><div style="height:1500px"></div>
        <button id="go" onclick="this.hidden=true">Go</button>
        <div style="position:fixed;left:0;right:0;bottom:0;height:300px;background:#ccc"></div>"""
    recording(cover)
    assert judge(cover,1)[0] == {'occluded':'reproduced'}
    assert judge(cover.replace('height:300px','height:0'),0)[0] == {'occluded':'not_reproduced'}

    # Failures with no control of their own are the same when their kind and trigger are,
    # and for a resource the element that asked for it.
    startup = '<!doctype html><p>Ready</p><script>throw Error()</script>'
    recording(startup)
    assert judge(startup,1)[0] == {'script_error':'reproduced'}
    assert judge(startup.replace('throw Error()','Promise.reject()'),1)[0] == {'script_error':'not_reproduced'}
    assert judge('<!doctype html><p>Ready</p>',0)[0] == {'script_error':'not_reproduced'}
    # The page keeps at most 64 failures. A full list may have dropped the recorded one.
    noise = "for(let i=0;i<64;i++)dispatchEvent(new ErrorEvent('error',{message:'ResizeObserver loop completed with undelivered notifications.'}));"
    assert judge(startup.replace('throw',noise+'throw'),2)[0] == {'script_error':'unreached'}
    click = '<!doctype html><button id="try" onclick="throw Error()">Try</button>'
    recording(click)
    assert judge(click,1)[0] == {'script_error':'reproduced'}
    assert judge(click.replace('throw Error()',''),0)[0] == {'script_error':'not_reproduced'}
    assert judge(click.replace('id="try"','id="retry"'),2)[0] == {'script_error':'unreached'}
    image = '<!doctype html><p>Ready</p><img id="logo" alt="Logo" src="missing.png">'
    recording(image)
    assert judge(image,1)[0] == {'resource':'reproduced'}
    assert judge('<!doctype html><p>Ready</p>',0)[0] == {'resource':'not_reproduced'}


def crafted(page):
    # A report is data from outside. It can ask only for what a check could have found.
    saved = page.parent/'crafted.json'
    html = '<!doctype html><p>Shop</p><button id="go" style="position:absolute;left:1700px">Go</button>'
    page.write_text(html)
    report = scan(page)
    issue, = [i for i in report['issues'] if i['check']=='offscreen']
    def replay(*issues, **kwargs):
        saved.write_text(json.dumps(dict(report,issues=list(issues),**kwargs)))
        result = subprocess.run([CLI,'check',page,'--replay',saved,'--json'],text=True,capture_output=True,timeout=90)
        answer = json.loads(result.stdout)
        assert result.returncode == {'pass':0,'fail':1}.get(answer.get('status'),2), answer
        return answer
    assert replay(issue)['status'] == 'fail'
    page.write_text(html.replace('left:1700px','top:80px'))
    assert replay(issue)['status'] == 'pass'
    for wrong in [dict(id=7),dict(id=None),dict(id='../../escape'),dict(id='ABCDEF012345'),dict(id='0'*13),
                  dict(page=7),dict(page='../index.html'),dict(page='/etc/hosts.html'),dict(page='a\nb.html'),
                  dict(check=['offscreen']),dict(check='style'),dict(check='constructor'),
                  dict(selector={}),dict(selector='#go\x1b[2J'),dict(steps='click'),dict(steps=[None]),
                  dict(widths=None),dict(height='844'),dict(variant=1)]:
        assert 'error' in replay(dict(issue,**wrong)), wrong
    for wrong in [None,'issue',[],7]:
        assert 'error' in replay(wrong), wrong
    # Two findings under one id would let a reader lose one of them.
    assert 'error' in replay(issue,dict(issue,selector='#other'))
    assert [r['verdict'] for r in replay(issue,issue)['replayed']] == ['not_reproduced']*2
    # An id is a label. Taking the id of a finding that is fixed answers nothing.
    for selector in ['#gone','p','*','#go, p','::','','button#go:hover']:
        answer = replay(dict(issue,selector=selector))
        assert answer.get('status') != 'pass', (selector[:40],answer)
    # However it is spelled, a selector that names the control gets the answer for that control.
    assert replay(dict(issue,selector=':is('*2000+'#go'+')'*2000))['status'] == 'pass'
    page.write_text(html)
    assert replay(dict(issue,selector='button'))['replayed'][0]['verdict'] == 'reproduced'
    page.write_text(html.replace('left:1700px','top:80px'))
    secret = page.parent/'secret.png'
    secret.write_bytes(b'private')
    answer = replay(dict(issue,screenshot='../secret.png',html='../secret.png',detail='x'*1000))
    assert answer['status'] == 'pass' and 'secret' not in json.dumps(answer), answer
    assert secret.read_bytes() == b'private'
    saved.write_text(json.dumps(dict(report,padding='x'*1048576)))
    assert 'error' in json.loads(run(page,'--replay',saved,'--json',code=2))
    # A form that names a control after a DOM method must not decide a verdict.
    page.write_text(html.replace('left:1700px','top:80px')+'<form><input name="querySelectorAll" aria-label="q"><input name="children" aria-label="c"></form>')
    assert replay(issue)['status'] == 'pass'


def provenance(page):
    # The report says which Dormer and which fixtures it came from. Other fixtures
    # can answer a recorded state with another page.
    page.write_text("""<!doctype html><p>Cart</p><button id="go">Go</button><script>
        fetch('/cart').then(r=>r.json()).then(cart=>{if(cart.broken)go.style.cssText='position:absolute;left:1700px'})
        </script>""")
    bad, good = page.parent/'bad.json', page.parent/'good.json'
    bad.write_text('[{"url":"/cart","body":"{\\"broken\\":true}"}]')
    good.write_text('[{"url":"/cart","body":"{}"}]')
    report = scan(page,'--network',bad,'--save',page.parent/'mocked','--minimize')
    saved = page.parent/'mocked/report.json'
    lines = [json.dumps(dict(jsonrpc='2.0',id=1,method='initialize',params={}))]
    server = json.loads(subprocess.check_output([CLI,'mcp'],input=lines[0]+'\n',text=True,timeout=30))
    assert report['dormerVersion'] == server['result']['serverInfo']['version'], report
    assert len(report['networkFingerprint']) == 64, report
    reduced = json.loads((page.parent/'mocked/repro.json').read_text())
    assert all(reduced[k] == report[k] for k in ('dormerVersion','networkFingerprint','networkMocked')), reduced
    # Spacing and the order of keys are not content.
    bad.write_text('[ {"body": "{\\"broken\\":true}", "url": "/cart"} ]')
    assert not scan(page,'--network',bad,'--replay',saved)['warnings']
    for source in (saved, page.parent/'mocked/repro.json'):
        other = scan(page,'--network',good,'--replay',source,code=2)
        assert any('fixtures' in w and report['networkFingerprint'][:12] in w for w in other['warnings']), other
        allowed = scan(page,'--network',good,'--replay',source,'--allow-changed-network',code=0)
        assert allowed['warnings'] == other['warnings'], allowed
    # Told of a reproduced failure or not, the recorded state is not the one that ran.
    good.write_text('[{"url":"/cart","body":"{\\"broken\\":1}"}]')
    assert {r['verdict'] for r in scan(page,'--network',good,'--replay',saved,code=2)['replayed']} == {'reproduced'}
    good.write_text('[{"url":"/cart","body":"{}"}]')
    # A made-up fingerprint is another fingerprint. An older report has none and says nothing.
    data = json.loads(saved.read_text())
    for forged in ('0'*64, 7, None, '\x1b[2J'):
        saved.write_text(json.dumps(dict(data,networkFingerprint=forged)))
        answer = scan(page,'--network',bad,'--replay',saved,code=2)
        assert answer['warnings'] and '\x1b' not in json.dumps(answer['warnings'],ensure_ascii=False), answer
    del data['networkFingerprint'], data['dormerVersion']
    saved.write_text(json.dumps(data))
    assert not scan(page,'--network',good,'--replay',saved,code=0)['warnings']
    # A report made without fixtures says so too.
    page.write_text('<!doctype html><p>Shop</p><button id="go" style="position:absolute;left:1700px">Go</button>')
    plain = scan(page)
    assert 'networkFingerprint' not in plain
    saved.write_text(json.dumps(plain))
    page.write_text(page.read_text().replace('left:1700px','top:80px'))
    assert scan(page,'--network',good,'--replay',saved,code=2)['warnings']
    assert 'error' in json.loads(run(page,'--allow-changed-network','--json',code=2))


def folders(page):
    # A run without a report gives its folder back, screenshots and all, and nothing else.
    proof = page.parent/'proof'
    def expire(ms, session=False):
        call = dict(path=str(page),directory=str(proof),timeoutMs=ms)
        if session:
            line = json.dumps(dict(v=2,id=1,name='preview_check',arguments=call))
            return json.loads(subprocess.check_output([CLI,'session'],input=line+'\n',text=True,timeout=30))['result']
        done = subprocess.run([CLI,'preview_check',json.dumps(call)],text=True,capture_output=True,timeout=30)
        return json.loads(done.stdout)
    page.write_text('<!doctype html><p>Slow</p><script>const end=performance.now()+400;while(performance.now()<end);</script>')
    assert expire(100)['code'] == 'timeout' and not proof.exists()
    assert expire(100,True)['code'] == 'timeout' and not proof.exists()
    # Late enough to have written screenshots, and still short of a report.
    page.write_text("""<!doctype html><button id="go" style="position:absolute;left:1700px">Go</button>"""
        + ''.join(f'<button id="b{n}" onclick="const end=performance.now()+300;while(performance.now()<end);">B{n}</button>' for n in range(8)))
    seen = False
    process = subprocess.Popen([CLI,'preview_check',json.dumps(dict(path=str(page),directory=str(proof),timeoutMs=4000))],
                               text=True,stdout=subprocess.PIPE)
    while process.poll() is None:
        seen = seen or (proof/'failure-1.png').exists()
        time.sleep(.02)
    assert json.loads(process.stdout.read())['code'] == 'timeout' and seen and not proof.exists()
    process.stdout.close()
    # A file from anyone else keeps the folder and all that is in it.
    process = subprocess.Popen([CLI,'preview_check',json.dumps(dict(path=str(page),directory=str(proof),timeoutMs=4000))],
                               text=True,stdout=subprocess.PIPE)
    while process.poll() is None:
        if (proof/'failure-1.png').exists(): (proof/'notes.txt').write_text('mine')
        time.sleep(.02)
    process.stdout.close()
    assert (proof/'notes.txt').read_text() == 'mine' and (proof/'failure-1.png').exists()
    # So does a folder that was there before.
    held = sorted(proof.iterdir())
    assert 'error' in expire(4000) and sorted(proof.iterdir()) == held
    scan(page,'--save',page.parent/'whole')
    assert (page.parent/'whole/report.json').exists()


def interactions(page):
    page.write_text('''<!doctype html>
        <input id="query" aria-label="Query" oninput="document.querySelector('button').hidden=false">
        <button hidden id="result" style="position:absolute;left:1600px">Result</button>''')
    report = scan(page)
    issue, = [x for x in report['issues'] if x['check'] == 'offscreen']
    assert issue['steps'][0]['action'] == 'type' and issue['steps'][0]['selector'] == '#query', issue

    # Do not spend the entire budget on no-op siblings before testing the
    # controls an action just revealed. Make bounded exploration explicit.
    page.write_text('''<!doctype html><button id="reveal" aria-expanded="false"
        onclick="document.querySelector('#more').hidden=false">Open</button>'''
        + '<button>Unrelated</button>' * 12 + '''
        <button id="more" hidden onclick="document.querySelector('#finish').hidden=false">More</button>
        <button id="finish" style="position:absolute;left:1600px" hidden>Finish</button>''')
    report = scan(page)
    assert report['limited'] and report['warnings'], report
    assert any(x['selector'] == '#finish' for x in report['issues']), report

    # The text of an input does not change body.innerText. It can still
    # unlock a different result when pressing the same button.
    page.write_text('''<!doctype html>
        <label>Search<input id="query"></label>
        <button id="find" onclick="if(document.querySelector('#query').value) document.querySelector('#result').hidden=false">Find</button>
        <button id="result" hidden style="position:absolute;left:1500px">Result</button>''')
    report = scan(page)
    issue, = [x for x in report['issues'] if x['selector'] == '#result']
    assert [step['selector'] for step in issue['steps']] == ['#query', '#find'], issue


def accessibility(page):
    role = '''<!doctype html><div id="settings" role="button" tabindex="0"
        onkeydown="if(event.key==='Enter')document.querySelector('#receipt').hidden=false">Open</div>
        <button hidden id="receipt" style="position:absolute;left:1700px">Print</button>'''
    dialog = '''<!doctype html><button id="open" onclick="document.getElementById('d').hidden=false">Settings</button>
        <div role="dialog" id="d" hidden onkeydown="if(event.key==='Escape')document.querySelector('#gone').hidden=false">
        <button id="dismiss">Dismiss</button></div>
        <button hidden id="gone" style="position:absolute;left:1730px">Exit</button>'''
    for html, target, key in [(role, '#receipt', 'Enter'), (dialog, '#gone', 'Escape')]:
        page.write_text(html)
        report = scan(page)
        issue, = [x for x in report['issues'] if x['selector'] == target]
        assert issue['steps'][-1]['key'] == key, report
    page.write_text('''<!doctype html>
        <button id="noName"><svg width="18" height="18"></svg></button>
        <button id="name" aria-label="Name"><svg width="18" height="18"></svg></button>
        <a href="#ok" aria-labelledby="title"><svg height="18" width="18"></svg></a>
        <span id="title">Details</span><input type="checkbox" id="ok"><label for="ok">Accept</label>''')
    report = scan(page)
    assert [(x['check'], x['selector']) for x in report['issues']] == [('unnamed', '#noName')], report

    page.write_text('''<!doctype html>
      <button id="behind" onclick="if(document.querySelector('dialog').open)throw Error('behind')">Behind</button>
      <dialog id="dlg" aria-modal="true"><button id="ok">OK</button></dialog>
      <script>document.querySelector('dialog').showModal()</script>''')
    assert scan(page, code=0)['status'] == 'pass'
    page.write_text('''<!doctype html><button id="old" onfocus="this.hidden=true"
        onclick="throw Error('hidden target')">Change</button><p>Ready</p>''')
    stale = scan(page, code=2)
    assert not stale['issues'] and stale['incomplete'], stale
    page.write_text('''<!doctype html><button id="sync" onfocus="this.dataset.n=(+this.dataset.n||0)+1"
        onclick="if(this.dataset.n!=='1') throw Error('unexpected focus count')">Count</button>''')
    scan(page, code=0)
    page.write_text('''<!doctype html>
        <button id="open" onpointerdown="document.querySelector('#item').hidden=false">Menu</button>
        <button id="item" style="position:absolute;left:1600px" hidden>Open</button>''')
    report = scan(page)
    assert any(i['selector'] == '#item' and i['steps'][0]['selector'] == '#open' for i in report['issues']), report
    page.write_text('<!doctype html><div role="button" id="custom">Details</div>')
    report = scan(page)
    assert [(x['check'], x['selector']) for x in report['issues']] == [('keyboard', '#custom')], report


def diagnostics(page):
    # A blank shell and failed dependencies are not a green run. Do not copy
    # application errors or typed passwords into the report.
    page.write_text('<!doctype html><div id="root"></div>')
    assert scan(page, code=2)['status'] == 'incomplete'
    page.write_text('''<!doctype html><input type="password" aria-label="Password" value="secret_value">
        <button id="try" onclick="throw new Error('secret_value')">Try</button>
        <img id="bad" alt="Logo" src="missing.png">
        <script src="missing.js"></script>''')
    raw = run(page, '--json', code=1)
    assert 'secret_value' not in raw
    report = json.loads(raw)
    assert any(i['check'] == 'script_error' and i['steps'] == [
        {'action': 'click', 'selector': '#try'}] for i in report['issues']), report
    assert any(i['check'] == 'resource' and i['selector'] == '#bad' for i in report['issues']), report
    assert any(i['check'] == 'resource' and 'script' in i['selector'] for i in report['issues']), report

    page.write_text('''<!doctype html>
        <script>throw Error('startup')</script>
        <button id="add" onclick="throw Error('A')">Add</button>
        <button id="remove" onclick="throw Error('B')">Remove</button>''')
    errors = [i for i in scan(page)['issues'] if i['check'] == 'script_error']
    assert {i['selector'] for i in errors} == {'window', '#add', '#remove'}, errors
    assert all(not i['steps'] or i['steps'][-1]['selector'] == i['selector'] for i in errors), errors

    # WebKit can return descendant boxes even when <details> is closed.
    page.write_text('''<!doctype html><style>details p a {display:inline-block}</style>
        <details><summary>Options</summary><p><a id="method" href="#menu">Read</a></p></details>
        <div style="content-visibility:hidden"><button style="margin-left:1999px">Hidden</button></div>''')
    assert scan(page, code=0)['status'] == 'pass'
    page.write_text('''<!doctype html><p>Ready</p><script>
        dispatchEvent(new ErrorEvent('error', {message:'ResizeObserver loop completed with undelivered notifications.'}))
        </script>''')
    report = scan(page, code=0)
    assert report['warnings'] and report['status'] == 'pass', report

    page.write_text('''<!doctype html><style>
        @keyframes show { from {opacity:0} to {opacity:1} }
        #soon {animation:show 1s 2s backwards;position:absolute;left:1600px}
        </style><div id="root"></div>
        <script>setTimeout(()=>document.querySelector('#root').innerHTML='<button id="soon">Loaded</button>', 180)</script>''')
    report = scan(page)
    assert any(i['selector'] == '#soon' for i in report['issues']), report

    page.write_text('''<!doctype html><p>Offline test</p>
        <script>fetch('https://example.invalid/never').catch(()=>{})</script>''')
    report = scan(page, code=2)
    assert any('offline' in reason for reason in report['incomplete']), report


def protocol(page):
    site = page.parent
    # Tool discovery and a complete check in one closed stdio exchange.
    page.write_text('<!doctype html><p>Working</p>')
    delayed = site / 'delayed.html'
    delayed.write_text('<!doctype html><main aria-busy="true"></main>')
    requests = [
        ('tools/list', {}),
        ('tools/call', {'name':'preview_check', 'arguments':{'path':str(page)}}),
        ('tools/call', {'name':'preview_check', 'arguments':{'path':str(page), 'deep':'false'}}),
        ('tools/call', {'name':'preview_check', 'arguments':{'path':str(page), 'unknown':True}}),
        ('tools/call', {'name':'preview_check', 'arguments':{'path':str(delayed), 'timeoutMs':100}}),
        ('tools/call', {'name':'preview_check', 'arguments':{'path':str(page)}}),
    ]
    lines = [json.dumps(dict(jsonrpc='2.0', id=i, method=method, params=params))
             for i, (method, params) in enumerate(requests)]
    output = subprocess.check_output([CLI, 'mcp'], input='\n'.join(lines)+'\n', text=True, timeout=30)
    answers = {r['id']:r['result'] for r in map(json.loads, output.splitlines())}
    schema, = [t['inputSchema'] for t in answers[0]['tools'] if t['name'] == 'preview_check']
    assert schema['required'] == ['path'] and schema['properties']['deep'] == {'type':'boolean'}
    assert answers[1]['structuredContent']['status'] == 'pass', answers[1]
    assert answers[2]['isError'] and answers[3]['isError']
    assert answers[4]['isError'] and answers[4]['structuredContent']['code'] == 'timeout', answers[4]
    assert answers[5]['structuredContent']['status'] == 'pass', answers[5]

    # Checking a separate, ephemeral site must not occupy the default tab.
    commands = [
        {'v':2, 'id':1, 'name':'preview_check', 'arguments':{'path':str(delayed), 'timeoutMs':500}},
        {'v':2, 'id':2, 'name':'preview_open', 'arguments':{'url':'about:blank', 'backend':'scene'}},
        {'v':2, 'id':3, 'name':'preview_close'},
    ]
    out = subprocess.check_output([CLI,'session'], input=''.join(json.dumps(c)+'\n' for c in commands),
                                  text=True, timeout=10)
    replies = list(map(json.loads, out.splitlines()))
    assert [r['id'] for r in replies] == [2,3,1], replies
    assert replies[1]['result']['closed'] == 'default' and replies[2]['result']['code'] == 'timeout', replies


def evidence(page):
    site = page.parent
    # Opt-in evidence is local, cropped to the failing viewport and cannot
    # overwrite a previous pass. No screenshot data travels over MCP.
    page.write_text('''<!doctype html><style>html{background:rgb(20,49,80)}</style>
        <button id="go" style="margin-left:620px">Save</button>''')
    evidence = site / 'proof'
    raw = run(page, '--save', evidence, '--json', code=1)
    report = json.loads(raw)
    assert 'base64' not in raw and json.loads((evidence/'report.json').read_text()) == report
    image = evidence / report['issues'][0]['screenshot']
    data = image.read_bytes()
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    w, h = struct.unpack('>II', data[16:24])
    assert w >= 320 and w * 844 == h * 320, (w,h)
    assert 'error' in json.loads(run(page, '--save', evidence, '--json', code=2))
    assert image.read_bytes() == data

    page.write_text('''<!doctype html><p>Top</p>
        <main style="margin-top:1800px;height:1100px;background:#0a915e">
        <button style="width:35px;height:30px" id="go"></button></main>''')
    report = scan(page, '--save', site/'below')
    issue, = report['issues']
    assert issue['selector'] == '#go' and issue['screenshotY'] > 1000 and (site/'below'/issue['screenshot']).is_file()

    # Keep stress-only failures separate from the original text.
    page.write_text('''<!doctype html>
        <style>body{margin:0}button{white-space:nowrap;font:16px monospace}
        @media (min-width:967px) and (max-width:969px) {#wide{position:absolute;left:1300px}}
        </style><button id="go">Sign in to your account</button><br><button id="wide">Go</button>''')
    baseline = scan(page)
    assert not any(i['selector'] == '#go' for i in baseline['issues']), baseline
    assert any(i['selector'] == '#wide' for i in baseline['issues']), baseline
    report = json.loads(run('--deep', page, '--json', code=1))
    assert any(i['selector'] == '#go' and i['variant'] == 'long-text' for i in report['issues']), report
    wide, = [i for i in report['issues'] if i['selector'] == '#wide']
    assert wide['widths'] == [[967,969]] and wide['variant'] == 'original', report
    assert report['layouts'] >= 2242

    page.write_text('''<!doctype html><p>Accounts</p>
        <div style="position:fixed;top:calc(100vh + 20px)"><button id="lost">Lost</button></div>
        <div style="margin-top:1100px"><button id="ok">OK</button></div>''')
    report = scan(page)
    assert [(x['check'], x['selector']) for x in report['issues']] == [('offscreen', '#lost')], report

    page.write_text('''<!doctype html><style>
        @media (height:320px) and (width:568px) { #action {position:fixed;top:350px} }
        </style><p>Landscape</p><button id="action">Submit</button>''')
    report = json.loads(run(page, '--json', '--deep', '--save', site/'short', code=1))
    issue, = report['issues']
    assert (issue['width'], issue['height']) == (568,320), issue
    data = (site/'short'/issue['screenshot']).read_bytes()
    w,h = struct.unpack('>II', data[16:24])
    assert w*320 == h*568
    output = run(page, '--replay', site/'short/report.json', code=1)
    assert '568' in output and '1 issue in 1 page  1 layout, 1 state, 0 actions' in output, output


if __name__ == '__main__':
    for check in (form_names, command, responsive, load_replay, replay, identity, verdicts, crafted, provenance, folders, interactions, accessibility, diagnostics, protocol, evidence):
        with tempfile.TemporaryDirectory(prefix='dormer check ') as directory:
            check(Path(directory)/'index.html')
        print(f'check {check.__name__} passed', flush=True)
