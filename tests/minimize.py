"""An action and a stylesheet are both redundant. Verify the emitted artifact independently."""
from html.parser import HTMLParser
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


class Evidence(HTMLParser):
    """Only the documented allow list may reach a saved file."""
    tags = set(('html head body meta style a abbr address article aside b bdi bdo blockquote br button caption cite '
                'code col colgroup dd del details div dl dt em fieldset figure figcaption footer form h1 h2 h3 h4 h5 '
                'h6 header hr i img input label legend li main mark menu nav ol output p pre section select small '
                'span strong sub summary sup table tbody td textarea tfoot th thead time tr u ul wbr').split())
    names = {'class','id','width','height','colspan','rowspan','tabindex','style','dir','type','href','open','role','hidden'}
    meta = 0

    def handle_starttag(self, tag, attrs):
        assert tag in self.tags, tag
        if tag=='meta':
            Evidence.meta += 1
            assert dict(attrs) in ({'charset':'utf-8'}, {'http-equiv':'Content-Security-Policy','content':POLICY}), attrs
            return
        for name, value in attrs:
            assert name in self.names, (tag,name)
            if name=='href': assert value=='#'
            if name=='style': assert inert(value), value

    def handle_comment(self, data): raise AssertionError(data)
    def handle_decl(self, decl): assert decl=='doctype html', decl
    def handle_pi(self, data): raise AssertionError(data)
    def unknown_decl(self, data): raise AssertionError(data)


POLICY = "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'"


def inert(css):
    return not any(word in css.lower() for word in ('url(','image-set(','@import','</style','http','javascript:','expression('))


def audit(artifact):
    saved = artifact.read_text()
    start = '<!doctype html><html'
    assert saved.startswith(start) and saved.count('<style>')==1 and saved.index(POLICY) < saved.index('<style>')
    assert inert(saved[saved.index('<style>'):saved.index('</style>')]), saved
    before = Evidence.meta
    parser = Evidence()
    parser.feed(saved)
    parser.close()
    assert Evidence.meta-before==2, saved
    return saved


def private_layout(root, page):
    # The target and its ancestors survive shrinking, including the document head.
    page.write_text('''<!doctype html><html onfocus="window.key='private-root'">
        <head onload="window.key='private-head'"><title>private-title</title>
        <style>#choice {position:absolute;left:1800px;width:140px}</style></head>
        <body onpointerdown="window.key='private-body'"><!-- private-comment -->
        <form action="/private-path" name="private-name">
          <input id="choice" type="checkbox" checked value="private-value" onclick="window.key='private-click'"
            aria-checked="true" aria-valuetext="private-state" aria-label="private-label" data-x="private-data">
        </form></body></html>''')
    folder = root/'private'
    report = check(page,'--save',folder,'--minimize')
    issue = next(i for i in report['minimized'] if i['selector']=='#choice')
    artifact = folder/issue['html']
    assert 'private-' not in audit(artifact)
    assert any(i['selector']=='#choice' and i['check']=='offscreen' for i in check(artifact)['issues'])

    # An inert copy cannot depend on the user's selection. Keep the path only.
    page.write_text('''<!doctype html><style>#opt:checked {position:absolute;left:1800px}</style>
        <input type="checkbox" id="opt" checked aria-label="private-selection">''')
    folder = root/'dependent'
    report = check(page,'--save',folder,'--minimize')
    opt = next(i for i in report['minimized'] if i['selector']=='#opt' and i['check']=='offscreen')
    assert 'html' not in opt and report['warnings'] and not list(folder.glob('*.html'))
    assert any(i['selector']=='#opt' for i in check(page,'--replay',folder/'repro.json')['issues'])


def masked_text(root, page):
    # Text is evidence only where the finding depends on it. Everything else
    # becomes filler, including text on the target and its ancestors.
    page.write_text('''<!doctype html><style>#lost {position:absolute;left:1800px}</style>
        <p>private-sibling 4111 1111</p>
        <label class="private-class" id="private-id" style="color:rgb(1,2,3)">private-owner
          <span>private-inline</span><button id="lost" class="private-unused">private-label</button></label>''')
    folder = root/'masked'
    report = check(page,'--save',folder,'--minimize')
    issue = next(i for i in report['minimized'] if i['selector']=='#lost')
    saved = audit(folder/issue['html'])
    assert 'private-' not in saved and '4111' not in saved and '>xxxxxxxxxxxxx</button>' in saved, saved
    assert 'rgb' not in saved and saved.count('id=')==1, saved
    assert any(i['selector']=='#lost' and i['check']=='offscreen' for i in check(folder/issue['html'])['issues'])

    # Narrow filler would move this button back inside the viewport, so its
    # label stays. The unrelated text beside it does not.
    page.write_text('''<!doctype html><div>private-note
        <button id="wide" style="display:block;margin-left:180px;font:20px Helvetica;white-space:nowrap">WWWWWWWW</button></div>''')
    folder = root/'needed'
    report = check(page,'--save',folder,'--minimize')
    issue = next(i for i in report['minimized'] if i['selector']=='#wide' and i['check']=='offscreen')
    saved = audit(folder/issue['html'])
    assert 'WWWWWWWW' in saved and 'private-' not in saved, saved
    assert any(i['selector']=='#wide' for i in check(folder/issue['html'])['issues'])


def hostile(root, page):
    # A page under test is untrusted. Whatever it writes, and however it spells
    # it, only allow-listed markup may reach the file and nothing may be active.
    gif = 'data:image/gif;base64,R0lGODlhAQABAAAAACw=#private-url'
    page.write_text('''<!doctype html><html class=\'"><script>window.mark=1</script>\'>
      <head><base href="private-base/"><meta http-equiv="refresh" content="999;url=private-refresh.html">
      <style>
        @import url("data:text/css,#private-import{}");
        @namespace p "private-namespace";
        @font-face {font-family:f; src:url(GIF)}
        #wrap {background:\\75rl("GIF")}
        #wrap {background:-webkit-image-set("GIF" 1x)}
        #lost::before {content:"private-generated"}
        #wrap::after {content:"\\3c /style>\\3c script>window.pwned=1\\3c /script>"}
        #lost {position:absolute;left:1900px}
      </style></head>
      <body id=\'x" onload="window.mark=1\' onload="window.pwned=1" background="GIF">
      <svg><script>window.pwned=1</script><foreignObject><div>private-svg</div></foreignObject></svg>
      <math><mtext><style>* {color:red}</style>private-math</mtext></math>
      <template><b>private-template</b></template><noscript><b>private-noscript</b></noscript>
      <iframe srcdoc="<script>window.pwned=1</script>private-frame"></iframe>
      <object data="data:text/plain,private-object"></object><embed src="data:text/plain,private-embed">
      <form action="javascript:window.pwned=1" id="wrap" style="background:url(GIF)">
        <details open ontoggle="window.pwned=1"><summary>Menu</summary>
          <div class="</style><img src=x onerror=window.mark=1>">
            <img src="GIF" onerror="window.pwned=1" width="10" height="10" alt="private-alt">
            <input type="image" src="GIF" formaction="javascript:window.pwned=1" value="private-value" alt="Go">
            <button id="lost" type="button" formaction="javascript:window.pwned=1" onfocus="window.pwned=1"
              title="private-title" name="private-name" value="private-value">Lost</button>
          </div>
        </details>
      </form></body></html>'''.replace('GIF',gif))
    folder = root/'hostile'
    report = check(page,'--save',folder,'--minimize')
    issue = next(i for i in report['minimized'] if i['selector']=='#lost' and i['check']=='offscreen')
    saved = audit(folder/issue['html'])
    assert 'private-' not in saved and 'pwned' not in saved and 'window.mark' not in saved, saved
    assert any(i['selector']=='#lost' and i['check']=='offscreen' for i in check(folder/issue['html'])['issues'])


def positions(root, page):
    # A control without an id is found by its position among siblings of the
    # same tag. Dropping a hidden sibling must not let a neighbour answer for it.
    page.write_text('''<!doctype html><style>button {position:absolute;width:100px}</style>
        <div><button hidden>A</button><button style="left:1800px">B</button><button style="left:1900px">C</button></div>''')
    folder = root/'positions'
    report = check(page,'--save',folder,'--minimize')
    found = {i['selector']:i['detail'] for i in report['issues'] if i['check']=='offscreen'}
    cases = [i for i in report['minimized'] if i['check']=='offscreen']
    assert len(found)==len(cases)==2 and len(set(found.values()))==2, report
    for issue in cases:
        saved = audit(folder/issue['html'])
        again = {i['selector']:i['detail'] for i in check(folder/issue['html'])['issues'] if i['check']=='offscreen'}
        assert again.get(issue['selector'])==found[issue['selector']], (issue,again,saved)
    # Reduction sorts its cases another way than the report. The id says which finding each came from.
    names = {(i['check'],i['selector']):i['id'] for i in report['issues']}
    assert all(names[i['check'],i['selector']]==i['id'] and 'of' not in i for i in report['minimized']), report
    assert [i['id'] for i in report['minimized']] != [i['id'] for i in report['issues']], report


def form_names(root, page):
    # A form exposes its controls by name and id, which shadows its own DOM API.
    # Ordinary names must not corrupt the copy. Hostile ones must never cost the report.
    page.write_text('''<!doctype html><form style="position:absolute;left:1800px" dir="rtl">
        <input name="style" aria-label="s"><input name="dir" aria-label="d"><input name="id" aria-label="i">
        <button id="remove" type="button">Remove</button><button id="lost" type="button">Lost</button></form>''')
    folder = root/'names'
    report = check(page,'--save',folder,'--minimize')
    issue = next(i for i in report['minimized'] if i['selector']=='#lost' and i['check']=='offscreen')
    saved = audit(folder/issue['html'])
    assert 'object' not in saved and 'left: 1800px' in saved, saved
    for number, name in enumerate(['matches','hasAttribute','getAttribute','childNodes']):
        page.write_text(f'''<!doctype html><form><input name="{name}" aria-label="n">
            <button id="lost" type="button" style="position:absolute;left:1800px">Lost</button></form>''')
        folder = root/f'clobber{number}'
        report = check(page,'--save',folder,'--minimize')
        assert any(i['selector']=='#lost' for i in report['minimized']) and (folder/'repro.json').exists(), (name,report)


def css_strings(root, page):
    # A rule the finding needs can also carry strings and URLs it does not.
    page.write_text('''<!doctype html><style>
        :root {--gap:1800px; --api:"https://admin.invalid/?token=private-token"; --who:'private-person'}
        #lost {position:absolute; left:var(--gap); --note:"private-note"}
      </style><button id="lost">Lost</button>''')
    folder = root/'strings'
    report = check(page,'--save',folder,'--minimize')
    issue = next(i for i in report['minimized'] if i['selector']=='#lost' and i['check']=='offscreen')
    saved = audit(folder/issue['html'])
    assert 'private-' not in saved and 'admin' not in saved and '1800px' in saved, saved
    assert any(i['selector']=='#lost' and i['check']=='offscreen' for i in check(folder/issue['html'])['issues'])

    # Generated text that pushes the control past the edge is evidence, so it stays.
    page.write_text('''<!doctype html><style>
        #wide {display:block;margin-left:180px;font:20px Helvetica;white-space:nowrap}
        #wide::before {content:"WWWWWWWW"}</style><button id="wide" aria-label="Wide"></button>''')
    folder = root/'generated'
    report = check(page,'--save',folder,'--minimize')
    issue = next(i for i in report['minimized'] if i['selector']=='#wide' and i['check']=='offscreen')
    assert 'WWWWWWWW' in audit(folder/issue['html'])

    # An unquoted URL cannot be blanked. Its rule goes, and with it the copy.
    page.write_text('''<!doctype html><style>
        :root {--gap:1800px; --host:https://admin.invalid/private-path}
        #lost {position:absolute; left:var(--gap)}</style><button id="lost">Lost</button>''')
    folder = root/'unquoted'
    report = check(page,'--save',folder,'--minimize')
    issue = next(i for i in report['minimized'] if i['selector']=='#lost' and i['check']=='offscreen')
    assert 'html' not in issue and report['warnings'], report
    assert not any('private-' in f.read_text() for f in folder.glob('*.html'))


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
    # A reduced case answers for the finding it came from, under that finding's id.
    again = check(page,'--replay',target/'repro.json')
    names = {(i['check'],i['selector']):i['id'] for i in report['issues']}
    assert names['offscreen','#lost']==case['id']
    assert [(r['id'],r['verdict']) for r in again['replayed']]==[(i['id'],'reproduced') for i in reduced['issues']], again
    assert {i['id'] for i in again['issues']}=={i['id'] for i in reduced['issues']}, again
    whole = page.read_text()
    page.write_text(whole.replace('id="lost"','id="found"'))
    stale = check(page,'--replay',target/'repro.json')
    assert {r['selector']:r['verdict'] for r in stale['replayed']}['#lost']=='target_missing', stale
    page.write_text(whole)
    page.write_text(page.read_text().replace('left:2000px','left:22px;top:155px'))
    assert check(page,'--replay',target/'repro.json',code=0)['status']=='pass'
    page.write_text("""<!doctype html><button id="bad" onclick="throw Error('private')">Try</button>""")
    failed = check(page, '--minimize', '--save', root/'scripts')
    failure, = failed['minimized']
    assert failure['check']=='script_error' and failure['selector']=='#bad'
    assert failure['steps']==[{'action':'click','selector':'#bad'}]
    assert not list((root/'scripts').glob('*.html')) and 'private' not in json.dumps(failed)
    private_layout(root,page)
    masked_text(root,page)
    hostile(root,page)
    positions(root,page)
    form_names(root,page)
    css_strings(root,page)
print('Minimized HTML, CSS, shortest path, redaction, hostile markup and replay passed')
