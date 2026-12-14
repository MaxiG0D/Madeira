#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 ft7t8drgwf-wq
# Madeira Converter Exception: see LICENSE-EXCEPTION.md
#
# Applies Madeira's own FEX changes (build/fex-patches/*.patch, in order) to the
# FEX checkout before build/fex-arm64ec/build.sh and build/fex-wow64/build.sh
# build it. The FEX submodule and its repository are not changed: the patches
# only touch the working tree, and a patch already applied is skipped, so both
# build scripts can call this. `apply.sh --revert` takes them out again.
# These patches are Madeira's, not FEX-Emu's: see build/fex-patches/README.md.
set -eu
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
F="$R/FEX"
shopt -s nullglob
patches=("$R"/build/fex-patches/*.patch)
# Nothing to do without patches (and bash 3.2 under set -u rejects "${patches[@]}" when empty).
[ ${#patches[@]} -gt 0 ] || exit 0
if [ "${1:-}" = --revert ]; then
    for ((i = ${#patches[@]} - 1; i >= 0; i--)); do
        p="${patches[$i]}"
        if git -C "$F" apply --reverse --check "$p" 2>/dev/null; then
            git -C "$F" apply --reverse "$p"
            echo "fex-patches: reverted $(basename "$p")"
        fi
    done
    exit 0
fi
for p in "${patches[@]}"; do
    if git -C "$F" apply --reverse --check "$p" 2>/dev/null; then
        echo "fex-patches: $(basename "$p") already applied"
    elif git -C "$F" apply --check "$p" 2>/dev/null; then
        git -C "$F" apply "$p"
        echo "fex-patches: applied $(basename "$p")"
    else
        # A patch can fail both checks when a later stacked patch in this series is already applied
        # on top of it (for example between fex-arm64ec and fex-wow64). Verify the stack on a temp
        # copy without touching FEX working-tree mtimes, then apply only any unapplied patches.
        python3 - "$F" "${patches[@]}" <<'PY' || {
import os, re, shutil, subprocess, sys, tempfile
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
    # Confirm reverted temp copy matches repo HEAD for every touched file.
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
            print(f"fex-patches: {p.name} already applied")
        else:
            subprocess.run(['git', '-C', str(repo), 'apply', str(p)], check=True)
            print(f"fex-patches: applied {p.name}")
PY
            echo "fex-patches: $(basename "$p") does not apply on FEX $(git -C "$F" rev-parse --short HEAD)" >&2
            exit 1
        }
        exit 0
    fi
done
