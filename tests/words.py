"""The words a step is written in, the same on Scene and WebKit.

unread    A selector the engine cannot read is refused at once, and nothing is sent.
"""
import time

import actions


def said(answer): return answer.get('code'), answer.get('outcome')


def unread(call, page):
    page('<button id=b>Go</button>')
    code = 'invalid_arguments' if call.backend=='scene' else 'javascript'
    odd = ['b[','a:hover',':is('*20000,'a'*60000] if call.backend=='scene' else ['b[']
    for value in odd:
        start = time.monotonic()
        wait = call('preview_wait_for',condition='selector',value=value,timeoutMs=2000)
        if wait.get('code')!=code or time.monotonic()-start>1: return f'{value[:20]} answered {wait}'
        acted = call('preview_act',action='click',locator='#b',expect=dict(condition='selector',value=value))
        if said(acted)!=('invalid_arguments','rejected'): return f'expecting {value[:20]} answered {acted}'
    if call.clicks(): return f'a refusal reached the page: {call.clicks()}'


if __name__=='__main__':
    actions.main(unread)
