"""Run clients against the extracted release without relying on the source checkout."""
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

from integration import MAC_ONLY, site

DARWIN = sys.platform == 'darwin'
RPATH = '@loader_path/lib' if DARWIN else '$ORIGIN/lib'


def run(directory, *args, **kwargs):
    return subprocess.check_output(args, cwd=directory, timeout=180, text=True, **kwargs)


def png_size(data):
    assert data.startswith(b'\x89PNG\r\n\x1a\n')
    return struct.unpack('>II', data[16:24])


def check_scene(package):
    # Exercise the shipped module map and its link directives, including Rust.
    root = package/'CDormer.xcframework/macos-arm64'
    source = Path(__file__).resolve().with_name('abi.c')
    run(package, 'clang', '-Wall', '-Wextra', '-Werror', '-fmodules', '-fmodules-cache-path=modules',
        source, '-I', root/'Headers', root/'libCDormer.a', '-o', 'scene-abi')
    assert 'Scene C ABI passed' in run(package, './scene-abi')
    sys.path.insert(0, str(package / 'python'))
    from dormer import Session
    with Session() as kit, kit.open('about:blank', backend='scene', clock='manual') as tab:
        tab.call('clock_step', mode='manual', deltaMs=20)
        history = tab.call('scene_timeline')
        assert history['tabId'] == tab.id and history['lastStep'] == 1
        tab.call('scene_seek', timelineId=history['timelineId'], step=0)
        assert tab.call('tab_fork', newTabId='earlier')['clockMs'] == 0
        kit.call('preview_close', tabId='earlier')


def check_python(package, url, output, catalog):
    sys.path.insert(0, str(package / 'python'))
    from dormer import DormerError, Session
    with Session() as kit:
        assert kit.tools() == catalog
        with kit.prepare(width=640, height=360) as tab:
            assert tab.navigate(url)['url'] == url
            assert tab.evaluate('document.title') == 'SDK'
            width, height = png_size(tab.capture_png())
            assert width >= 640 and width * 360 == height * 640
            try:
                tab.call('preview_resize', width=0, height=42)
            except DormerError as error:
                assert error.tool == 'preview_resize'
            else:
                raise AssertionError('Invalid viewport accepted')
            assert tab.call('preview_status')['viewport']['width'] == 640
        try:
            tab.evaluate('1')
        except DormerError:
            pass
        else:
            raise AssertionError('Closed tab still usable')
    run(package, sys.executable, 'examples/capture.py', url, output,
        env=dict(os.environ, PYTHONPATH=str(package / 'python')))
    width, height = png_size(output.read_bytes())
    assert width >= 800 and width * 450 == height * 800


# What an error answer says has to reach the caller with the error.
ERRORS = """
import {call, Session} from './lib/index.mjs';
const session = new Session();
const steps = [{act: {action: 'click', locator: '#a'}}, {act: {action: 'click', locator: '#none', timeoutMs: 200}}];
const html = `(()=>{document.body.innerHTML='<button id=a>Go</button>'})()`;
const seen = [];
const caught = async work => {
  try { await work(); }
  catch ({message, code, result}) { return seen.push([message, code, result]); }
  throw Error('Expected an error');
};
for (const run of [(name, args) => session.call(name, args), call]) {
  await run('preview_open', {url: 'about:blank'});
  await run('preview_evaluate', {expression: html});
  await caught(async () => run('preview_run', {steps}));
  await caught(async () => run('preview_act', steps[1].act));
  await run('preview_close');
}
await session.close();
console.log(JSON.stringify(seen));
"""


def check_errors(package):
    sys.path.insert(0, str(package / 'python'))
    from dormer import DormerError, Session
    steps = [dict(act=dict(action='click', locator='#a')), dict(act=dict(action='click', locator='#none', timeoutMs=200))]
    seen = []
    with Session() as kit, kit.open('about:blank') as tab:
        tab.evaluate("(()=>{document.body.innerHTML='<button id=a>Go</button>'})()")
        for tool, args in [('preview_run', dict(steps=steps)), ('preview_act', steps[1]['act'])]:
            try:
                tab.call(tool, **args)
            except DormerError as error:
                seen.append([error.message, error.code, error.result])
    try:
        tab.call('preview_status')
    except DormerError as error:
        assert error.result is None, 'the client itself refused'
    seen += json.loads(run(package, 'node', '--input-type=module', '-e', ERRORS))
    assert len(seen) == 6, seen
    for n, (message, code, result) in enumerate(seen):
        assert (message, code) == (result['error'], result['code']) and code == 'operation_failed', seen[n]
        if n % 2:
            assert result['outcome'] == 'rejected', result
        else:
            assert (result['outcome'], result['stoppedAt']) == ('stopped', 2), result
            assert [step['outcome'] for step in result['steps']] == ['dispatched', 'rejected'], result
            assert result['steps'][0]['target']['name'] == 'Go', result


# Each shipped example runs below, apart from two that need a dependency the SDK does not have.
RUN = {'capture.py', 'cancel.py', 'catalog.c', 'embed.rs', 'preview.mts', 'session.mts', 'cancel.mts'}
NOT_RUN = {'effect.mts': 'needs Effect 4', 'gpui.rs': 'needs a GPUI application'}


def compiler():
    """A TypeScript compiler this machine already has, or None. Set TSC to the path of a tsc.js to choose one."""
    found = shutil.which('tsc')
    places = [os.environ.get('TSC'), found and Path(found).resolve(),
              Path.home() / '.bun/install/global/node_modules/typescript/lib/tsc.js']
    return next((place for place in places if place and Path(place).is_file()), None)


# How a caller reads the results. tsc fails on an expected error that is not one.
USAGE = """
import {call, DormerError, Session, type ActError, type RunStopped} from './lib/index.mjs';
const kit = new Session();
const status = await kit.call('preview_open', {url: 'about:blank'}, {signal: AbortSignal.timeout(100)});
const width: number = status.viewport.width, crashed: boolean | undefined = status.crashed;
const shot = await kit.call('preview_capture');
const data: string = shot.screenshot ? shot.screenshot.data : shot.screenshotPath;
const name: string = (await kit.tools())[0].name;
// @ts-expect-error
await kit.call('preview_open', {});
// @ts-expect-error
status.nothing;
try {
  call('preview_act', {action: 'click', locator: '#a'}).outcome;
} catch (error) {
  if (error instanceof DormerError) {
    const told: ActError | undefined = error.result, words: string[] = [error.tool, error.code, error.message];
  }
}
// @ts-expect-error
new DormerError<RunStopped>('preview_run', 'Stopped').result.stoppedAt;
"""
USAGE_SCENE = """
const full = await kit.call('scene_query'), rows = await kit.call('scene_query', {compact: true});
const w: number = full.nodes[0].box.w, h: number = rows.nodes[0].box[3];
const changes = await kit.call('scene_query', {sinceSceneId: rows.sceneId, compact: true});
const removed: string[] = changes.removed;
const either = await kit.call('scene_query', {compact: Math.random() > 1});
const id: string = either.sceneId;
// @ts-expect-error
await kit.call('scene_query', {maxNode: 3});
"""


def check_types(package, scene):
    tsc = compiler()
    if not tsc: return print('Skipped the type check: no TypeScript compiler here')
    (package / 'usage.mts').write_text(USAGE + USAGE_SCENE * scene)
    examples = sorted(f'examples/{name}' for name in RUN if name.endswith('.mts'))
    run(package, 'node', tsc, '--noEmit', '--strict', '--target', 'esnext', '--module', 'nodenext', '--lib', 'esnext,dom',
        '--allowImportingTsExtensions', 'usage.mts', *examples)
    print('Declarations and TypeScript examples type-check')


def check_mcp(package, catalog, output):
    calls = [('initialize', {'protocolVersion': '2025-06-18'}), ('tools/list', {}),
             ('tools/call', {'name': 'media_probe', 'arguments': {'path': str(output)}})]
    lines = [json.dumps(dict(jsonrpc='2.0', id=i, method=method, params=params))
             for i, (method, params) in enumerate(calls, 1)]
    lines.insert(1, '{"jsonrpc":"2.0","method":"notifications/initialized"}')
    replies = run(package, 'bin/dormer', 'mcp', input='\n'.join(lines) + '\n')
    init, tools, probe = [json.loads(line)['result'] for line in replies.splitlines()]
    assert init['serverInfo']['name'] == 'dormer'
    assert tools['tools'] == catalog
    assert not probe.get('isError')
    info = probe['structuredContent']
    assert info['type'] == 'image'
    assert (info['width'], info['height']) == png_size(output.read_bytes())


def main():
    with tempfile.TemporaryDirectory(prefix='dormer sdk ') as directory:
        tmp = Path(directory).resolve()
        archive = Path(sys.argv[1]).resolve()
        if DARWIN:
            run(tmp, 'ditto', '-x', '-k', archive, tmp)
        else:
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(tmp)
        package = tmp / 'Dormer'
        if not DARWIN:
            (package / 'bin/dormer').chmod(0o755)
        # Panic locations and Mach-O debug maps must not identify the builder.
        for product in package.rglob('*'):
            if product.is_file():
                data = product.read_bytes()
                assert b'/Users/' not in data and b'/private/var/folders/' not in data, product.relative_to(package)
        public = tmp / 'web'
        public.mkdir()
        (public / 'index.html').write_text('<title>SDK</title><p>fixture</p>')
        if DARWIN:
            checked = json.loads(run(package, 'bin/dormer', 'check', public, '--json'))
            assert checked['status'] == 'pass' and checked['pages'] == 1, checked
        catalog = json.loads((package / 'tools.json').read_text())
        assert catalog == json.loads(run(package, 'bin/dormer', 'list'))
        declarations = (package / 'lib/index.d.mts').read_text()
        names = {tool['name'] for tool in catalog}
        assert len(names) == len(catalog)
        for tool in catalog:
            schema = tool['inputSchema']
            assert schema['additionalProperties'] is False
            assert set(schema['required']) <= schema['properties'].keys()
            if tool['_meta']['capability'] == 'web':
                assert tool['name'].startswith('preview_')
        direct, session = declarations.split('export class Session {')
        for source, expected in [(direct, names | {'list'}), (session, names)]:
            calls = re.findall(r"call\(name: '([^']+)'", source)
            # scene_query has one signature for each form of its answer.
            assert sorted(calls) == sorted([*expected, *['scene_query'] * (3 * ('scene_query' in names))]), calls
        guide = (package / 'README.md').read_text()
        example = re.search(r'bin/dormer session <<.JSONL.\n(.*?)\nJSONL', guide, re.S)[1]
        opened, value, closed = map(json.loads, run(package, 'bin/dormer', 'session', input=example+'\n').splitlines())
        assert opened['backend']=='wk' and value=={'value':42} and closed['closed']==opened['tabId']
        results = guide.split('## Tool results\n', 1)[1]
        documented = [name for line in results.splitlines() if line.startswith('| `')
                      for name in re.findall(r'`([^`]+)`', line.split('|')[1])]
        assert len(catalog) == (39 if DARWIN else 24)
        assert names & MAC_ONLY == (MAC_ONLY if DARWIN else set())
        assert sorted(documented) == sorted(names | MAC_ONLY), documented
        run(package, 'clang', '-Wall', '-Wextra', '-Werror', 'examples/catalog.c',
            '-Iinclude', '-Llib', '-ldormer', f'-Wl,-rpath,{RPATH}', '-o', 'catalog')
        assert json.loads(run(package, './catalog')) == catalog
        if DARWIN:
            check_scene(package)
            check_errors(package)
            run(package, sys.executable, '-B', Path(__file__).with_name('worker.py').resolve(),
                env=dict(os.environ, DORMER_TEST_SDK=str(package)))
        output = tmp / 'web capture.png'
        with site(public) as url:
            check_python(package, url, output, catalog)
            rustc = os.environ.get('RUSTC', str(Path.home() / '.cargo/bin/rustc'))
            run(package, rustc, '--edition', '2021', 'examples/embed.rs', '-L', 'lib',
                '-C', f'link-arg=-Wl,-rpath,{RPATH}', '-o', 'embed')
            assert 'closed' in run(package, './embed', url)
        check_mcp(package, catalog, output)
        node = """
          import {call} from './lib/index.mjs';
          const info = call('media_probe', {path: process.argv[1]});
          if (info.type !== 'image') throw Error('probe');
          console.log(JSON.stringify(call('list')));
        """
        assert json.loads(run(package, 'node', '--input-type=module', '-e', node, output)) == catalog
        assert run(package, 'node', 'examples/preview.mts').strip() == '42'
        assert run(package, 'node', 'examples/session.mts').strip() == 'one, two'
        told = ['cancelled' if DARWIN else 'timeout', 'navigation.finished']
        assert run(package, 'node', 'examples/cancel.mts').split() == told
        assert run(package, sys.executable, '-B', 'examples/cancel.py',
                   env=dict(os.environ, PYTHONPATH=str(package / 'python'))).split() == told
        shipped = {path.name for path in (package / 'examples').iterdir() if path.is_file()}
        assert shipped == RUN | NOT_RUN.keys(), shipped
        for name, reason in NOT_RUN.items(): print(f'Did not run examples/{name}: {reason}')
        check_types(package, 'scene_query' in names)
        subprocess.run([sys.executable, '-B', Path(__file__).with_name('clients.py').resolve(), package], timeout=300, check=True)
        assert all(item['_meta']['version'] == (3 if item['_meta']['capability'] == 'scene' else 2) for item in catalog)
        print('Extracted CLI, C, Python, Rust, Node, TypeScript and MCP passed', flush=True)
        if DARWIN:
            # Cold Swift module compilation can exceed the client's runtime deadline.
            options = ['--package-path', 'examples/Desktop', '-c', 'release']
            subprocess.run(['swift', 'build', '--jobs', os.environ.get('JOBS', '2'), *options],
                           cwd=package, timeout=600, check=True)
            desktop = run(package, 'swift', 'run', '--skip-build', *options, 'Desktop', '--check')
            assert 'Desktop embedding passed' in desktop
            print(desktop.strip())


if __name__ == '__main__':
    main()
