"""What a page in a WebKit tab can ask for, and what the caller hears about it.

apart      Tabs share nothing, nor do profiles. A popup shares with the tab that opened it.
"""
import http.server
import io
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import wave

from quiet import BUILD, Session, WIDE, site, watched

HTML = lambda body: (200,{},'<!doctype html>'+body)


def silence():
    data = io.BytesIO()
    with wave.open(data,'wb') as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(8000)
        out.writeframes(bytes(2*8000*30))
    return data.getvalue()


def apart(call, url, pages):
    pages['/'] = HTML('<a id=b href=/child target=_blank>Child</a>')
    pages['/child'] = HTML('Child')
    pages['/kept'] = (200,{'Cache-Control':'max-age=600','Content-Type':'text/plain'},'kept')
    write = '''(async()=>{ document.cookie='mark=1; max-age=600'; localStorage.mark=1; sessionStorage.mark=1;
        await new Promise((r,x)=>{ const o=indexedDB.open('mark'); o.onsuccess=()=>{o.result.close();r()}; o.onerror=x });
        await (await caches.open('mark')).put('/mark',new Response('1')); await fetch('/kept').then(r=>r.text()); return 1 })()'''
    read = '''(async()=>({cookie:document.cookie,local:localStorage.mark??null,session:sessionStorage.mark??null,
        database:(await indexedDB.databases()).map(d=>d.name),cache:await caches.keys()}))()'''
    empty = dict(cookie='',local=None,session=None,database=[],cache=[])
    full = dict(cookie='mark=1',local='1',session='1',database=['mark'],cache=['mark'])
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    call.profiles += [one,two]
    def fetched(tab):
        """How often the server is asked when this tab fetches what another may have cached."""
        before = len(call.seen)
        call.value('fetch("/kept").then(r=>r.text())',tabId=tab)
        return [path for path,_ in call.seen[before:]].count('/kept')
    for first, others in [(dict(tabId='a',popups=True),[dict(tabId='b'),dict(tabId='p',profile=one)]),
                          (dict(tabId='c',profile=one),[dict(tabId='d'),dict(tabId='e',profile=two)])]:
        for options in [first,*others]: call.ok('preview_open',url=url+'/',**options)
        call.value(write,tabId=first['tabId'])
        assert call.value(read,tabId=first['tabId'])==full
        for options in others:
            assert call.value(read,tabId=options['tabId'])==empty, (first,options)
            assert fetched(options['tabId'])==1, 'the HTTP cache is shared'
        if first.get('popups'):
            call.act('click',tabId='a')
            deadline = time.monotonic()+5
            while not (opened := call.events('popup.opened',tabId='a')) and time.monotonic()<deadline: time.sleep(.03)
            child = call.value(read,tabId=opened[0]['tabId'])
            assert dict(child,session=None)==dict(full,session=None), child
            call.ok('preview_close',tabId=opened[0]['tabId'])
        for options in [first,*others]: call.ok('preview_close',tabId=options['tabId'])


def main():
    wanted, failed, profiles = sys.argv[1:], False, []
    for case in (apart,):
        if wanted and case.__name__ not in wanted: continue
        pages = {}
        with tempfile.TemporaryDirectory() as directory, site(pages) as (url,seen):
            try:
                with Session() as call:
                    call.profiles, call.seen = profiles, seen
                    case(call,url,pages,*([seen,Path(directory)] if case is password else []))
                print(f'{case.__name__:9} pass')
            except (AssertionError,KeyError,TypeError,ValueError) as problem:
                failed = True
                print(f'{case.__name__:9} FAIL  line {traceback.extract_tb(problem.__traceback__)[1].lineno}, {type(problem).__name__}: {str(problem)[:600]}')
    # The profiles made here, and only those.
    for profile in profiles:
        shutil.rmtree(Path.home()/'Library/WebKit/dormer/WebsiteDataStore'/profile.upper(),ignore_errors=True)
        shutil.rmtree(Path.home()/'Library/WebKit/dormer/WebsiteDataStore'/profile,ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__=='__main__':
    main()
