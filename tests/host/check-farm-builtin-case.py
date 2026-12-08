#!/usr/bin/env python3
"""Fail if a Wine builtin DLL in a *-windows farm has uppercase letters in its name.

Wine's unix loader (find_builtin_dll) looks builtins up by lowercased name
under WINEDLLPATH/<arch>-windows/. iPadOS volumes are case-sensitive, so a
builtin shipped as WLDAP32.dll is never found and games that import it exit
with STATUS_DLL_NOT_FOUND (0xC0000135).
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
MARKER = b'Wine builtin DLL'

offenders = []
farms = sorted(p for p in (ROOT / 'app/Madeira').rglob('*-windows') if p.is_dir())
for farm in farms:
    for path in sorted(farm.rglob('*')):
        if not path.is_file() or path.name == path.name.lower():
            continue
        with path.open('rb') as f:
            header = f.read(0x50)
        if header[0x40:0x50] == MARKER:
            offenders.append(path.relative_to(ROOT))

if offenders:
    print('FAIL: Wine builtins with uppercase names (the loader looks them up in lowercase):')
    for p in offenders:
        print(f'  {p}')
    sys.exit(1)
print(f'PASS: no uppercase Wine builtin names in {len(farms)} farm directories')
