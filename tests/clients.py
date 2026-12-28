"""Hold the Node and Python clients of a built package to the same contract. Usage: clients.py PACKAGE [CASE...]

errors    One DormerError with tool, code, message and result, whether the tool, the host or the client failed.
cancel    A call can be called off. The host's answer reaches the caller, and what cannot be stopped completes.
close     Closing answers every open call at once and ends the child, however stuck it is, cleanup first.
profiles  A tab handle adds its id to the tools that take one.
tools     Both list the catalog.
types     Every answer has the keys its TypeScript type names, no others, and every optional key turns up somewhere.
"""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

DARWIN = sys.platform == 'darwin'
PACKAGE = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(PACKAGE / 'python'))
from dormer import DormerError, Session, Tab

# A host that goes wrong in the way its file name says.
HOST = """#!%s
import json, os, signal, sys, time
mode = os.path.basename(sys.argv[0])
if sys.argv[1] == 'list': sys.exit(1)
def say(ident, **result): print(json.dumps(dict(v=2, id=ident, result=result), ensure_ascii=False), flush=True)
if mode == 'gone': sys.exit(3)
if mode in ('deaf', 'stopped'): signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == 'stopped': os.kill(os.getpid(), signal.SIGSTOP)
cancels = 0
for line in sys.stdin.buffer:
    request = json.loads(line)
    ident = request.get('id')
    if 'cancel' in request: cancels += 1
    elif mode == 'garbage': print('garbage', flush=True)
    elif mode == 'flat': print('[]', flush=True)
    elif mode == 'half': print('{"v":2,"id":1,"res', end='', flush=True); sys.exit()
    elif mode == 'exits': sys.exit(3)
    elif mode == 'killed': os.kill(os.getpid(), signal.SIGKILL)
    elif mode == 'unknown': say(999)
    elif mode == 'empty': print(json.dumps(dict(v=2, id=ident)), flush=True)
    elif mode == 'twice': say(ident, value=1); say(ident, value=2)
    elif mode == 'huge': say(ident, value='x' * (64 << 20))
    elif mode == 'refuses': say(ident, error='No', code='big', detail='x' * (8 << 20))
    elif mode == 'separator': say(ident, value='a\\u2028b\\u2029c')
    elif mode == 'ignores': time.sleep(.5); say(ident, value='done')
    elif mode == 'counts': say(ident, value=cancels)
while mode in ('deaf', 'naps'): time.sleep(1)
""" % sys.executable
MODES = ['gone', 'garbage', 'flat', 'half', 'exits', 'killed', 'unknown', 'empty', 'twice', 'huge', 'refuses', 'separator']
STUCK = ['silent', 'naps', 'deaf', 'stopped']

NODE = """
import {call, DormerError, Session} from './lib/index.mjs';
const [hosts] = process.argv.slice(1);
const brief = value => typeof value === 'string' && value.length > 99 ? value.length : value;
const told = work => work.then(
  ({value}) => ['ok', brief(value)],
  error => {
    if (!(error instanceof DormerError && error instanceof Error && error.name === 'DormerError')) throw error;
    return [error.code, error.tool, error.message, error.result === undefined ? null : brief(error.result.detail) ?? error.result.outcome ?? null];
  });
const sleep = ms => new Promise(done => setTimeout(done, ms));
const say = value => console.log(JSON.stringify(value));
"""


def node(script, *args):
    return json.loads(subprocess.check_output(['node', '--input-type=module', '-e', NODE + script, *map(str, args)],
                                              cwd=PACKAGE, text=True, timeout=60))


def brief(value):
    return len(value) if isinstance(value, str) and len(value) > 99 else value


def told(work):
    try:
        return ['ok', brief(work().get('value'))]
    except DormerError as error:
        result = error.result
        return [error.code, error.tool, error.message, result and (brief(result.get('detail')) or result.get('outcome'))]


def together(works):
    """Run each on a thread of its own and return the results in order."""
    results = [None] * len(works)
    def run(at): results[at] = works[at]()
    threads = [threading.Thread(target=run, args=(at,)) for at in range(len(works))]
    for thread in threads: thread.start()
    for thread in threads: thread.join(60)
    assert not any(thread.is_alive() for thread in threads), 'a call never returned'
    return results


def errors(hosts):
    def python(mode):
        with Session(hosts / mode) as kit:
            return [told(lambda: kit.call('first')), told(lambda: kit.call('second'))]
    seen = {'python': {mode: python(mode) for mode in MODES}, 'node': node("""
      const seen = {};
      for (const mode of process.argv[2].split(',')) {
        const kit = new Session(`${hosts}/${mode}`);
        seen[mode] = [await told(kit.call('first')), await told(kit.call('second'))];
        await kit.close();
      }
      say(seen);
    """, hosts, ','.join(MODES))}
    for client, modes in seen.items():
        for mode, (first, second) in modes.items():
            what = (client, mode, first, second)
            if mode == 'twice':
                # The answer is good. The one after it belongs to nothing, so the session is over.
                assert first == ['ok', 1] and second[0] in ('client', 'ok'), what
            elif mode == 'huge':
                assert first == second == ['ok', 64 << 20], what
            elif mode == 'separator':
                assert first == second == ['ok', 'a\u2028b\u2029c'], what
            elif mode == 'refuses':
                assert first == ['big', 'first', 'No', 8 << 20], what
            else:
                assert first[:2] == ['client', 'first'] and second[:2] == ['client', 'second'], what
                assert first[2] and first[3] is None, what
    # What the client itself refuses.
    with Session(hosts / 'silent') as kit:
        loop = []
        loop.append(loop)
        for value in (object(), float('nan'), loop, '\ud800'):
            assert told(lambda: kit.call('odd', value=value))[:2] == ['client', 'odd'], value
        assert told(lambda: kit.call('big', value='x' * (1 << 20))) == ['client', 'big', 'Request exceeds 1 MiB', None]
        crowd = [kit.start('wait') for _ in range(32)]
        full = told(lambda: kit.call('more'))
        kit.close()
        assert full == ['client', 'more', 'Session has 32 calls in flight', None], full
        assert {tuple(told(call.result)) for call in crowd} == {('client', 'wait', 'Session is closed', None)}
        assert told(lambda: kit.call('late')) == ['client', 'late', 'Session is closed', None]
    seen = node("""
      const kit = new Session(`${hosts}/silent`);
      const loop = {};
      loop.loop = loop;
      const odd = [await told(kit.call('odd', loop)), await told(kit.call('odd', {value: 1n}))];
      const big = await told(kit.call('big', {value: 'x'.repeat(1 << 20)}));
      const crowd = Promise.all(Array.from({length: 32}, () => told(kit.call('wait'))));
      const full = await told(kit.call('more'));
      await kit.close();
      const missing = new Session(`${hosts}/missing`);
      const absent = await told(missing.call('absent'));
      await missing.close();
      say({odd, big, full, crowd: await crowd, late: await told(kit.call('late')), absent});
    """, hosts)
    assert all(odd[:2] == ['client', 'odd'] for odd in seen['odd']), seen['odd']
    assert seen['big'] == ['client', 'big', 'Request exceeds 1 MiB', None], seen['big']
    assert seen['full'] == full, seen['full']
    assert seen['crowd'] == [['client', 'wait', 'Session is closed', None]] * 32, seen['crowd']
    assert seen['late'] == ['client', 'late', 'Session is closed', None], seen['late']
    assert seen['absent'][:2] == ['client', 'absent'], seen['absent']
    # The host answers odd names, and the direct binding throws the same error.
    seen = node("""
      const kit = new Session();
      const names = [];
      for (const name of [undefined, 7, null, '', 'no_such_tool', 'a"b']) names.push(await told(kit.call(name)));
      names.push(await told(kit.call('preview_status', null)), await told(kit.call('preview_status', ['x'])));
      await kit.close();
      const direct = [await told((async () => call('no_such_tool'))()), await told((async () => call('preview_status', 1n))())];
      say({names, direct});
    """)
    assert all(name[0] == 'invalid_arguments' for name in seen['names']), seen['names']
    assert seen['direct'][0][:2] == ['invalid_arguments', 'no_such_tool'], seen['direct']
    assert seen['direct'][1][:2] == ['client', 'preview_status'], seen['direct']


BUTTON = "(()=>{document.body.innerHTML='<button id=a>Go</button>'})()"
# WebKit fails a promise that nothing can settle once it collects it, so this one has a timer.
NEVER = 'new Promise(done => setTimeout(done, 60000))'
WAITING = {'action': 'click', 'locator': '#a', 'expect': {'condition': 'text', 'value': 'never'}}


def cancel(hosts):
    # Linux reads a cancel and does nothing with it, so the call goes on to its answer.
    with Session(hosts / 'ignores') as kit:
        call = kit.start('slow')
        assert call.cancel() and call.cancel()
        assert told(call.result) == ['ok', 'done']
        assert call.cancel() is False, 'there was nothing left to call off'
    with Session(hosts / 'counts') as kit:
        for _ in range(3): kit.start('one').result()
        assert kit.call('none')['value'] == 0
    seen = node("""
      const slow = new Session(`${hosts}/ignores`), counts = new Session(`${hosts}/counts`);
      const stop = new AbortController();
      const slowly = told(slow.call('slow', {}, {signal: stop.signal}));
      stop.abort();
      const ignored = await slowly;
      const aborted = [await told(counts.call('none', {}, {signal: AbortSignal.abort()})),
        await told(counts.call('none', {}, {signal: stop.signal}))];
      const after = new AbortController();
      const answered = await told(counts.call('one', {}, {signal: after.signal}));
      after.abort();
      const cancels = await told(counts.call('count'));
      await slow.close();
      await counts.close();
      say({ignored, aborted, answered, cancels});
    """, hosts)
    assert seen['ignored'] == ['ok', 'done'], seen
    assert seen['aborted'] == [['cancelled', 'none', 'Cancelled', None]] * 2, seen
    assert seen['answered'] == seen['cancels'] == ['ok', 0], seen
    if not DARWIN: return
    with Session() as kit, kit.open('about:blank') as tab:
        tab.evaluate(BUTTON)
        def off(tool, **arguments):
            call = kit.start(tool, tabId=tab.id, **arguments)
            threading.Timer(.6, call.cancel).start()
            start = time.monotonic()
            answer = told(call.result)
            assert time.monotonic() - start < 5, answer
            return answer
        assert off('preview_evaluate', expression=NEVER)[0] == 'cancelled'
        assert off('preview_act', **WAITING) == ['cancelled', 'preview_act', 'Cancelled', 'dispatched']
        first = kit.start('preview_evaluate', tabId=tab.id, expression=NEVER)
        queued = kit.start('preview_act', tabId=tab.id, **WAITING)
        queued.cancel()
        assert told(queued.result) == ['cancelled', 'preview_act', 'Cancelled', 'cancelled']
        first.cancel()
        assert told(first.result)[0] == 'cancelled'
        # One tab waits while another answers, and every thread gets its own answer.
        waiting = kit.start('preview_evaluate', tabId=tab.id, expression=NEVER)
        with kit.open('about:blank') as other:
            values = together([lambda n=n: other.evaluate(str(n)) for n in range(31)])
        assert values == list(range(31)), values
        # An interrupted wait calls its request off and leaves the session usable.
        def interrupt(*_): raise KeyboardInterrupt
        before = signal.signal(signal.SIGALRM, interrupt)
        signal.setitimer(signal.ITIMER_REAL, .3)
        try:
            waiting.cancel()
            tab.evaluate(NEVER)
        except KeyboardInterrupt:
            pass
        else:
            raise AssertionError('Not interrupted')
        finally:
            signal.signal(signal.SIGALRM, before)
        assert tab.evaluate('6 * 7') == 42
    seen = node("""
      const [button, expression, act] = process.argv.slice(1), kit = new Session();
      await kit.call('preview_open', {url: 'about:blank'});
      await kit.call('preview_evaluate', {expression: button});
      const off = (name, args, after = 600) => told(kit.call(name, args, {signal: AbortSignal.timeout(after)}));
      const never = {expression}, waiting = JSON.parse(act);
      const alone = [await off('preview_evaluate', never), await off('preview_act', waiting)];
      const both = await Promise.all([off('preview_evaluate', never), off('preview_act', waiting, 100)]);
      const after = await told(kit.call('preview_evaluate', {expression: '6 * 7'}));
      await kit.close();
      say({alone, both, after});
    """, BUTTON, NEVER, json.dumps(WAITING))
    assert [answer[0] for answer in seen['alone'] + seen['both']] == ['cancelled'] * 4, seen
    assert seen['alone'][1] == ['cancelled', 'preview_act', 'Cancelled', 'dispatched'], seen
    assert seen['both'][1][3] == 'cancelled' and seen['after'] == ['ok', 42], seen


def close(hosts):
    # The clients wait 5 seconds after the end of input and 5 more after SIGTERM.
    limits = dict(silent=(0, 4), naps=(5, 9), deaf=(10, 14), stopped=(10, 14))
    def python(mode):
        kit = Session(hosts / mode)
        # A write to a stopped host blocks once the pipe is full. That must not hold up the close.
        big = 'x' * 500000 if mode == 'stopped' else ''
        calls = [threading.Thread(target=lambda: answers.append((told(lambda: kit.call('wait', value=big)), time.monotonic())))
                 for _ in range(4)]
        answers = []
        for thread in calls: thread.start()
        time.sleep(.3)
        start = time.monotonic()
        together([kit.close, kit.close])
        took = time.monotonic() - start
        kit.close()
        for thread in calls: thread.join(5)
        assert len(answers) == 4 and all(answer[0] == 'client' for answer, _ in answers), (mode, answers)
        assert big or max(at for _, at in answers) - start < 3, f'{mode} held a call'
        return took
    both = {'python': dict(zip(STUCK, together([lambda mode=mode: python(mode) for mode in STUCK]))), 'node': node("""
      say(Object.fromEntries(await Promise.all(process.argv[2].split(',').map(async mode => {
        const kit = new Session(`${hosts}/${mode}`);
        const value = mode === 'stopped' ? 'x'.repeat(500000) : '';
        const calls = Array.from({length: 4}, () => told(kit.call('wait', {value})));
        await sleep(300);
        const start = performance.now();
        const closing = [kit.close(), kit.close()];
        const answers = await Promise.all(calls);
        if (performance.now() - start > 3000 || answers.some(([code]) => code !== 'client')) throw Error(`${mode} held a call`);
        await Promise.all(closing);
        const took = (performance.now() - start) / 1000;
        await kit.close();
        return [mode, took];
      }))));
    """, hosts, ','.join(STUCK))}
    for client, modes in both.items():
        for mode, took in modes.items():
            low, high = limits[mode]
            assert low <= took < high, f'{client}: {mode} took {took:.1f} s'
    if not DARWIN: return
    # A page that spins keeps its call open. The host still removes the upload it staged.
    root = hosts / 'root'
    root.mkdir()
    (root / 'index.html').write_text('<!doctype html><input type=file id=f>')
    opening = dict(url='kit://app/index.html', root=str(root), uploadRoot=str(root))
    def staged(name): return list(Path(os.confstr(65537)).glob('*/' + name))
    def upload():
        name = uuid.uuid4().hex + '.txt'
        (root / name).write_text('private')
        return name, dict(action='upload_file', locator='#f', path=name)
    spin = '(()=>{for(;;);})()'
    name, act = upload()
    kit = Session()
    tab = kit.open(**opening)
    tab.call('preview_act', **act)
    assert staged(name), 'nothing to clean up'
    spinning = kit.start('preview_evaluate', tabId=tab.id, expression=spin, timeoutMs=60000)
    time.sleep(.3)
    start = time.monotonic()
    kit.close()
    took = time.monotonic() - start
    assert told(spinning.result)[0] == 'client' and 4.9 < took < 13, took
    assert not staged(name), 'Python left a staged upload'
    name, act = upload()
    took = node("""
      const [opening, act, expression] = process.argv.slice(1).map(text => JSON.parse(text));
      const kit = new Session();
      await kit.call('preview_open', opening);
      await kit.call('preview_act', act);
      const spinning = told(kit.call('preview_evaluate', {expression, timeoutMs: 60000}));
      await sleep(300);
      const start = performance.now();
      await kit.close();
      if ((await spinning)[0] !== 'client') throw Error('spinning');
      say((performance.now() - start) / 1000);
    """, *map(json.dumps, (opening, act, spin)))
    assert 4.9 < took < 13, took
    assert not staged(name), 'Node left a staged upload'


def profiles(hosts):
    class Sent:
        def call(self, tool, **arguments): return arguments
    accepted = 0
    for tool in json.loads((PACKAGE / 'tools.json').read_text()):
        try: arguments = Tab(Sent(), 'mine').call(tool['name'])
        except DormerError: continue
        accepted += 1
        assert arguments == ({'tabId': 'mine'} if 'tabId' in tool['inputSchema']['properties'] else {}), tool['name']
    assert accepted > 15, accepted
    if not DARWIN: return
    with Session() as kit, kit.open('about:blank') as tab:
        assert isinstance(tab.call('preview_profiles')['profiles'], list)


def tools(hosts):
    catalog = json.loads((PACKAGE / 'tools.json').read_text())
    with Session() as kit:
        assert kit.tools() == catalog
        # The session answers the catalog too, as a list, and goes on afterwards.
        assert kit.call('list') == catalog and kit.call('preview_profiles' if DARWIN else 'list')
    with Session(hosts / 'garbage') as kit:
        answer = told(lambda: dict(value=kit.tools()))
        assert answer[:2] == ['client', 'list'], answer
    seen = node("""
      const kit = new Session(), bad = new Session(`${hosts}/garbage`);
      say([await kit.tools(), await told(bad.tools()), await kit.call('list')]);
      await kit.close();
      await bad.close();
    """, hosts)
    assert seen[0] == catalog == seen[2] and seen[1][:2] == ['client', 'list'], seen[1]


class Types:
    """Reads the part of TypeScript that sdk/package.py writes for results, and checks JSON against it."""

    def __init__(self, text):
        text = re.sub(r'/\*.*?\*/|//[^\n]*', '', text, flags=re.S)
        self.answers = {}
        for tool, answer in re.findall(r"^export function call\(name: '(\w+)', .*\): (.*);$", text, re.M):
            self.answers.setdefault(tool, []).append(answer)
        self.named = {name: (base, body) for name, base, body in
                      re.findall(r'^export (?:interface|type) (\w+)(?: extends (\w+))? ?=?(.*?)(?=^export|\Z)', text, re.M | re.S)}
        self.optional, self.seen = set(), set()

    def read(self, text, owner):
        self.tokens, self.owner = re.findall(r'"[^"]*"|\w+|[^\w\s]', text), owner
        return self.union()

    def take(self, token=None):
        assert token is None or self.tokens[0] == token, (token, self.tokens[:9])
        return self.tokens.pop(0)

    def skip(self, token):
        return self.tokens[:1] == [token] and self.take()

    def union(self):
        self.skip('|')
        parts = [self.both()]
        while self.skip('|'): parts.append(self.both())
        return ('union', parts) if len(parts) > 1 else parts[0]

    def both(self):
        parts = [self.item()]
        while self.skip('&'): parts.append(self.item())
        return ('both', parts) if len(parts) > 1 else parts[0]

    def item(self):
        token = self.take()
        if token == '{':
            fields, outer = {}, self.owner
            while not self.skip('}'):
                name = self.take()
                optional = bool(self.skip('?'))
                self.take(':')
                self.owner = f'{outer}.{name}'
                fields[name] = optional, self.union(), self.owner
                self.skip(';')
            self.owner, kind = outer, ('object', fields)
        elif token == '(':
            kind = self.union()
            self.take(')')
        elif token == '[':
            kind = 'tuple', [self.union()]
            while self.skip(','): kind[1].append(self.union())
            self.take(']')
        elif self.skip('<'):
            kind = token, [self.union()]
            while self.skip(','): kind[1].append(self.union())
            self.take('>')
        else: kind = 'word', token
        while self.tokens[:2] == ['[', ']']:
            self.tokens = self.tokens[2:]
            kind = 'Array', [kind]
        return kind

    def lookup(self, name):
        base, body = self.named[name]
        kind = self.read(body, name)
        return ('both', [self.lookup(base), kind]) if base else kind

    def shapes(self, kind):
        """The objects a type allows, each as its fields."""
        name, parts = kind
        if name == 'object': return [parts]
        if name == 'word': return self.shapes(self.lookup(parts))
        if name == 'union': return [shape for part in parts for shape in self.shapes(part)]
        if name == 'Partial': return [{key: (True, *rest) for key, (_, *rest) in shape.items()} for shape in self.shapes(parts[0])]
        assert name == 'both', kind
        found = [{}]
        for part in parts: found = [{**one, **two} for one in found for two in self.shapes(part)]
        return found

    def wrong(self, kind, value, at):
        """What keeps the value from being of the type, or None."""
        name, parts = kind
        if name == 'word':
            if parts in self.named: return self.wrong(self.lookup(parts), value, at)
            fits = {'string': isinstance(value, str), 'boolean': isinstance(value, bool), 'null': value is None, 'true': value is True,
                    'number': isinstance(value, (int, float)) and not isinstance(value, bool), 'unknown': True, 'never': False}
            return None if fits.get(parts, json.dumps(value) == parts) else f'{at} is {str(value)[:80]!r} and not {parts}'
        if name == 'Record': return None if isinstance(value, dict) else f'{at} is no object'
        if name in ('Array', 'tuple'):
            if not isinstance(value, list) or name == 'tuple' and len(value) != len(parts): return f'{at} is not that list'
            problems = (self.wrong(parts[n if name == 'tuple' else 0], item, f'{at}[{n}]') for n, item in enumerate(value))
            return next(filter(None, problems), None)
        if name == 'union' and not isinstance(value, dict):
            problems = [self.wrong(part, value, at) for part in parts]
            return None if None in problems else ' or '.join(problems)
        problems = []
        for shape in self.shapes(kind) if isinstance(value, dict) else []:
            self.optional |= {owner for optional, field, owner in shape.values() if optional and field != ('word', 'never')}
            problem = next((f'{at}.{key} is undeclared' for key in value if key not in shape), None) or next(
                (f'{at}.{key} is missing' for key, (optional, *_) in shape.items() if not optional and key not in value), None) or next(
                filter(None, (self.wrong(shape[key][1], item, f'{at}.{key}') for key, item in value.items())), None)
            if not problem:
                self.seen |= {shape[key][2] for key in value}
                return None
            problems.append(problem)
        return ' or '.join(problems) or f'{at} is {str(value)[:80]!r} and no object'


PAGE = """(()=>{document.title='Page';document.head.insertAdjacentHTML('beforeend','<style>#a{color:#333}#list{height:40px;overflow:auto}</style>');
document.body.innerHTML='<h1>Hello there</h1><label>Name <input id=i></label><button id=a aria-pressed=mixed aria-expanded=false>Go</button>'
+'<input type=checkbox id=c checked><p role=option aria-selected=true>One</p><div id=list><p style="height:200px">Tall</p><button id=low>Low</button></div>';
console.log('hello')})()"""


def types(hosts):
    kinds = Types((PACKAGE / 'lib/index.d.mts').read_text())
    def hold(name, value, answer=0):
        problem = kinds.wrong(kinds.read(kinds.answers[name][answer] if name in kinds.answers else name, name), value, name)
        assert not problem, problem
        return value
    def failed(tab, **arguments):
        try: tab.call('preview_act', **arguments)
        except DormerError as error: return hold('ActError', error.result)
        raise AssertionError(f'{arguments} did not fail')
    def walk(kit, count, **options):
        with kit.open('about:blank', **options) as tab:
            ask = lambda name, answer=0, **arguments: hold(name, tab.call(name, **arguments), answer)
            wk = options.get('backend', 'wk') == 'wk'
            hold('preview_open', tab.call('preview_status'))
            for name, arguments in [('preview_navigate', dict(url='about:blank')), ('preview_resize', dict(width=640, height=400)),
                                    ('preview_reload', {}), ('preview_status', {}), ('preview_evaluate', dict(expression=PAGE))]: ask(name, **arguments)
            for value in ('null', '[1]', '"a"', '({a: 1})'): ask('preview_evaluate', expression=value)
            ask('preview_wait_for', condition='selector', value='#a')
            click = dict(action='click', locator='#a')
            # Linux sends this click as native input, which answers there without an outcome.
            assert ask('preview_act', **click).get('outcome', DARWIN or 'dispatched') == 'dispatched'
            ask('preview_act', action='type', locator='#i', text='x')
            ask('preview_act', action='scroll', deltaY=1)
            gone = dict(condition='text', value='never', timeoutMs=200)
            if DARWIN: assert failed(tab, action='click', locator='#low', expect=gone)['outcome'] == 'timeout'
            ask('preview_act', action='scroll', locator='#low')
            if wk: ask('preview_act', **click, native=True)
            failed(tab, action='click', locator='#none', timeoutMs=200)
            for number, (name, arguments) in enumerate([('preview_capture', {}), ('preview_snapshot', {}), ('preview_snapshot', dict(marks=True)),
                                                        ('preview_snapshot', dict(includeImage=True))]):
                ask(name, **arguments)
                # The Scene worker writes no files.
                if 'DORMER_SCENE_WORKER' not in os.environ: ask(name, **arguments, output=str(hosts / f'{count}-{number}.png'))
            if not DARWIN: return
            tab.evaluate("document.getElementById('a').addEventListener('click',()=>{document.title='Clicked';document.body.appendChild(document.createElement('hr'))})&&0")
            assert ask('preview_act', **click, expect=dict(condition='selector', value='hr'))['outcome'] == 'verified'
            ask('scene_query', 2)
            ask('scene_query', 2, within='#list')
            old = ask('scene_query', 1, compact=True)
            tab.evaluate("(()=>{document.getElementById('a').textContent='Went';document.querySelector('hr').remove();document.body.appendChild(document.createElement('h2')).textContent='New'})()")
            new = ask('scene_query', 0, sinceSceneId=old['sceneId'])
            assert new['added'] and new['changed'] and new['removed'], new
            if options.get('clock') == 'manual' and 'DORMER_SCENE_WORKER' not in os.environ:
                tab.call('tab_fork', newTabId='fork')
                hold('preview_status', kit.call('preview_status', tabId='fork'))
                kit.call('preview_close', tabId='fork')
    with Session() as kit:
        walk(kit, 'wk', offscreen=True)
        if DARWIN:
            walk(kit, 'live', backend='scene')
            walk(kit, 'manual', backend='scene', clock='manual', network=[dict(url='https://example.test/', delayMs=50)])
    if not DARWIN: return
    os.environ['DORMER_SCENE_WORKER'] = str(PACKAGE / 'bin/dormer-worker')
    try:
        with Session() as kit: walk(kit, 'worker', backend='scene', clock='manual')
    finally: del os.environ['DORMER_SCENE_WORKER']
    assert kinds.optional == kinds.seen & kinds.optional, f'declared and never answered: {sorted(kinds.optional - kinds.seen)}'


def main():
    with tempfile.TemporaryDirectory(prefix='dormer clients ') as directory:
        hosts = Path(directory).resolve()
        for mode in [*MODES, *STUCK, 'ignores', 'counts']:
            (hosts / mode).write_text(HOST)
            (hosts / mode).chmod(0o755)
        for case in (errors, cancel, close, profiles, tools, types):
            if sys.argv[2:] and case.__name__ not in sys.argv[2:]: continue
            case(hosts)
            # No child of either client is left, not even as a zombie.
            try: raise AssertionError(f'{case.__name__} left a child: {os.waitpid(-1, os.WNOHANG)}')
            except ChildProcessError: pass
            alive = [line for line in subprocess.check_output(['ps', '-A', '-o', 'pid,stat,command'], text=True).splitlines()
                     if directory in line or str(PACKAGE / 'bin') in line]
            assert not alive, (case.__name__, alive)
            print(f'{case.__name__:8} pass', flush=True)


if __name__ == '__main__':
    main()
