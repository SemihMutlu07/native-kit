"""Build the SDK archive from the same Blood packages as the CLI."""
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

SDK = Path(__file__).resolve().parent
ROOT = SDK.parent
BUILD = ROOT / 'build'
DIST = ROOT / 'dist'
NAME = 'Dormer'
MODULE = 'CDormer'
METAL = os.getenv('GPU') == '1'
DARWIN = sys.platform == 'darwin'
ARCH = {'x86_64': 'x86_64', 'amd64': 'x86_64', 'aarch64': 'arm64', 'arm64': 'arm64'}[platform.machine()]
SLICE = f'macos-{ARCH}' if DARWIN else f'linux-{ARCH}'


def build_swift(package, work):
    # Blood 0.0.19 rejects final-link flags when producing a static archive.
    # Transfer the runtime's libraries to the Clang module in a private copy.
    workspace = (ROOT / 'workspace.blood').read_text()
    members = re.search(r'members:\s*(\[[^]]*\])', workspace)
    if not members:
        raise ValueError('Missing workspace members')
    for folder in json.loads(members[1]):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', folder):
            raise ValueError(f'Invalid workspace member {folder!r}')
        shutil.copytree(ROOT / folder, work / folder, ignore=shutil.ignore_patterns('build'))
    shutil.copy2(ROOT / 'workspace.blood', work)
    manifest = work / 'runtime/package.blood'
    text = manifest.read_text()
    links = []
    for field, directive in [('ld_flags', None), ('libs', 'link'), ('frameworks', 'link framework')]:
        match = re.search(rf'^\s*{field}:\s*(\[[^\]]*\])', text, re.MULTILINE)
        if not match:
            raise ValueError(f'Expected {field} in runtime/package.blood')
        if directive:
            links.extend(f'    {directive} "{item}"' for item in json.loads(match[1]) if item != 'dormer_scene')
        text = text[:match.start()] + text[match.end():]
    manifest.write_text(text)

    bundle = package / (MODULE + '.xcframework')
    library = bundle / SLICE / ('lib' + MODULE + '.a')
    headers = library.parent / 'Headers'
    headers.mkdir(parents=True)
    header = headers / 'dormer.h'
    subprocess.run([os.environ.get('BLOOD', str(Path.home() / '.local/bin/blood')), 'build', 'kit.cabi',
                    '--release', '--emit', 'staticlib', '--emit-header', header, '-o', library], cwd=work, check=True)
    # Swift consumers get one self-contained archive, with no Cargo search path.
    # The Rust archive was already stripped before linking the CLI and dylib.
    subprocess.run(['xcrun', 'strip', '-S', '-x', library], check=True)
    combined = work / library.name
    subprocess.run(['xcrun', 'libtool', '-static', '-no_warning_for_no_symbols', '-o', combined, library,
                    ROOT / 'runtime/build/libdormer_scene.a'], check=True)
    combined.replace(library)
    if header.read_bytes() != (BUILD / 'dormer.h').read_bytes():
        raise ValueError('Static and dynamic Blood headers disagree')
    module = [f'module {MODULE} {{', '    header "dormer.h"', '    export *', *links, '}']
    (headers / 'module.modulemap').write_text('\n'.join(module) + '\n')
    info = dict(CFBundlePackageType='XFWK', XCFrameworkFormatVersion='1.0', AvailableLibraries=[
        dict(LibraryIdentifier=SLICE, LibraryPath=library.name, HeadersPath='Headers',
             SupportedArchitectures=['arm64'], SupportedPlatform='macos')])
    (bundle / 'Info.plist').write_bytes(plistlib.dumps(info))
    shutil.copy2(SDK / 'Package.swift', package)
    shutil.copytree(SDK / 'Sources', package / 'Sources')


def ts_type(schema):
    if 'enum' in schema:
        return ' | '.join(json.dumps(value) for value in schema['enum'])
    if schema.get('type') == 'array':
        return f"Array<{ts_type(schema['items'])}>"
    if schema.get('type') == 'object' and 'properties' in schema:
        fields = '; '.join(k + (': ' if k in schema.get('required', []) else '?: ') + ts_type(v)
                           for k, v in schema['properties'].items())
        return f'{{ {fields} }}'
    return {None: 'unknown', 'object': 'Record<string, string>', 'integer': 'number', 'number': 'number',
            'string': 'string', 'boolean': 'boolean'}[schema.get('type')]


def result_types(scene):
    """What the tools a caller reads most answer. tests/clients.py holds these to real answers of both engines."""
    # Native input on Linux answers without an outcome.
    outcome = 'outcome' if scene else 'outcome?'
    lines = [
        '/** Reading a tab, or loading a page into it. */',
        'export interface TabStatus {',
        '  tabId: string; url: string; title: string; loading: boolean; viewport: {width: number; height: number};',
        '  visible: boolean; offscreen: boolean; handoff: boolean; backend: "wk" | "scene"; clockMode: "live" | "manual";',
        '  /** WebKit on macOS. The process of the page has ended. */',
        '  crashed?: boolean;',
        '  /** The rest is there on Scene. */',
        '  clockMs?: number; frameSeq?: number; reloadRequired?: boolean; timelineId?: string; step?: number | null; lastStep?: number;',
        '  unavailableReason?: string | null; forkedFrom?: string;',
        '  /** With network fixtures. */',
        '  pendingRequests?: number;',
        '  /** With the Scene worker. */',
        '  worker?: boolean; jsEngine?: string;',
        '}',
        'export type RunTarget = {tag: string; role: string; name: string; nodeKey?: string};',
        'export interface ActResult {',
        f'  value: true; {outcome}: "dispatched" | "verified" | "ambiguous"; dispatch?: "responder" | "scene"; target?: RunTarget;',
        '  /** Scene. How many scrolls brought the target into view. */',
        '  scrolled?: number;',
        '}',
        '/** Read this from result on the DormerError of a preview_act. */',
        'export interface ActError {',
        f'  error: string; code: string; {outcome}: "rejected" | "failed" | "dispatched" | "timeout" | "ambiguous" | "cancelled";',
        '  scrolled?: number; clockMode?: "live" | "manual";',
        '}',
        '/** A PNG: inline base64, or the file it was written to when output was given. */',
        'export type Capture = {text: string; capability?: "scene"; tabId?: string; sceneId?: string} & (',
        '  | {screenshot: {data: string; mimeType: "image/png"; width: number; height: number}; screenshotPath?: never}',
        '  | {screenshotPath: string; width: number; height: number; screenshot?: never});',
        'export interface SnapshotElement {',
        '  ref: string; role: string; name: string; tag: string; box: {x: number; y: number; width: number; height: number};',
        '  /** WebKit. */',
        '  disabled?: boolean;',
        '}',
        'export interface Snapshot extends TabStatus {',
        '  dom: string; visibleText: string; accessibilityTree: SnapshotElement[];',
        '  interactiveElements: Array<SnapshotElement & {mark: number; locator: string; occludedBy?: number | null}>;',
        '  consoleEntries: Array<{level: string; text: string}>; networkEntries: Array<Record<string, unknown>>;',
        '  /** Scene. */',
        '  sceneId?: string; capability?: "scene";',
        '  /** With includeImage, marks, save or output. */',
        '  text?: string; screenshot?: {data: string; mimeType: "image/png"; width: number; height: number};',
        '  screenshotPath?: string; width?: number; height?: number;',
        '}',
    ]
    if scene:
        lines.extend([
            '/** A key is there when the element says so. */',
            'export type NodeState = {expanded?: boolean; pressed?: boolean | "mixed"; checked?: boolean | "mixed"; selected?: boolean; filled?: boolean};',
            'export interface SceneNode {',
            '  id: number; parent: number; nodeKey: string; tag: string; role: string; name: string; state?: NodeState;',
            '  box: {x: number; y: number; w: number; h: number}; clip: {x: number; y: number; w: number; h: number};',
            '  paintOrder: number; occludedBy: number | null; interactive: boolean; focusable: boolean; disabled: boolean;',
            '  /** The rest is there on Scene. */',
            '  pointerEvents?: boolean; locator?: string; mark?: number; styleRef?: {sheet: string; rule: string; property?: string};',
            '  text?: {lines: number; clipped: boolean; lastLineWrapped: boolean; fontFamily: string; sizePx: number; lineHeightPx: number;',
            '    lastLineWords: number; lastLineWidth: number; prevLineWidth: number};',
            '  contrast?: {fg: string; bg: string; apca: number; wcag: number; worstStopWcag: number};',
            '}',
            '/** With compact. box is x, y, width and height. */',
            'export interface SceneRow {',
            '  nodeKey: string; tag: string; role: string; name: string; box: [number, number, number, number];',
            '  interactive: boolean; disabled: boolean; state?: NodeState;',
            '}',
            'export interface SceneObservation {',
            '  tabId: string; sceneId: string; documentId: string; capability: "scene" | "wk_approx"; truncated: boolean;',
            '  viewport: {width: number; height: number; dpr: number};',
            '}',
            'export interface SceneFrame extends SceneObservation {',
            '  nodes: SceneNode[]; frameSeq: number; clockMs: number; clockMode: "live" | "manual"; rasterized: boolean; contentHash?: string;',
            '}',
            'export interface SceneRows extends SceneObservation {nodes: SceneRow[]}',
            'export interface SceneChanges extends SceneObservation {',
            '  fromSceneId: string; added: SceneRow[]; removed: string[]; changed: Array<{nodeKey: string} & Partial<SceneRow>>;',
            '  /** Scene. */',
            '  contentChanged?: boolean;',
            '}',
        ])
    return lines


# What the arguments of a scene_query say about its answer, from the narrowest to any.
QUERIES = [(': scene_query_args & {sinceSceneId: string}', 'SceneChanges'),
           (': scene_query_args & {compact: true; sinceSceneId?: undefined}', 'SceneRows'),
           ('?: scene_query_args & {compact?: false; sinceSceneId?: undefined}', 'SceneFrame'),
           ('?: scene_query_args', 'SceneFrame | SceneRows | SceneChanges')]


def declarations(catalog):
    scene = any(tool['name'] == 'scene_query' for tool in catalog)
    lines = ["// Generated from dormer list.",
             'export interface Tool {name: string; description: string; inputSchema: object; _meta: {version: number; capability: string}}',
             "export function call(name: 'list'): Tool[];"]
    async_calls = [
        'export class Session {', '  constructor(executable?: string);',
        '  /** Reject every open call and wait for the child to end, 10 seconds at most. */', '  close(): Promise<void>;',
        '  tools(): Promise<Tool[]>;']
    lines.extend([
        '/** What a call throws. result is the whole answer of the tool. It is undefined when the client itself gave up, with',
        ' * code "client", and when the signal was aborted before anything was sent, with code "cancelled". */',
        'export class DormerError<Result = Record<string, unknown>> extends Error {',
        '  constructor(tool: string, message: string, code?: string, result?: Result);',
        '  tool: string; code: DormerCode | "client"; result: Result | undefined;',
        '}',
        '/** Aborting asks the host to call the work off. The call then rejects with the answer the host gives. */',
        'export interface CallOptions {signal?: AbortSignal}',
        *result_types(scene),
        'export type TabEvent = ({ v: 2; tabId: string } & (',
        '  | { type: "navigation.finished" | "popup.opened"; data: {tabId: string; url: string} }',
        '  | { type: "popup.failed" | "download.failed"; data: {code: string; error: string} }',
        '  | { type: "download.started"; data: {path: string; suggestedName: string} }',
        '  | { type: "download.finished"; data: {path: string} }',
        '  | { type: "dialog"; data: {kind: "alert" | "confirm" | "prompt"; message: string; answer: boolean | null} }',
        '  | { type: "permission.denied"; data: {kind: "camera" | "microphone" | "camera_and_microphone" | "geolocation" | "screen"} }',
        '  | { type: "auth.required"; data: {host: string; realm: string} }',
        '  | { type: "handoff.shown" | "handoff.hidden" | "handoff.closed" | "process.terminated"; data: object }))',
        '  | { v: 3; tabId: string; type: "backend.fallback"; data: {reason: string; detail: string; origin: string} };',
    ])
    codes = ' | '.join(json.dumps(code) for code in catalog[0]['_meta']['codes'])
    lines.append(f'/** Every code an error can carry. */\nexport type DormerCode = {codes};')
    if any(tool['name'] == 'scene_timeline' for tool in catalog):
        lines.extend([
            'export interface TimelineEntry {',
            '  step: number; kind: string; clockMs: number; frameSeq: number; target?: string;',
            '  viewport?: {width:number; height:number; dpr:number}; scroll?: {x:number; y:number};',
            '}',
            'export interface SceneTimeline {',
            '  tabId: string; timelineId: string; step: number | null; lastStep: number;',
            '  entries: TimelineEntry[]; hasMore: boolean; canSeek: boolean;',
            '  unavailableReason: string | null; reloadRequired: boolean;',
            '}',
            'export interface SceneExperiment {',
            '  tabId: string; sceneId: string; bestIndex: number | null;',
            '  baseline: {issues: number; truncated: boolean; skippedChecks: string[]};',
            '  results: Array<{index: number; issues: number; newIssues: number; lostControls: number;',
            '    ignoredProperties: string[]; truncated: boolean; changed: boolean; moved: number; resized: number; contentHash: string}>;',
            '}',
            'export interface SceneMotion {',
            '  tabId: string; selector: string; fps: number; truncated: boolean;',
            '  samples: Array<{clockMs: number; box: {x: number; y: number; w: number; h: number} | null}>;',
            '  events: Array<{kind: string; frame: number; clockMs: number; detail: Record<string, unknown> | null}>;',
            '}',
        ])
    if any(tool['name'] == 'preview_run' for tool in catalog):
        lines.extend([
            'type StepOf<Args> = Args & {tabId?: never};',
            'export type RunStep = {act: StepOf<preview_act_args>; wait?: never; observe?: never; clock?: never}',
            '  | {wait: StepOf<preview_wait_for_args>; act?: never; observe?: never; clock?: never}',
            '  | {observe: StepOf<scene_query_args>; act?: never; wait?: never; clock?: never}',
            '  | {clock: StepOf<clock_step_args>; act?: never; wait?: never; observe?: never};',
            'export interface RunCompleted {',
            '  value: true; outcome: "completed"; verified: boolean;',
            '  steps: Array<{kind: "act"; ms: number; outcome: "dispatched" | "verified"; target?: RunTarget}',
            '    | {kind: "wait" | "clock"; ms: number} | {kind: "observe"; ms: number; result: Record<string, unknown>}>;',
            '}',
            '/** Read this from result on the DormerError. A run that was refused has invalid_arguments and nothing more. */',
            'export interface RunStopped {',
            '  error: string; code: string; outcome: "stopped" | "cancelled"; stoppedAt: number;',
            '  steps: Array<{kind: "act" | "wait" | "observe" | "clock"; ms: number; error?: string; code?: string;',
            '    outcome?: "rejected" | "failed" | "dispatched" | "verified" | "timeout" | "ambiguous" | "cancelled";',
            '    target?: RunTarget; result?: Record<string, unknown>}>;',
            '}',
            'export type RunResult = RunCompleted | RunStopped;',
        ])
    if any(tool['name'] == 'preview_check' for tool in catalog):
        lines.extend([
            'export type CheckStep = {selector: string} & (',
            '  | {action: "click"} | {action: "press"; key: "Enter" | "Space" | "Escape"}',
            '  | {action: "type"; text: string} | {action: "select"; index: number});',
            'export interface CheckIssue {',
            '  id: string; page: string; selector: string; check: string; detail: string; variant: "original" | "long-text";',
            '  width: number; height: number; widths: Array<[number, number]>; startWidth?: number; freshWidths?: number[];',
            '  steps: CheckStep[]; siblings?: number[]; screenshot?: string; screenshotY?: number;',
            '  /** Set by a replay on a finding that matches none in the replayed report. */',
            '  new?: true;',
            '}',
            'export interface ReplayedFinding {',
            '  id: string; check: string; selector: string; page: string;',
            '  verdict: "reproduced" | "not_reproduced" | "target_missing" | "not_tested" | "unreached";',
            '}',
            'export interface ComparisonIssue extends CheckIssue {',
            '  properties?: string[]; values?: Record<string, [string, string]>; before?: number[]; after?: number[];',
            '}',
            'export type ComparisonReport = Omit<CheckReport, "issues"> & {comparison: true; issues: ComparisonIssue[]};',
            'export type MinimalCase = Omit<CheckIssue, "detail" | "new" | "screenshot" | "screenshotY"> & {html?: string};',
            'export interface CheckReport {',
            '  minimized?: MinimalCase[]; replayed?: ReplayedFinding[]; networkMocked: boolean;',
            '  /** Absent from reports by older builds. */',
            '  dormerVersion?: string; networkFingerprint?: string;',
            '  version: 1; backend: "wk"; input: "synthetic"; status: "pass" | "fail" | "incomplete";',
            '  pages: number; height: number; layouts: number; states: number; actions: number;',
            '  limited: boolean; warnings: string[]; incomplete: string[]; issues: CheckIssue[];',
            '}',
        ])
    for tool in catalog:
        schema = tool['inputSchema']
        fields = []
        for name, prop in schema['properties'].items():
            optional = '' if name in schema['required'] else '?'
            kind = 'RunStep[]' if name == 'steps' else ts_type(prop)
            fields.append(f'  {name}{optional}: {kind};')
        required = '' if schema['required'] else '?'
        args = tool['name'] + '_args'
        if tool['name'] == 'media_transcode' and 'sceneTabId' in schema['properties']:
            lines.extend([f'export type {args} = {{', *fields, '} & (',
                          '  | { path: string; iosurfaceIds?: never; sceneTabId?: never; frameCount?: never; fps?: never; audioPath?: never; audioOffsetMs?: never }',
                          '  | { path?: never; iosurfaceIds: number[]; sceneTabId?: never; frameCount?: never }',
                          '  | { path?: never; iosurfaceIds?: never; sceneTabId: string; frameCount: number })',
                          '  & ({audioPath: string} | {audioOffsetMs?: never});'])
        elif tool['name'] == 'preview_check':
            lines.extend([f'export type {args} = {{', *fields, '} & (',
                          '  | { deep?: false } | { replay?: never }) & ({ replay: string } | { allowChangedNetwork?: never });'])
        elif tool['name'] == 'scene_query':
            lines.extend([f'export type {args} = {{', *fields, '} & (',
                          '  | { compact?: false; sinceSceneId?: never }',
                          '  | { role?: never; selector?: never; text?: never; rect?: never; interactiveOnly?: never })',
                          '  & ({ within?: never } | { sinceSceneId?: never });'])
        elif tool['name'] == 'preview_open' and 'network' in schema['properties']:
            lines.extend([f'export type {args} = {{', *fields,
                          '} & ({ network?: never } | { backend: "scene"; clock: "manual" });'])
        elif tool['name'] == 'tab_fork':
            lines.extend([f'export type {args} = {{', *fields,
                          '} & ({ timelineId?: never } | { step: number });'])
        elif tool['name'] == 'clock_step':
            lines.extend([f'export type {args} = {{', *fields,
                          '} & ({ frames?: never; deltaMs?: never } | ({ mode: "manual" } & ({ frames?: never } | { deltaMs?: never })));'])
        else:
            lines.extend([f'export interface {args} {{', *fields, '}'])
        result = {'preview_events': '{events: TabEvent[]; dropped?: number}', 'preview_check': 'CheckReport', 'preview_compare': 'ComparisonReport',
                  **dict.fromkeys(['preview_open', 'preview_navigate', 'preview_reload', 'preview_status', 'preview_resize',
                                   'preview_back', 'preview_forward'], 'TabStatus'),
                  'preview_act': 'ActResult', 'preview_evaluate': '{value: unknown}', 'preview_wait_for': '{value: true}',
                  'preview_snapshot': 'Snapshot', 'preview_capture': 'Capture',
                  'scene_timeline': 'SceneTimeline', 'scene_motion': 'SceneMotion', 'scene_experiment': 'SceneExperiment',
                  'scene_seek': 'Record<string, unknown> & {tabId: string; sceneId: string; timelineId: string; clockMs: number; step: number; lastStep: number}',
                  'preview_run': 'RunCompleted',
                  'scene_export': '{output: string; steps: number; bytes: number; geometryOnly: true}'}.get(
            tool['name'], 'Record<string, unknown>')
        for given, answer in QUERIES if tool['name'] == 'scene_query' else [(f'{required}: {args}', result)]:
            signature = f"call(name: '{tool['name']}', args{given}"
            lines.append(f'export function {signature}): {answer};')
            async_calls.append(f'  {signature}, options?: CallOptions): Promise<{answer}>;')
    lines.extend([*async_calls, '}'])
    return '\n'.join(lines) + '\n'


def assemble(package, work):
    if DARWIN:
        build_swift(package, work)
    copies = {
        'bin/dormer': BUILD / 'dormer', 'include/dormer.h': BUILD / 'dormer.h',
        'lib/dormer.node': BUILD / 'dormer.node',
        'examples/embed.rs': ROOT / 'examples/embed.rs', 'LICENSE': ROOT / 'LICENSE',
        'lib/index.mjs': BUILD / 'index.mjs', 'README.md': SDK / 'README.md',
        'python/dormer.py': SDK / 'python/dormer.py',
    }
    if DARWIN:
        copies['bin/dormer-worker'] = BUILD / 'dormer-worker'
    lib = 'libdormer.dylib' if DARWIN else 'libdormer.so'
    copies['lib/' + lib] = BUILD / lib
    for target, source in copies.items():
        path = package / target
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, path)
    ignore = ['.build', '.swiftpm', '__pycache__', '.DS_Store']
    if not DARWIN:
        ignore.append('Desktop')
    shutil.copytree(SDK / 'examples', package / 'examples', dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(*ignore))
    catalog = json.loads(subprocess.check_output([package / 'bin/dormer', 'list']))
    (package / 'lib/index.d.mts').write_text(declarations(catalog))
    (package / 'tools.json').write_text(json.dumps(catalog, indent=2) + '\n')


def main():
    DIST.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DIST) as staging:
        stage = Path(staging)
        package = stage / NAME
        assemble(package, stage / 'source')
        variant = '-Metal' if METAL else ''
        archive = stage / f'{NAME}{variant}-{SLICE}.zip'
        shutil.make_archive(str(archive.with_suffix('')), 'zip', stage, NAME)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        checksum = archive.with_suffix('.zip.sha256')
        checksum.write_text(f'{digest}  {archive.name}\n')
        env = dict(os.environ, DORMER_SCENE_RENDERER='vello') if METAL else os.environ
        subprocess.run([sys.executable, '-B', ROOT / 'tests/sdk.py', archive], env=env, check=True)
        # An optional Metal build must leave the installed default package intact.
        products = [archive, checksum] if METAL else [package, archive, checksum]
        backups = stage / 'previous'
        backups.mkdir()
        published = []
        try:
            for product in products:
                target = DIST / product.name
                if target.exists():
                    target.rename(backups / target.name)
                product.rename(target)
                published.append(target)
        except BaseException:
            for target in published:
                target.rename(stage / target.name)
            for previous in backups.iterdir():
                previous.rename(DIST / previous.name)
            raise
        print(f'Packaged {DIST / archive.name}')


if __name__ == '__main__':
    main()
