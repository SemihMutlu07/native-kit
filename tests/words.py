"""The words a step is written in, the same on Scene and WebKit.

gone      A condition with not holds once the thing has left, in preview_wait_for and in expect.
unread    A selector the engine cannot read is refused at once, and nothing is sent.
"""
import time

import actions

NOT = {'not':True}


def said(answer): return answer.get('code'), answer.get('outcome')


def gone(call, page):
    for condition, value in [('text','Busy'),('selector','#s')]:
        page('<button id=b>Go</button><p id=s>Busy</p>',"document.getElementById('b').onclick=()=>document.getElementById('s').remove()")
        wait = dict(condition=condition,value=value,timeoutMs=300,**NOT)
        early = call('preview_wait_for',**wait)
        if early.get('code')!='timeout': return f'{value} was there and the wait answered {early}'
        acted = call('preview_act',action='click',locator='#b',expect=wait)
        if acted.get('outcome')!='verified' or call.clicks()!=['click:b']: return f'{condition} answered {acted}'
        if call('preview_wait_for',**wait).get('value') is not True: return f'{value} is gone and the wait does not say so'
        # It is gone already, so its absence would say nothing about a second click.
        again = call('preview_act',action='click',locator='#b',expect=wait)
        if said(again)!=('operation_failed','rejected') or call.clicks()!=['click:b']: return f'{condition} again answered {again}'
    for value, holds in [('about:',False),('nowhere',True)]:
        seen = call('preview_wait_for',condition='url',value=value,timeoutMs=200,**NOT)
        if (seen.get('value') is True)!=holds: return f'not {value} answered {seen}'
    if call('preview_wait_for',condition='selector',value='#b',timeoutMs=200,**{'not':False}).get('value') is not True: return 'not:false changed a condition'
    idle = dict(condition='network_idle',**NOT)
    for bad in [idle,dict(condition='text',value='x',**{'not':'yes'})]:
        for refused in [call('preview_wait_for',**bad),call('preview_act',action='click',locator='#b',expect=bad)]:
            if refused.get('code')!='invalid_arguments': return f'{bad} answered {refused}'
    if call.clicks()!=['click:b']: return f'a refusal reached the page: {call.clicks()}'


def unread(call, page):
    page('<button id=b>Go</button>')
    code = 'invalid_arguments' if call.backend=='scene' else 'javascript'
    odd = ['b[','a:hover',':is('*20000,'a'*60000] if call.backend=='scene' else ['b[']
    for value in odd:
        for negated in [{},NOT]:
            start = time.monotonic()
            wait = call('preview_wait_for',condition='selector',value=value,timeoutMs=2000,**negated)
            if wait.get('code')!=code or time.monotonic()-start>1: return f'{value[:20]} {negated} answered {wait}'
            acted = call('preview_act',action='click',locator='#b',expect=dict(condition='selector',value=value,**negated))
            if said(acted)!=('invalid_arguments','rejected'): return f'expecting {value[:20]} {negated} answered {acted}'
    if call.clicks(): return f'a refusal reached the page: {call.clicks()}'


if __name__=='__main__':
    actions.main(gone,unread)
