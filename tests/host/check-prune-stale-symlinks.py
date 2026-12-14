#!/usr/bin/env python3
"""Host tests verifying WineProcessBridge prunes dangling old-bundle symlinks safely."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
BRIDGE_PATH = ROOT / "app/Madeira/WineProcessBridge.m"


def extract_helper(src: str) -> str:
    m = re.search(
        r"(static int madeira_prune_stale_bundle_symlinks\(const char \*dir_path, const char \*label\)\s*\{.*?\n\})",
        src,
        re.DOTALL,
    )
    if not m:
        raise AssertionError("madeira_prune_stale_bundle_symlinks definition not found in WineProcessBridge.m")
    return m.group(1)


def main() -> int:
    src = BRIDGE_PATH.read_text(encoding="utf-8")
    helper_code = extract_helper(src)

    assert 'madeira_prune_stale_bundle_symlinks(farmDir.fileSystemRepresentation, "syswow64");' in src, (
        "missing syswow64 prune call"
    )
    assert 'madeira_prune_stale_bundle_symlinks(sys32Dir.fileSystemRepresentation, "system32");' in src, (
        "missing system32 prune call"
    )
    assert 'madeira_prune_stale_bundle_symlinks(farmDir.fileSystemRepresentation, farms[i].farm);' in src, (
        "missing sysx64/sysaa64 prune call"
    )
    print("PASS: WineProcessBridge.m defines and invokes madeira_prune_stale_bundle_symlinks in all 3 DLL farms")

    c_test = f"""
#include <assert.h>
#include <dirent.h>
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

{helper_code}

static int exists_lstat(const char *p) {{
    struct stat st;
    return lstat(p, &st) == 0;
}}

int main(int argc, char **argv) {{
    assert(argc == 2);
    const char *root = argv[1];

    char bundle_dll[PATH_MAX], farm[PATH_MAX];
    char dead_bundle[PATH_MAX], live_bundle[PATH_MAX], regular_file[PATH_MAX], non_bundle_dead[PATH_MAX];

    snprintf(bundle_dll, sizeof(bundle_dll), "%s/Madeira.app/arm64ec-windows/wldap32.dll", root);
    snprintf(farm, sizeof(farm), "%s/farm", root);
    snprintf(dead_bundle, sizeof(dead_bundle), "%s/WLDAP32.dll", farm);
    snprintf(live_bundle, sizeof(live_bundle), "%s/wldap32_live.dll", farm);
    snprintf(regular_file, sizeof(regular_file), "%s/d3dx9_43.dll", farm);
    snprintf(non_bundle_dead, sizeof(non_bundle_dead), "%s/non_bundle_dead.dll", farm);

    assert(symlink("/private/var/containers/Bundle/Application/OLD-UUID/Madeira.app/arm64ec-windows/WLDAP32.dll",
                   dead_bundle) == 0);
    assert(symlink(bundle_dll, live_bundle) == 0);
    assert(symlink("/nonexistent/user/foo.dll", non_bundle_dead) == 0);

    FILE *f = fopen(regular_file, "wb");
    assert(f != NULL);
    fwrite("MZ", 1, 2, f);
    fclose(f);

    int pruned = madeira_prune_stale_bundle_symlinks(farm, "sysx64");
    assert(pruned == 1);
    assert(!exists_lstat(dead_bundle));
    assert(exists_lstat(live_bundle));
    assert(exists_lstat(regular_file));
    assert(exists_lstat(non_bundle_dead));
    return 0;
}}
"""

    with tempfile.TemporaryDirectory(prefix="madeira-prune-test-") as tmp:
        t = Path(tmp)
        live_dll = t / "Madeira.app/arm64ec-windows/wldap32.dll"
        live_dll.parent.mkdir(parents=True)
        live_dll.write_bytes(b"MZ-test")
        (t / "farm").mkdir()

        c_path = t / "harness.c"
        bin_path = t / "harness"
        c_path.write_text(c_test, encoding="utf-8")
        subprocess.run(["cc", "-Wall", "-Werror", str(c_path), "-o", str(bin_path)], check=True)
        subprocess.run([str(bin_path), str(t)], check=True)

    print("PASS: madeira_prune_stale_bundle_symlinks host C harness checks (pruned=1, kept live/regular/non-bundle)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
