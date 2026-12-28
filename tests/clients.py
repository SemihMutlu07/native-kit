"""Hold the Node and Python clients of a built package to the same contract. Usage: clients.py PACKAGE [CASE...]

errors    One DormerError with tool, code, message and result, whether the tool, the host or the client failed.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

DARWIN = sys.platform == 'darwin'
PACKAGE = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(PACKAGE / 'python'))
from dormer import DormerError, Session

# A host that goes wrong in the way its file name says.
HOST = """#!%s
import json, os, signal, sys, time
mode = os.path.basename(sys.argv[0])
def say(ident, **result): print(json.dumps(dict(v=2, id=ident, result=result), ensure_ascii=False), flush=True)
if mode == 'gone': sys.exit(3)
for line in sys.stdin.buffer:
    request = json.loads(line)
    ident = request.get('id')
    if mode == 'garbage': print('garbage', flush=True)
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
""" % sys.executable
MODES = ['gone', 'garbage', 'flat', 'half', 'exits', 'killed', 'unknown', 'empty', 'twice', 'huge', 'refuses', 'separator']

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


def errors(hosts):
    seen = {'node': node("""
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
        kit.close()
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
    assert seen['full'] == ['client', 'more', 'Session has 32 calls in flight', None], seen['full']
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


def main():
    with tempfile.TemporaryDirectory(prefix='dormer clients ') as directory:
        hosts = Path(directory).resolve()
        for mode in [*MODES, 'silent']:
            (hosts / mode).write_text(HOST)
            (hosts / mode).chmod(0o755)
        for case in (errors,):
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
