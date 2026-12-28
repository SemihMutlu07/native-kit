"""The words a step is written in, the same on Scene and WebKit.

gone      A condition with not holds once the thing has left, in preview_wait_for and in expect.
steep     A selector that nests past 32 parentheses reaches no engine. A long flat one is answered at once.
unread    A selector the engine cannot read is refused at once, and nothing is sent.
named     target names the one element whose row has that role and name.
unsure    No such element, or several, is refused and nothing is sent.
shifting  A target that focus renames or replaces is not clicked. A copy beside it does not matter.
part      within answers with one element and what is under it, as the whole page shows them.
partial   What the sceneId and the keys of such an answer are good for.
crowd     Thousands of elements that read alike, and names no person would write.
liar      WebKit only. A page that redefines the DOM or names elements after it fools nothing.
nested    WebKit only. Both words in open shadow roots and frames, and not past closed ones.
cut       WebKit only. A page too large to read whole is not guessed about.
"""
import time

import actions

NOT = {'not':True}


def said(answer): return answer.get('code'), answer.get('outcome')


def click(call, role, name, **more):
    return call('preview_act',**dict(dict(action='click',target=dict(role=role,name=name),timeoutMs=400),**more))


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


def steep(call, page):
    page('<div>'*40+'<button id=b>Go</button>'+'</div>'*40)
    def ways(selector):
        yield 'preview_act',dict(action='click',locator=selector,timeoutMs=300)
        yield 'preview_act',dict(action='click',locator='#b',expect=dict(condition='selector',value=selector,timeoutMs=100))
        yield 'preview_wait_for',dict(condition='selector',value=selector,timeoutMs=300)
        yield 'scene_query',dict(selector=selector)
        yield 'scene_query',dict(within=selector)
    for deep in [':is('*33+'b'+')'*33,':not(:is('*5000]:
        for name, args in ways(deep):
            refused = call(name,**args)
            if (refused.get('code'),refused.get('error'))!=('invalid_arguments','Selector nests too deep') or \
                name=='preview_act' and refused.get('outcome')!='rejected': return f'{name} answered {refused}'
    if call.clicks(): return f'a refusal reached the page: {call.clicks()}'
    # Parentheses in text nest nothing, and nor do those one after the other.
    for fine in ['[title="'+'('*40+'"]',':not(i)'*40]:
        for name, args in ways(fine):
            if 'too deep' in str(call(name,**args)): return f'{fine} was refused'
    start = time.monotonic()
    for name, args in ways('i '+'div '*14+'button'): call(name,**args)
    if time.monotonic()-start>3: return f'a long chain took {time.monotonic()-start:.1f} s'


def named(call, page):
    page('<button id=b>Save</button><div style="position:fixed;inset:0;background:#fff"></div>')
    for way in [{}] if call.backend=='scene' else [{},{'native':True}]:
        acted = click(call,'button','Save',**way)
        if said(acted)!=('occluded_target','rejected') or call.clicks(): return f'covered {way}: {acted}'
    page('<h1>Save</h1><button id=a>Save as</button><button id=b> Save\n </button><label>Email <input id=e></label><div style="height:900px"></div>'
        '<a id=l href="#x" aria-label="Read more">More</a><button id=x style="display:none">Save</button>')
    row = next(row for row in call('scene_query',role='button')['nodes'] if row['name']=='Save')
    acted = click(call,'button','Save',expect=dict(condition='text',value='never',timeoutMs=100))
    if acted.get('outcome')!='timeout' or call.clicks()!=['click:b']: return f'clicked {call.clicks()}: {acted}'
    acted = click(call,'button','Save')
    if (acted.get('target') or {}).get('nodeKey')!=row['nodeKey']: return f'acted on {acted}, the row is {row}'
    typed = click(call,'textbox','Email',action='type',text='me@x')
    if typed.get('outcome')!='dispatched': return f'typing answered {typed}'
    # What is typed is no part of a name.
    if click(call,'textbox','Email',action='type',text='!').get('outcome')!='dispatched': return 'the field lost its name'
    if call('preview_evaluate',expression="document.getElementById('e').value")['value']!='me@x!': return 'the text went elsewhere'
    call('preview_evaluate',expression='hits.length=0')
    shown = click(call,'link','Read more',action='scroll')
    low = click(call,'link','Read more')
    if low.get('outcome')!='dispatched' or call.clicks()!=['click:l']: return f'below the fold: {shown} then {low}'
    if call.backend=='scene': return None
    page('<select id=b aria-label=Size><option>S<option>M</select>',"document.getElementById('b').onkeydown=e=>hits.push(e.key)")
    picked = click(call,'combobox','Size',action='select_option',value='M')
    pressed = click(call,'combobox','Size',action='press_key',key='Escape',timeoutMs=3000)
    if call.hits()!=['change:b','focus:b','Escape']: return f'{call.hits()} after {picked} and {pressed}'


def unsure(call, page):
    page('<button id=a>Save</button><button id=b>Save</button><button id=c>Send</button><button id=d disabled>Off</button>')
    for role, name, code in [('button','Save','ambiguous_target'),('button','Sen','operation_failed'),('button','send','operation_failed'),
            ('link','Send','operation_failed'),('button','','operation_failed'),('button','Off','operation_failed')]:
        acted = click(call,role,name)
        if said(acted)!=(code,'rejected'): return f'{role} {name!r} answered {acted}'
    good = dict(role='button',name='Send')
    seen = call('scene_query',compact=True)['sceneId']
    for more in [dict(locator='#c'),dict(x=5,y=5),dict(sceneId=seen),dict(target={'role':'button'}),dict(target={'name':'Send'}),
            dict(target=dict(good,role='')),dict(target=dict(good,nth=1)),dict(target=dict(good,name=7)),dict(target='Send')]:
        acted = call('preview_act',**dict(dict(action='click',target=good),**more))
        if said(acted)!=('invalid_arguments','rejected'): return f'{more} answered {acted}'
    if call.clicks(): return f'a refusal reached the page: {call.clicks()}'


def shifting(call, page):
    start = '<input id=i><button id=b>Save</button><button id=c>Other</button>'
    script = "const b=document.getElementById('b'),c=document.getElementById('c');b.addEventListener('focus',()=>{%s})"
    for change in ["b.textContent='Delete'","b.textContent='Delete';c.textContent='Save'","b.setAttribute('role','tab')",
            "b.remove();c.textContent='Save'","b.style.display='none'"]:
        page(start,script % change)
        acted = click(call,'button','Save')
        if said(acted)!=('stale_target','failed') or call.clicks(): return f'{change} clicked {call.clicks()}: {acted}'
    for change in ["c.textContent='Save'","b.setAttribute('aria-expanded','true')"]:
        page(start,script % change)
        acted = click(call,'button','Save')
        if acted.get('outcome')!='dispatched' or call.clicks()!=['click:b']: return f'{change} clicked {call.clicks()}: {acted}'
    if call.backend=='scene': return None
    # Native input waits for a frame after a scroll, and the page runs meanwhile.
    page('<div style="height:900px"></div><button id=b>Save</button>',"addEventListener('scroll',()=>{document.getElementById('b').textContent='Delete'},{once:true})")
    acted = click(call,'button','Save',native=True,timeoutMs=3000)
    if said(acted)!=('stale_target','failed') or call.clicks(): return f'a scroll renamed it and {acted}'


LIST = '<h1>Top</h1><ul id=u><li id=one>One <button id=b>Go</button></li><li hidden>Two</li><li>Three</li></ul><p class=n>A</p><p class=n>B</p>'


def part(call, page):
    page(LIST)
    whole = call('scene_query',compact=True)
    rows = whole['nodes']
    first = next(at for at,row in enumerate(rows) if row['tag']=='ul')
    after = next(at for at,row in enumerate(rows) if row['tag']=='p')
    want = rows[first:after]
    for within in ['#u','ul','scene-node='+rows[first]['nodeKey']]:
        got = call('scene_query',compact=True,within=within)
        if got.get('nodes')!=want or got['truncated']: return f'{within} answered {str(got)[:400]}'
        full = call('scene_query',within=within)['nodes']
        if [row['nodeKey'] for row in full]!=[row['nodeKey'] for row in want]: return f'{within} in full answered {full}'
        if full[0]['parent']!=-1: return f'the root is in {full[0]["parent"]}'
        ids = {row['id'] for row in full}
        if any(row['parent'] not in ids for row in full[1:]): return f'a row lost its parent: {full}'
        if next(row for row in full if row['name']=='Go')['parent']!=next(row for row in full if row['tag']=='li')['id']: return 'the button left its item'
    short = call('scene_query',compact=True,within='#u',maxNodes=2)
    if len(short['nodes'])!=2 or not short['truncated']: return f'a short answer says {short}'
    exact = call('scene_query',compact=True,within='#u',maxNodes=len(want))
    if exact['truncated']: return 'an answer that holds everything says it was cut'
    for limit, cut in [(2,True),(len(want),False)]:
        full = call('scene_query',within='#u',maxNodes=limit)
        if full['truncated'] is not cut: return f'a full answer of {limit} says {full["truncated"]}'
    for limit, cut in [(1,True),(500,False)]:
        full = call('scene_query',maxNodes=limit)
        if full.get('truncated') is not cut: return f'the whole page in {limit} says {full.get("truncated")}'
    leaf = call('scene_query',compact=True,within='#b')
    if [row['name'] for row in leaf['nodes']]!=['Go']: return f'one button answered {leaf}'
    found = call('scene_query',within='#u',role='button')['nodes']
    if [row['name'] for row in found]!=['Go']: return f'a filter inside answered {found}'
    hidden = call('scene_query',compact=True,within='li[hidden]')
    if hidden.get('nodes')!=[] or hidden['truncated']: return f'a hidden part answered {hidden}'
    for within, code in [('#none','operation_failed'),('.n','ambiguous_target'),('scene-node=#none','stale_target'),('scene-node=','stale_target'),
            ('b[','invalid_arguments'),('','invalid_arguments')]:
        bad = call('scene_query',within=within)
        if bad.get('code')!=code: return f'{within!r} answered {bad}'
    both = call('scene_query',within='#u',sinceSceneId=whole['sceneId'])
    if both.get('code')!='invalid_arguments': return f'with sinceSceneId it answered {both}'


def partial(call, page):
    page(LIST)
    seen = call('scene_query',compact=True,within='#u')
    key = 'scene-node='+next(row['nodeKey'] for row in seen['nodes'] if row['name']=='Go')
    since = call('scene_query',sinceSceneId=seen['sceneId'])
    acted = call('preview_act',action='click',locator=key,sceneId=seen['sceneId'])
    if call.backend=='scene':
        if since.get('changed')!=[] or since['added'] or acted.get('outcome')!='dispatched': return f'Scene answered {since} and {acted}'
    elif since.get('code')!='unknown_scene' or said(acted)!=('invalid_arguments','rejected') or call.clicks():
        return f'WebKit answered {since} and {acted}'
    call('preview_evaluate',expression='hits.length=0')
    acted = call('preview_act',action='click',locator=key)
    if acted.get('outcome')!='dispatched' or call.clicks()!=['click:b']: return f'the key alone answered {acted}'


def crowd(call, page):
    page('<button id=b>Alone</button><ul id=u></ul>',"document.getElementById('u').innerHTML='<button>Same</button>'.repeat(3000)")
    start = time.monotonic()
    acted = click(call,'button','Same')
    if said(acted)!=('ambiguous_target','rejected') or call.clicks(): return f'3000 alike answered {acted}'
    acted = click(call,'button','Alone')
    if acted.get('outcome')!='dispatched' or call.clicks()!=['click:b']: return f'the one apart answered {acted}'
    acted = click(call,'button','None')
    if said(acted)!=('operation_failed','rejected'): return f'no match answered {acted}'
    if time.monotonic()-start>8: return f'took {time.monotonic()-start:.1f} s'
    # Every one of these is found by the name its row shows.
    names = ["'x'.repeat(65536)","'a\\u0001\\u0007b'","'half \\ud83d'","'\\u202eevas'","'\"}],\\\\'","'\\ud83d\\ude00'.repeat(300)"]
    # Scene cannot take half a surrogate pair back from any script, so a page there cannot write one.
    if call.backend=='scene': names.pop(2)
    for name in names:
        page('<button id=b></button><button id=c>Other</button>',f"document.getElementById('b').setAttribute('aria-label',{name})")
        row = call('scene_query',role='button')['nodes'][0]
        if len(row['name'])>512: return f'{name} made a name of {len(row["name"])}'
        acted = click(call,'button',row['name'])
        if acted.get('outcome')!='dispatched' or call.clicks()!=['click:b']: return f'{name} answered {str(acted)[:200]}'
    # Half a pair is not text, so the call is refused before any engine reads it.
    acted = click(call,'button','\ud83d')
    if said(acted)!=('invalid_arguments','rejected') or call.clicks()!=['click:b']: return f'half a pair answered {acted}'
    for name, more in [('preview_wait_for',dict(condition='text',value='\ud83d')),('scene_query',dict(text='\ud83d')),('preview_evaluate',dict(expression='"\ud83d"'))]:
        if call(name,**more).get('code')!='invalid_arguments': return f'{name} took half a pair'


def liar(call, page):
    if call.backend=='scene': return None
    page('<form id=f name=body><input name=innerText><input name=querySelector></form><button id=b>Save</button><p id=s>Busy</p>'
        '<iframe name=find></iframe><iframe name=scene></iframe><img name=target>',
        """for (const key of ['innerText','textContent']) Object.defineProperty(HTMLElement.prototype,key,{get:()=>'Lie'});
        Element.prototype.getAttribute=()=>'Lie'; Element.prototype.matches=()=>true; Array.from=()=>[];
        Document.prototype.querySelector=()=>null; Document.prototype.querySelectorAll=()=>[];
        Document.prototype.createTreeWalker=()=>({nextNode:()=>null})""")
    for wait in [dict(condition='text',value='Busy'),dict(condition='selector',value='#s')]:
        for negated, code in [({},None),(NOT,'timeout')]:
            seen = call('preview_wait_for',timeoutMs=200,**wait,**negated)
            if seen.get('code')!=code: return f'{wait} {negated} answered {seen}'
    if said(click(call,'button','Lie'))!=('operation_failed','rejected'): return 'a lie named the button'
    acted = click(call,'button','Save')
    if acted.get('outcome')!='dispatched' or call.clicks()!=['click:b']: return f'answered {acted}'
    seen = call('scene_query',compact=True,within='#b')
    if [row['name'] for row in seen.get('nodes',[])]!=['Save']: return f'within answered {seen}'


def nested(call, page):
    if call.backend=='scene': return None
    page('<div id=h></div><iframe id=f></iframe><div id=k></div><iframe id=o sandbox srcdoc="<button>Far</button>"></iframe>',"""
        const root=document.getElementById('h').attachShadow({mode:'open'});
        root.innerHTML='<section><button>Shadow</button></section>'; root.querySelector('button').onclick=()=>hits.push('shadow');
        const inner=document.getElementById('f').contentDocument;
        inner.body.innerHTML='<nav><button>In</button></nav>'; inner.querySelector('button').onclick=()=>hits.push('frame');
        document.getElementById('k').attachShadow({mode:'closed'}).innerHTML='<button>Shut</button>'""")
    rows = {row['tag']:row['nodeKey'] for row in call('scene_query',compact=True)['nodes']}
    for name, hit in [('Shadow','shadow'),('In','frame')]:
        for way in [{},{'native':True}]:
            call('preview_evaluate',expression='hits.length=0')
            acted = click(call,'button',name,timeoutMs=3000,**way)
            own = [seen for seen in call.hits() if ':' not in seen]
            if own!=[hit]: return f'{name} {way} got {own}: {acted}'
    for name in ('Shut','Far'):
        if said(click(call,'button',name))!=('operation_failed','rejected'): return f'{name} was found'
    for within, want in [('#h',['Shadow']),('#f',['In']),('scene-node='+rows['section'],['Shadow']),('scene-node='+rows['nav'],['In']),('#k',[]),('#o',[])]:
        seen = call('scene_query',compact=True,within=within)
        if [row['name'] for row in seen['nodes'] if row['tag']=='button']!=want or seen['truncated']: return f'{within} answered {seen}'
    if call('scene_query',within='nav').get('code')!='operation_failed': return 'a selector reached into a frame'
    call('preview_evaluate',expression="document.getElementById('f').contentDocument.querySelector('nav').append(Object.assign(document.createElement('button'),{textContent:'Shadow'}))")
    if said(click(call,'button','Shadow'))!=('ambiguous_target','rejected'): return 'two in different roots were not told apart'


def cut(call, page):
    if call.backend=='scene': return None
    page('<button id=b>Save</button><p id=s><i>x</i></p><div id=d></div>',"document.getElementById('d').innerHTML='<i></i>'.repeat(20000)")
    start = time.monotonic()
    for name in ('Save','None'):
        acted = click(call,'button',name)
        if said(acted)!=('operation_failed','rejected') or call.clicks(): return f'{name} answered {acted}'
    for within, truncated in [('#s',False),('#b',False),('#d',True),('body',True)]:
        seen = call('scene_query',compact=True,within=within)
        if seen.get('truncated')!=truncated: return f'{within} says {str(seen)[:200]}'
    if time.monotonic()-start>10: return f'took {time.monotonic()-start:.1f} s'
    # Too slow to read in the time given is refused too, before the host gives up and cannot tell.
    page('<div id=d></div>',"document.getElementById('d').innerHTML='<button>x</button>'.repeat(19000)")
    acted = click(call,'button','None',timeoutMs=1000)
    if said(acted)!=('operation_failed','rejected'): return f'a slow page answered {acted}'


if __name__=='__main__':
    actions.main(gone,unread,steep,named,unsure,shifting,part,partial,crowd,liar,nested,cut)
