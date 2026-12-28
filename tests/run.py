"""Several steps on one tab, and what a wait does to the others.

expecting  An action that waits for its result on one live Scene tab does not hold up another tab.
"""
import subprocess
import sys
import time

from sessions import Session, code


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


if __name__=='__main__':
    failed = False
    for case in (expecting,):
        if sys.argv[1:] and case.__name__ not in sys.argv[1:]: continue
        problem = None
        try: case()
        except (AssertionError,KeyError,IndexError,TypeError,OSError,subprocess.SubprocessError) as raised: problem = f'{type(raised).__name__}: {raised}'
        print(f"{case.__name__:9} {'FAIL  '+problem[:300] if problem else 'pass'}",flush=True)
        failed |= bool(problem)
    sys.exit(1 if failed else 0)
