"""Several steps on one tab in one call, on Scene and on WebKit.

expecting   An action that waits for its result on one live Scene tab does not hold up another tab.
steps       Every step ends as it must. The answer has one entry for each, and an observation is whole.
stops       The run ends at the first step that does not, and nothing after it is sent.
refuses     A bad step anywhere, or a bad list, sends nothing.
times       The run answers by its deadline, whatever its steps ask for, and says how far the last one got.
called_off  A cancel at any moment ends it. The answer lists what was sent.
holds       Nothing else runs on the tab in between. Other tabs go on.
large       An answer stays within 1 MiB.
clock       A manual Scene clock is stepped between an action and what it leads to.
breaks      A page that throws, hides events, hangs, navigates, reloads or closes itself.
together    A role and name, something gone and one part of the page, as steps. A bad word anywhere sends nothing.
dies        WebKit only. A page whose process ends stops the run at once, and the next run sends nothing.
human       WebKit only. A person has the tab: reads go on and the first action ends the run.
direct      The same through the C library and the command line, where nothing is queued.
mcp         The same over MCP.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from sessions import CLI, LIB, Session, code, profile


def later(s, ms, tab='a', style=''):
    """A button that puts Saved on the page some time after the click."""
    html = f'<div style="{style}"></div><button id=b>Go</button><p id=s></p>'
    s.value('(()=>{document.body.innerHTML='+repr(html)+""";window.hits=0;document.getElementById('b').onclick=()=>{hits++;
        setTimeout(()=>{document.getElementById('s').textContent='Saved'},%d)}})()""" % ms,tabId=tab)


def expecting():
    with Session() as s:
        for tab in 'ab': s.ok('preview_open',tabId=tab,url='about:blank',backend='scene',height=300)
        saved = dict(condition='text',value='Saved',timeoutMs=5000)
        later(s,1200)
        act = s.start('preview_act',tabId='a',action='click',locator='#b',expect=saved)
        for _ in range(5):
            start = time.monotonic()
            s.ok('preview_status',tabId='b')
            took = time.monotonic()-start
            assert took<.5, f'the other tab waited {took:.1f} s'
        told = s.answer(act)
        assert told['outcome']=='verified' and told['value'] is True and told['dispatch']=='scene', told
        assert (told['target']['role'],told['target']['name'])==('button','Go'), told
        again = s.call('preview_act',tabId='a',action='click',locator='#b',expect=saved)
        assert code(again)==('operation_failed','rejected') and s.value('hits',tabId='a')==1, again
        later(s,60000,style='height:900px')
        missed = s.call('preview_act',tabId='a',action='click',locator='#b',expect=dict(saved,timeoutMs=200))
        assert code(missed)==('timeout','timeout') and missed['scrolled'] and s.value('hits',tabId='a')==1, missed
        later(s,60000)
        act = s.start('preview_act',tabId='a',action='click',locator='#b',expect=saved)
        time.sleep(.3)
        s.cancel(act)
        assert code(s.answer(act,1))==('cancelled','dispatched') and s.value('hits',tabId='a')==1
        # network_idle can hold already, and a refusal is still a refusal.
        assert s.ok('preview_act',tabId='a',action='click',locator='#b',expect=dict(condition='network_idle'))['outcome']=='verified'
        assert code(s.call('preview_act',tabId='a',action='click',locator='#none',expect=saved))[1]=='rejected'
        assert code(s.call('preview_act',tabId='none',action='click',locator='#b',expect=saved))==('unknown_tab','rejected')
        s.quiet()


def click(locator='#b', **more): return dict(act=dict(action='click',locator=locator,**more))
def shows(text, ms=2000): return dict(condition='text',value=text,timeoutMs=ms)
def kinds(told): return [step['kind'] for step in told['steps']]


def opened(s, backend, **more): s.ok('preview_open',**{**dict(url='about:blank',backend=backend,width=600,height=400),**more})
def hits(s): return s.value('hits')


def page(s, html, script=''):
    s.value('(()=>{window.hits=[];document.body.innerHTML='+json.dumps(html)+""";
        for (const el of document.querySelectorAll('button')) el.onclick=()=>hits.push(el.id);"""+script+'})()')


FORM = '<button id=a>Open</button><button id=b>Save</button><button id=c>Close</button><p id=s></p>'
SAY = "document.getElementById('%s').addEventListener('click',()=>{document.getElementById('s').textContent='%s'});"


def steps(s, backend):
    opened(s,backend)
    page(s,FORM,SAY%('a','Editing')+SAY%('b','Saved'))
    told = s.ok('preview_run',steps=[click('#a',expect=shows('Editing')),click(expect=shows('Saved')),
        dict(wait=shows('Saved')),dict(observe=dict(compact=True))])
    assert (told['value'],told['outcome'],told['verified'])==(True,'completed',True), told
    assert kinds(told)==['act','act','wait','observe'] and hits(s)==['a','b'], told
    assert all(type(step['ms']) is int and 'error' not in step for step in told['steps']), told
    assert told['steps'][1]['outcome']=='verified' and told['steps'][1]['target']['name']=='Save', told
    assert set(told['steps'][2])=={'kind','ms'}, told
    # An observation is what a call of its own answers, and its keys work in the next step.
    single = s.ok('scene_query',compact=True)
    assert told['steps'][3]['result']['nodes']==single['nodes'], told
    key = next(row['nodeKey'] for row in single['nodes'] if row['name']=='Close')
    told = s.ok('preview_run',steps=[click('scene-node='+key,sceneId=single['sceneId'])])
    assert told['verified'] is False and told['steps'][0]['outcome']=='dispatched' and hits(s)==['a','b','c'], told
    assert s.ok('preview_run',steps=[dict(observe={})])['verified'] is False


def stops(s, backend):
    opened(s,backend)
    page(s,FORM)
    for bad, ending in [(click('#none',timeoutMs=300),('operation_failed','rejected')),(click(expect=shows('Never',200)),('timeout','timeout')),
            (dict(wait=shows('Never',200)),('timeout',None)),(dict(observe=dict(sinceSceneId='none')),('unknown_scene',None))]:
        s.value('hits.length=0')
        told = s.call('preview_run',steps=[click('#a'),bad,click('#c')])
        sent = ['a','b'] if ending==('timeout','timeout') else ['a']
        assert (told['code'],told['outcome'],told['stoppedAt'],len(told['steps']))==(ending[0],'stopped',2,2), told
        assert told['error']=='Stopped at step 2: '+told['steps'][1]['error'] and 'value' not in told, told
        assert code(told['steps'][1])==ending and told['steps'][0]['outcome']=='dispatched' and hits(s)==sent, (told,hits(s))
    assert s.call('preview_run',tabId='none',steps=[click()])['steps'][0]['code']=='unknown_tab'


def refuses(s, backend):
    opened(s,backend)
    page(s,FORM)
    good = click('#a')
    for at, bad in [(2,dict(act=dict(action='fly'))),(2,click(more=1)),(2,click(tabId='default')),(2,dict(observe=dict(tabId='x'))),
            (2,click(expect=dict(condition='smell'))),(2,click(timeoutMs=60001)),(2,dict(wait={})),(2,dict(observe=dict(maxNodes=0))),
            (2,dict(clock=dict(mode='live',frames=1))),(2,dict(click={})),(2,{}),(2,dict(good,wait=shows('x'))),
            (2,dict(preview_run=dict(steps=[good]))),(2,dict(act=[])),(2,dict(act=None)),(16,dict(act=7))]:
        told = s.call('preview_run',steps=[good]*(at-1)+[bad])
        assert told['code']=='invalid_arguments' and told['error'].startswith(f'Step {at}: ') and 'steps' not in told, (bad,told)
    for bad in [dict(steps=[]),dict(steps=[good]*17),{},dict(steps=good),dict(steps=[good,7]),dict(steps=[good],timeoutMs=99),
            dict(steps=[good],timeoutMs=120001),dict(steps=[good],more=1)]:
        assert s.call('preview_run',**bad)['code']=='invalid_arguments', bad
    # A key said twice, at any depth, and a tabId that is spelled to hide.
    for steps in ['[{"act":{"action":"click","locator":"#a"},"act":{"action":"click","locator":"#b"}}]',
            '[{"act":{"action":"click","locator":"#a","locator":"#b"}}]','[{"observe":{"rect":{"x":0,"x":0,"y":0,"w":1,"h":1}}}]',
            r'[{"act":{"action":"click","locator":"#a","tab\u0049d":"other"}}]',
            '[{"act":{"action":"click","locator":"#a","expect":{"condition":"text","value":"a","value":"b"}}}]']:
        s.process.stdin.write('{"v":2,"id":"raw","name":"preview_run","arguments":{"steps":%s}}\n' % steps)
        s.process.stdin.flush()
        assert s.answer('raw')['code']=='invalid_arguments', steps
    # A list near the 1 MiB a line may hold is read. One past it is not.
    text = 'x'*65000
    told = s.call('preview_run',steps=[good]+[dict(act=dict(action='type',locator='#none',text=text,timeoutMs=100))]*15)
    assert told['stoppedAt']==2 and hits(s)==['a'], str(told)[:300]
    s.start('preview_run',steps=[dict(act=dict(action='type',locator='#a',text='x'*66000))]*16)
    assert s.answer(None)['error']=='Malformed request' and hits(s)==['a']


MARGIN = .25


def times(s, backend):
    def ends(limit, tab, *listed):
        """The answer of a run that its deadline ended, and no later than that and the margin."""
        start = time.monotonic()
        told = s.call('preview_run',timeoutMs=limit,tabId=tab,steps=list(listed))
        took = time.monotonic()-start-limit/1000
        assert (told['code'],told['outcome'],told['stoppedAt'])==('timeout','stopped',len(told['steps'])), told
        assert -.05<took<MARGIN, f'{listed[0]} ended {took:.2f} s after its {limit} ms: {told}'
        return told['steps'][-1]
    never = dict(condition='selector',value='#never',timeoutMs=60000)
    opened(s,backend)
    page(s,FORM)
    assert code(ends(1500,'default',*[dict(wait=never)]*16))==('timeout',None)
    assert code(ends(1500,'default',*[click(expect=never,timeoutMs=60000)]*16))==('timeout','dispatched') and hits(s)==['b']
    # An expectation that misses in its own time says so.
    assert code(s.call('preview_run',steps=[click(expect=shows('Never',200))])['steps'][0])==('timeout','timeout')
    if backend=='wk':
        for native in (False,True):
            # The target turns up late, and what it should lead to never does.
            s.value("(()=>{window.hits=[];document.body.innerHTML='';setTimeout(()=>{document.body.innerHTML='<button id=b onclick=hits.push(this.id)>Go</button>'},700)})()")
            assert code(ends(1000,'default',click(expect=never,native=native,timeoutMs=60000),click()))==('timeout','dispatched') and hits(s)==['b']
            # The page is busy, so the script that would send it cannot say anything.
            s.value('(()=>{hits.length=0;setTimeout(()=>{const e=Date.now()+900;while(Date.now()<e);},50)})()')
            time.sleep(.1)
            assert code(ends(400,'default',click(native=native)))==('timeout','failed' if native else 'ambiguous')
            time.sleep(.8)
            assert hits(s)==[], 'an action went on after its run'
        return
    # A step behind other work on the one Scene thread is not sent. One under way there cannot be stopped,
    # so the run leaves it and what comes next waits for it.
    opened(s,backend,tabId='slow',clock='manual')
    s.value("(()=>{const f=()=>{for(let i=0;i<20000;i++);requestAnimationFrame(f)};f()})()",tabId='slow')
    long = dict(mode='manual',frames=3600)
    start = time.monotonic()
    s.call('clock_step',tabId='slow',**long)
    alone = time.monotonic()-start
    assert alone>.6, f'the slow step took only {alone:.2f} s'
    s.value('hits.length=0')
    busy = s.start('clock_step',tabId='slow',**long)
    time.sleep(.1)
    assert code(ends(200,'default',click()))==('timeout','cancelled')
    s.answer(busy)
    assert hits(s)==[]
    s.ok('preview_close',tabId='slow')
    opened(s,backend,tabId='slow',clock='manual')
    s.value("(()=>{const f=()=>{for(let i=0;i<20000;i++);requestAnimationFrame(f)};f()})()",tabId='slow')
    assert ends(200,'slow',dict(clock=long),dict(observe={}))['kind']=='clock'
    assert 'error' not in s.call('preview_status',tabId='slow')


def called_off(s, backend):
    opened(s,backend)
    never = dict(condition='selector',value='#never',timeoutMs=20000)
    # In the middle of each kind that waits. What was sent stays said.
    for steps, at, ran, sent in [([dict(wait=never),click()],1,[None],[]),([click('#a'),dict(wait=never),click()],2,['dispatched',None],['a']),
            ([click('#a'),click(expect=never),click('#c')],2,['dispatched','dispatched'],['a','b'])]:
        page(s,FORM)
        run = s.start('preview_run',steps=steps)
        behind = s.start('preview_status')
        time.sleep(.35)
        s.cancel(run,run)
        told = s.answer(run,1)
        assert code(told)==('cancelled','cancelled') and told['stoppedAt']==at, told
        assert [step.get('outcome') for step in told['steps']]==ran and told['steps'][-1]['code']=='cancelled' and hits(s)==sent, (told,hits(s))
        assert 'error' not in s.answer(behind,2)
        s.cancel(run)
    # Before it starts, in its lane.
    blocker = s.start('preview_wait_for',**never)
    run = s.start('preview_run',steps=[click()])
    time.sleep(.1)
    s.cancel(run,blocker)
    told = s.answer(run,1)
    assert (code(told),told['stoppedAt'],told['steps'])==(('cancelled','cancelled'),1,[]), told
    s.answer(blocker,1)
    # At any moment. The page saw the actions the answer lists and no others.
    ends = set()
    for n in range(40):
        page(s,FORM)
        run = s.start('preview_run',steps=[click('#a'),dict(observe={}),click(),dict(observe={}),click('#c')])
        time.sleep(n*.0006)
        s.cancel(run)
        told = s.answer(run,3)
        sent = [('a','','b','','c')[at] for at, step in enumerate(told['steps']) if step['kind']=='act' and step.get('outcome')=='dispatched']
        maybe = [step for step in told['steps'] if step.get('outcome')=='ambiguous']
        seen = hits(s)
        assert seen==sent or (maybe and seen[:len(sent)]==sent and len(seen)==len(sent)+1), (told,seen)
        assert told.get('code') in (None,'cancelled'), told
        ends.add(told.get('stoppedAt'))
    assert len(ends)>1, ends


def holds(s, backend):
    opened(s,backend)
    page(s,FORM,"document.getElementById('a').addEventListener('click',()=>setTimeout(()=>{document.getElementById('s').textContent='Late'},300));")
    run = s.start('preview_run',steps=[click('#a'),dict(wait=shows('Late')),click()])
    between = s.start('preview_evaluate',expression='hits.push("x")')
    closing = s.start('preview_close')
    assert s.answer(run)['outcome']=='completed'
    assert s.answer(between)['value']==3 and s.answer(closing)['closed']=='default'
    assert not s.early, s.early
    # The rest of the session goes on during a run.
    opened(s,backend)
    opened(s,backend,tabId='other')
    run = s.start('preview_run',steps=[dict(wait=shows('Never',900))])
    start = time.monotonic()
    s.ok('preview_status',tabId='other')
    assert time.monotonic()-start<.4 and s.answer(run)['code']=='timeout'
    s.ok('preview_close',tabId='other')


def large(s, backend):
    opened(s,backend)
    page(s,FORM+'<ul></ul>',"document.querySelector('ul').innerHTML=Array.from({length:700},(_,n)=>'<li>'+n+' '+'word '.repeat(45)+'</li>').join('');")
    told = s.call('preview_run',steps=[click('#a')]+[dict(observe=dict(maxNodes=5000))]*8+[click()])
    at = told['stoppedAt']
    assert (told['code'],told['outcome'])==('result_too_large','stopped') and 2<at<9 and len(told['steps'])==at, (told.get('code'),at)
    last = told['steps'][-1]
    assert last['code']=='result_too_large' and 'result' not in last and all('result' in step for step in told['steps'][1:-1]), last
    size = len(json.dumps(told,separators=(',',':'),ensure_ascii=False).encode())
    assert 500000<size<=1048576 and hits(s)==['a'], size


def clock(s, backend):
    if backend=='wk':
        opened(s,backend)
        told = s.call('preview_run',steps=[dict(clock=dict(mode='manual',frames=1))])
        assert told['code']=='unsupported_backend' and told['stoppedAt']==1, told
        return
    opened(s,backend,clock='manual')
    page(s,FORM,"document.getElementById('a').addEventListener('click',()=>setTimeout(()=>{document.getElementById('s').textContent='Late'},400));")
    told = s.call('preview_run',steps=[click('#a'),dict(wait=shows('Late')),click()])
    assert (told['code'],told['stoppedAt'])==('timeout',2) and 'clock_step' in told['error'], told
    told = s.ok('preview_run',steps=[click('#a'),dict(clock=dict(mode='manual',deltaMs=500)),dict(wait=shows('Late')),dict(observe={})])
    assert kinds(told)==['act','clock','wait','observe'] and told['steps'][3]['result']['clockMode']=='manual', told


def breaks(s, backend):
    """What a page does to a run in the middle of it."""
    if backend=='scene':
        opened(s,backend)
        page(s,FORM,"document.getElementById('a').onclick=()=>{throw Error('no')};")
        told = s.call('preview_run',steps=[click('#a'),click()])
        assert (told['outcome'],told['stoppedAt'],told['steps'][0]['outcome'])==('stopped',1,'failed'), told
        told = s.call('preview_run',steps=[click()])
        assert told['code']=='reload_required' and told['steps'][0]['outcome']=='rejected', told
        return
    # WebKit's own input answers nothing. An event nobody saw arrive ends the run although it has no error.
    opened(s,backend)
    page(s,FORM,"addEventListener('mouseup',e=>e.stopImmediatePropagation(),true);")
    told = s.call('preview_run',steps=[click('#a',native=True),click()])
    assert (told['code'],told['outcome'],told['stoppedAt'])==('unexpected_outcome','stopped',1), told
    assert told['steps'][0]['outcome']=='ambiguous' and 'error' not in told['steps'][0] and hits(s)==['a'], told
    # A handler that keeps the page busy past the end of the run.
    s.ok('preview_close')
    opened(s,backend)
    page(s,FORM,"document.getElementById('a').onclick=()=>{hits.push('a');const e=Date.now()+1500;while(Date.now()<e);};")
    start = time.monotonic()
    told = s.call('preview_run',timeoutMs=500,steps=[click('#a'),click()])
    assert (code(told['steps'][0]),told['stoppedAt'],time.monotonic()-start<1)==(('timeout','ambiguous'),1,True), told
    assert hits(s)==['a']
    # An observation takes no limit of its own, and gets the run's.
    s.value("setTimeout(()=>{const e=Date.now()+1500;while(Date.now()<e);},100)")
    time.sleep(.15)
    start = time.monotonic()
    told = s.call('preview_run',timeoutMs=500,steps=[dict(observe={}),click()])
    assert (told['code'],told['stoppedAt'],time.monotonic()-start<1)==('timeout',1,True), told
    s.ok('preview_close')
    with tempfile.TemporaryDirectory() as root:
        root = Path(root).resolve()
        (root/'index.html').write_text('<!doctype html><title>One</title><a id=go href=next.html>Next</a><button id=again onclick="location.reload()">Again</button><button id=shut onclick="window.close()">Shut</button>')
        (root/'next.html').write_text('<!doctype html><title>Two</title><p>Second</p><button id=b onclick="this.textContent=\'Saved\'">Save</button>')
        s.ok('preview_open',url='kit://app/index.html',root=str(root))
        told = s.ok('preview_run',steps=[click('#go'),dict(wait=shows('Second')),click(expect=shows('Saved')),dict(observe=dict(role='button'))])
        assert told['steps'][3]['result']['nodes'][0]['name']=='Saved', told
        s.ok('preview_navigate',url='kit://app/index.html')
        told = s.call('preview_run',steps=[click('#again'),dict(wait=shows('Again')),click('#shut'),dict(wait=shows('Again')),dict(observe={}),click('#go',expect=shows('Second'))])
        # Only a page that a script opened may close itself. A reload may lose the answer of the click that asked for it.
        assert told['outcome']=='completed' or (told['stoppedAt']==1 and told['steps'][0]['outcome']=='ambiguous'), told


PARTS = ('<section id=one><button id=a>Save</button><p id=p1>Draft</p></section>'
    '<section id=two><button id=b>Delete</button><button id=c>Save copy</button></section><p id=s></p>')
def named(name, **more): return dict(act=dict(action='click',target=dict(role='button',name=name),**more))


def together(s, backend):
    opened(s,backend)
    page(s,PARTS,"""document.getElementById('a').addEventListener('click',()=>setTimeout(()=>{
        document.getElementById('p1').remove();document.getElementById('s').textContent='Saved'},250));""")
    gone = dict(condition='selector',value='#p1',timeoutMs=3000,**{'not':True})
    told = s.ok('preview_run',steps=[named('Save',expect=gone),dict(wait=dict(condition='text',value='Draft',timeoutMs=1000,**{'not':True})),
        dict(observe=dict(within='#two')),dict(observe=dict(within='#one',compact=True))])
    assert told['outcome']=='completed' and told['verified'] is True and hits(s)==['a'], told
    assert told['steps'][0]['outcome']=='verified' and told['steps'][0]['target']['name']=='Save', told
    two = told['steps'][2]['result']
    assert sorted(row['name'] for row in two['nodes'] if row.get('role')=='button')==['Delete','Save copy'] and two['truncated'] is False, two
    # It is gone already, so the same list stops at its first step and sends nothing.
    again = s.call('preview_run',steps=[named('Save',expect=gone),named('Delete')])
    assert (again['code'],again['outcome'],again['stoppedAt'])==('operation_failed','stopped',1), again
    assert again['steps'][0]['outcome']=='rejected' and len(again['steps'])==1 and hits(s)==['a'], again
    # Two buttons alike stop the run before the second is sent.
    s.value("document.getElementById('c').textContent='Delete'")
    twice = s.call('preview_run',steps=[named('Save'),named('Delete'),named('Save')])
    assert (twice['code'],twice['stoppedAt'])==('ambiguous_target',2) and hits(s)==['a','a'], twice
    assert [step.get('outcome') for step in twice['steps']]==['dispatched','rejected'], twice
    for bad in (dict(wait=dict(condition='network_idle',**{'not':True})),dict(act=dict(action='click',locator='#a',target=dict(role='button',name='Save'))),
            dict(observe=dict(within='#one',sinceSceneId='x')),dict(wait=dict(condition='selector',value='('*40+'a'+')'*40)),
            dict(act=dict(action='click',target=dict(role='',name='Save')))):
        refused = s.call('preview_run',steps=[named('Save'),bad])
        assert refused['code']=='invalid_arguments' and 'steps' not in refused and hits(s)==['a','a'], (bad,refused)
    key = next(row['nodeKey'] for row in s.ok('scene_query')['nodes'] if row.get('name')=='Delete' and row['tag']=='button')
    s.value("document.getElementById('two').remove()")
    dead = s.call('preview_run',steps=[dict(observe=dict(within='scene-node='+key)),named('Save')])
    assert (dead['code'],dead['stoppedAt'])==('stale_target',1) and hits(s)==['a','a'], dead
    if backend=='scene':
        # A selector Scene cannot read stops the run at that step.
        told = s.call('preview_run',steps=[named('Save',expect=dict(condition='selector',value='a:nth-of-type(2n+1 of .x)')),named('Save')])
        assert (told['code'],told['stoppedAt'])==('invalid_arguments',1) and told['steps'][0]['outcome']=='rejected' and hits(s)==['a','a'], told


def dies():
    with Session() as s:
        opened(s,'wk')
        # WebKit's selector parser runs out of stack, as a hostile page can have it do.
        die = "document.querySelector(':is('.repeat(60000)+'b'+')'.repeat(60000))"
        page(s,PARTS,"document.getElementById('b').addEventListener('click',()=>{"+die+"});")
        start = time.monotonic()
        told = s.call('preview_run',timeoutMs=20000,steps=[named('Save'),named('Delete',expect=shows('never',15000)),named('Save')])
        took = time.monotonic()-start
        assert (told['code'],told['outcome'],told['stoppedAt'])==('process_terminated','stopped',2) and took<8, (took,told)
        assert [step.get('outcome') for step in told['steps']]==['dispatched','ambiguous'], told
        after = s.call('preview_run',steps=[named('Save')])
        assert (after['code'],after['stoppedAt'])==('process_terminated',1) and after['steps'][0]['outcome']=='rejected', after
        assert s.ok('preview_status')['crashed'] is True
        s.ok('preview_close')
        s.quiet()


def human():
    with profile() as own, Session() as s:
        opened(s,'wk',profile=own)
        page(s,FORM)
        s.ok('preview_handoff',show=True)
        try: told = s.call('preview_run',steps=[dict(wait=shows('Open')),dict(observe={}),click('#a'),click()])
        finally: s.ok('preview_handoff',show=False)
        assert (told['code'],told['outcome'],told['stoppedAt'],told['steps'][2]['outcome'])==('human_control','stopped',3,'rejected'), told
        assert hits(s)==[] and s.ok('preview_run',steps=[click('#a')])['outcome']=='completed'


DIRECT = """
import json, sys, time
sys.path[:0] = ['tests','bench']
from scene import binding
call = binding(sys.argv[1])
for backend in ('scene','wk'):
    call('preview_open',url='about:blank',backend=backend)
    call('preview_evaluate',expression='''(()=>{window.hits=0;document.body.innerHTML='<button id=b>Go</button><p></p>';
        document.getElementById('b').onclick=()=>{hits++;setTimeout(()=>{document.querySelector('p').textContent='Saved'},200)}})()''')
    click = dict(act=dict(action='click',locator='#b'))
    told = call('preview_run',steps=[dict(act=dict(click['act'],expect=dict(condition='text',value='Saved'))),dict(observe=dict(role='button'))])
    assert told['verified'] and told['steps'][1]['result']['nodes'][0]['name']=='Go', told
    told = call('preview_run',fail=True,timeoutMs=400,steps=[click,dict(wait=dict(condition='text',value='Never')),click])
    assert (told['code'],told['stoppedAt'])==('timeout',2), told
    assert call('preview_evaluate',expression='hits')['value']==2
    if backend=='wk':
        call('preview_evaluate',expression='''(()=>{document.body.innerHTML='';setTimeout(()=>{document.body.innerHTML='<button id=b>Go</button>'},700)})()''')
        start = time.monotonic()
        told = call('preview_run',fail=True,timeoutMs=1000,steps=[dict(act=dict(click['act'],expect=dict(condition='text',value='Never')))])
        assert time.monotonic()-start<1.25 and told['steps'][0]['outcome']=='dispatched', (time.monotonic()-start,told)
    call('preview_close')
"""


def direct():
    done = subprocess.run([sys.executable,'-c',DIRECT,LIB],stderr=subprocess.PIPE,text=True,timeout=40)
    assert done.returncode==0, done.stderr[-400:]
    # One call of the CLI has no tab to run on.
    done = subprocess.run([CLI,'preview_run',json.dumps(dict(steps=[click()]))],stdout=subprocess.PIPE,text=True,timeout=20)
    told = json.loads(done.stdout)
    assert done.returncode==1 and (told['code'],told['stoppedAt'],told['steps'][0]['outcome'])==('unknown_tab',1,'rejected'), told


def mcp():
    with Session('mcp') as s:
        s.ok('preview_open',url='about:blank')
        assert s.ok('preview_run',steps=[dict(observe={})])['outcome']=='completed'
        run = s.start('preview_run',steps=[dict(observe={}),dict(wait=shows('Never',20000))])
        time.sleep(.3)
        s.cancel(run)
        told = s.answer(run,1)
        assert code(told)==('cancelled','cancelled') and told['stoppedAt']==2, told
        s.quiet()


if __name__=='__main__':
    failed = False
    both = (steps,stops,refuses,times,called_off,holds,large,clock,breaks,together)
    for case in (expecting,*both,dies,human,direct,mcp):
        if sys.argv[1:] and case.__name__ not in sys.argv[1:]: continue
        for backend in ('scene','wk') if case in both else ('',):
            problem = None
            try:
                if not backend: case()
                else:
                    with Session() as s:
                        case(s,backend)
                        s.quiet(.1)
            except (AssertionError,KeyError,IndexError,StopIteration,TypeError,OSError,subprocess.SubprocessError) as raised:
                problem = f'{type(raised).__name__}: {raised}'
            print(f"{backend:5} {case.__name__:10} {'FAIL  '+problem[:600] if problem else 'pass'}",flush=True)
            failed |= bool(problem)
    sys.exit(1 if failed else 0)
