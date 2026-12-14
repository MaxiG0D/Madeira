#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 ft7t8drgwf-wq
# Madeira Converter Exception: see LICENSE-EXCEPTION.md
#
# Applies this repository's DXMT changes (build/dxmt-patches/*.patch, in
# order) to the dxmt checkout before build/dxmt-ios/build.sh, build/wine-i386/build.sh and build/windows-runtime/build.sh build DXMT.
# The dxmt submodule and its repository are not changed: the patches only
# touch the working tree, and a patch already applied is skipped, so every
# build script can call this. `apply.sh --revert` takes them out again.
# See build/dxmt-patches/README.md.
set -eu
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
S="$R/dxmt"
shopt -s nullglob
patches=("$R"/build/dxmt-patches/*.patch)
# Nothing to do without patches (and bash 3.2 under set -u rejects "${patches[@]}" when empty).
[ ${#patches[@]} -gt 0 ] || exit 0
if [ "${1:-}" = --revert ]; then
    for ((i = ${#patches[@]} - 1; i >= 0; i--)); do
        p="${patches[$i]}"
        if git -C "$S" apply --reverse --check "$p" 2>/dev/null; then
            git -C "$S" apply --reverse "$p"
            echo "dxmt-patches: reverted $(basename "$p")"
        fi
    done
    exit 0
fi
for p in "${patches[@]}"; do
    if git -C "$S" apply --reverse --check "$p" 2>/dev/null; then
        echo "dxmt-patches: $(basename "$p") already applied"
    elif git -C "$S" apply --check "$p" 2>/dev/null; then
        git -C "$S" apply "$p"
        echo "dxmt-patches: applied $(basename "$p")"
    else
        python3 - "$S" "${patches[@]}" <<'PY' || {
import re, shutil, subprocess, sys, tempfile
from pathlib import Path

repo = Path(sys.argv[1])
patches = [Path(a) for a in sys.argv[2:]]
files = []
for p in patches:
    for m in re.finditer(r'^diff --git a/(.+?) b/(.+?)$', p.read_text(), re.M):
        for rel in (m.group(1), m.group(2)):
            if rel != '/dev/null' and rel not in files:
                files.append(rel)

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    for rel in files:
        src = repo / rel
        if src.exists():
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    applied = [False] * len(patches)
    for i in range(len(patches) - 1, -1, -1):
        r = subprocess.run(['git', 'apply', '--reverse', '--check', str(patches[i])], cwd=tmp, capture_output=True)
        if r.returncode == 0:
            subprocess.run(['git', 'apply', '--reverse', str(patches[i])], cwd=tmp, check=True)
            applied[i] = True
    for rel in files:
        h = subprocess.run(['git', '-C', str(repo), 'show', f'HEAD:{rel}'], capture_output=True)
        t = tmp / rel
        if h.returncode == 0:
            if not t.is_file() or t.read_bytes() != h.stdout:
                raise SystemExit(f"stacked patch mismatch on {rel}")
        elif t.exists():
            raise SystemExit(f"unexpected file {rel} after reverting patches")
    for p, is_app in zip(patches, applied):
        if is_app:
            print(f"dxmt-patches: {p.name} already applied")
        else:
            subprocess.run(['git', '-C', str(repo), 'apply', str(p)], check=True)
            print(f"dxmt-patches: applied {p.name}")
PY
            echo "dxmt-patches: $(basename "$p") does not apply on dxmt $(git -C "$S" rev-parse --short HEAD)" >&2
            exit 1
        }
        exit 0
    fi
done
