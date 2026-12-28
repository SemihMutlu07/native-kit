"""Local source-tree checks. An exported source archive has no Git index."""
import collections
from pathlib import Path
import re
import subprocess

# Every code an answer carries is in contract/codes.blood, and everything in there is answered somewhere.
LISTED = re.findall(r'^\s+\("([a-z_]+)", "[^"]+"\),$',Path('contract/codes.blood').read_text(),re.M)
CODE = re.compile(r'''(?:\bProblem\(\s*@?|\brefuse\((?:name,\s*)?|\berr\(\s*|\bReply_Fail\([^"\n]*|\bReply_DeadlineMsg\([^"\n]*|["']?\bcode\\?["']?\]?\s*(?:=>|:|=)\s*\\?@?)["']([a-z_]+)\\?["']''')
answered = collections.defaultdict(set)
for folder in ('runtime','cabi','cli','contract','media','registry','scene','web','engine/crates'):
    for path in Path(folder).rglob('*'):
        if path.suffix not in {'.blood','.c','.h','.m','.rs'} or 'tests' in path.stem or {'tests','target','build'} & set(path.parts):
            continue
        for code in CODE.findall(path.read_text().split('#[cfg(test)]\nmod tests')[0]):
            answered[code].add(str(path))
if LISTED != sorted(set(LISTED)) or set(LISTED) != set(answered):
    raise SystemExit(f'Codes in contract/codes.blood and nowhere else: {sorted(set(LISTED)-set(answered))}. '
                     f'Answered and not listed: { {code: sorted(answered[code]) for code in sorted(set(answered)-set(LISTED))} }')

if Path('.git').exists():
    tracked = subprocess.check_output(['git', 'ls-files', '-z']).decode().split('\0')
    paths = {Path(p).resolve() for p in tracked if p}
    for name in filter(None, tracked):
        path = Path(name)
        if set(path.parts) & {'.blood', 'build', 'dist', 'node_modules', 'target'}:
            raise SystemExit(f'Generated file in source control: {path}')
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        if re.search(rb'/(Users/[^/\s\x27"]+|private/var/folders/[^/\s\x27"]+)/', data):
            raise SystemExit(f'Personal path in {path}')
        if path.suffix == '.md':
            for link in re.findall(r'\]\(([^)]+)\)', data.decode()):
                dest = link.split('#')[0]
                target = path.parent / dest
                if dest.endswith('.md') and ':' not in dest and (target.resolve() not in paths or not target.is_file()):
                    raise SystemExit(f'Broken link in {path}: {link}')
