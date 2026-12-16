#!/usr/bin/env python3
"""Default DXMT_DYN_KEEP=1024 in DXMT DynamicBuffer
(build/dxmt-patches/0002-dxmt-dynamic-keep-default.patch).

Checks:
  - 0002 patch touches only src/dxmt/dxmt_dynamic.cpp and flips unset default 0 -> 1024;
  - When dxmt/ is checked out, verifies 0002 is cleanly applied or cleanly
    applicable without altering the working tree;
  - Extracts dynKeepFor() from the patched source, compiles a C++20 host
    harness with -Wall -Werror, and runs subprocess checks for:
      * unset DXMT_DYN_KEEP & DXMT_DYN_KEEP_KB (1024 for <=4KB, 64 for >=64KB);
      * DXMT_DYN_KEEP=0 (returns 0, restoring legacy 64-entry trim + census);
      * custom DXMT_DYN_KEEP=2048 & DXMT_DYN_KEEP_KB=1024;
      * clamping (negative -> 0, >65536 -> 65536 bounded by byte budget);
  - Verifies shipped app/Madeira/arm64ec-windows/d3d11.dll carries DXMT_DYN_KEEP
    and [dyn-keep] DXMT_DYN_KEEP=;
  - Verifies app/Madeira/ConfigCatalog.generated.swift lists env.DXMT_DYN_KEEP
    with defaultValue "1024".
"""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
patch_path = R / "build/dxmt-patches/0002-dxmt-dynamic-keep-default.patch"
patch_text = patch_path.read_text(encoding="utf-8")
ok = True


def check(what, cond):
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


files = sorted(l.split(" b/")[-1] for l in patch_text.splitlines() if l.startswith("diff --git"))
check("0002 touches only src/dxmt/dxmt_dynamic.cpp",
      files == ["src/dxmt/dxmt_dynamic.cpp"])

added = "\n".join(l[1:] for l in patch_text.splitlines() if l.startswith("+") and not l.startswith("+++"))
removed = "\n".join(l[1:] for l in patch_text.splitlines() if l.startswith("-") and not l.startswith("---"))
check("0002 flips DXMT_DYN_KEEP unset default from 0 to 2048 and KB from 4096 to 16384",
      "v.empty() ? 0 : std::strtol" in removed
      and "v.empty() ? 2048 : std::strtol" in added
      and "v.empty() ? 4096 : std::strtol" in removed
      and "v.empty() ? 16384 : std::strtol" in added)

dxmt_dir = R / "dxmt"
dyn_cpp = dxmt_dir / "src/dxmt/dxmt_dynamic.cpp"
if dyn_cpp.is_file():
    already = subprocess.run(
        ["git", "-C", str(dxmt_dir), "apply", "--reverse", "--check", str(patch_path)],
        capture_output=True).returncode == 0
    can_apply = subprocess.run(
        ["git", "-C", str(dxmt_dir), "apply", "--check", str(patch_path)],
        capture_output=True).returncode == 0
    check("0002 patch is cleanly applied or cleanly applicable on dxmt", already or can_apply)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        tmp_cpp = tmp_dir / "dxmt_dynamic.cpp"
        shutil.copy2(dyn_cpp, tmp_cpp)
        if not already:
            sub_patch = tmp_dir / "dyn.patch"
            sub_patch.write_text(patch_text.replace("src/dxmt/dxmt_dynamic.cpp", "dxmt_dynamic.cpp"),
                                 encoding="utf-8")
            ap = subprocess.run(["git", "apply", str(sub_patch)], cwd=tmp_dir,
                                capture_output=True, text=True)
            check("0002 applies cleanly to isolated dxmt_dynamic.cpp copy", ap.returncode == 0)

        src = tmp_cpp.read_text(encoding="utf-8")
        m = re.search(
            r"static uint32_t\s+dynKeepFor\(uint64_t length\)\s*\{.*?\n\}",
            src,
            re.DOTALL,
        )
        check("extracted dynKeepFor() from patched dxmt_dynamic.cpp", m is not None)
        if m:
            harness = tmp_dir / "test_dyn_keep.cpp"
            harness.write_text(f'''
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>

namespace env {{
static std::string getEnvVar(const char* name) {{
    const char* v = std::getenv(name);
    return v ? std::string(v) : std::string();
}}
}}

template <typename... Args>
static void ERR(Args&&...) {{}}

{m.group(0)}

int main(int argc, char** argv) {{
    for (int i = 1; i < argc; i++) {{
        uint64_t len = std::strtoull(argv[i], nullptr, 0);
        std::printf("%llu=%u\\n", static_cast<unsigned long long>(len), dynKeepFor(len));
    }}
    return 0;
}}
''', encoding="utf-8")
            cxx = shutil.which("clang++") or shutil.which("c++") or shutil.which("g++")
            exe = tmp_dir / "test_dyn_keep"
            b = subprocess.run([cxx, "-std=c++20", "-O2", "-Wall", "-Werror",
                                str(harness), "-o", str(exe)],
                               capture_output=True, text=True)
            check("dynKeepFor host harness compiles cleanly with -Wall -Werror", b.returncode == 0)
            if b.returncode:
                print(b.stderr[-2000:])
            else:
                def eval_lengths(env_overrides, lengths):
                    env = os.environ.copy()
                    env.pop("DXMT_DYN_KEEP", None)
                    env.pop("DXMT_DYN_KEEP_KB", None)
                    env.update(env_overrides)
                    r = subprocess.run([str(exe)] + [str(x) for x in lengths],
                                       env=env, capture_output=True, text=True, check=True)
                    return {int(k): int(v) for line in r.stdout.strip().splitlines()
                            for k, v in [line.split("=", 1)]}

                got_default = eval_lengths({}, [0, 256, 1024, 4096, 8192, 65536, 1048576])
                check("unset env defaults dynKeepFor to 2048 (<=8KB), 256 (64KB), and 64 (>=256KB)",
                      got_default == {0: 2048, 256: 2048, 1024: 2048, 4096: 2048, 8192: 2048, 65536: 256, 1048576: 64})

                got_zero = eval_lengths({"DXMT_DYN_KEEP": "0"}, [256, 65536])
                check("DXMT_DYN_KEEP=0 disables keep (returns 0)",
                      got_zero == {256: 0, 65536: 0})

                got_custom = eval_lengths({"DXMT_DYN_KEEP": "2048", "DXMT_DYN_KEEP_KB": "1024"},
                                          [256, 4096, 65536])
                check("DXMT_DYN_KEEP=2048 & DXMT_DYN_KEEP_KB=1024 respects budget & floor",
                      got_custom == {256: 2048, 4096: 256, 65536: 64})

                got_neg = eval_lengths({"DXMT_DYN_KEEP": "-5"}, [256])
                got_huge = eval_lengths({"DXMT_DYN_KEEP": "100000"}, [16, 256, 4096])
                check("dynKeepFor clamps negative to 0 and >65536 to 65536/budget",
                      got_neg == {256: 0} and got_huge == {16: 65536, 256: 65536, 4096: 4096})
else:
    print("note: dxmt submodule not checked out; patch-text checks ran")

dll = R / "app/Madeira/arm64ec-windows/d3d11.dll"
check("shipped arm64ec d3d11.dll exists", dll.is_file())
if dll.is_file():
    blob = dll.read_bytes()
    check("shipped arm64ec d3d11.dll contains DXMT_DYN_KEEP and [dyn-keep] banner",
          b"DXMT_DYN_KEEP" in blob
          and b"DXMT_DYN_KEEP_KB" in blob
          and b"[dyn-keep] DXMT_DYN_KEEP=" in blob)

catalog_path = R / "app/Madeira/ConfigCatalog.generated.swift"
catalog = catalog_path.read_text(encoding="utf-8")
m_cat = re.search(r'ConfigOption\(key:\s*"env\.DXMT_DYN_KEEP".*?\)', catalog)
check('ConfigCatalog.generated.swift lists env.DXMT_DYN_KEEP with defaultValue "2048"',
      m_cat is not None and 'defaultValue: "2048"' in m_cat.group(0))

print("PASS: dxmt-dyn-keep" if ok else "FAILED: dxmt-dyn-keep")
sys.exit(0 if ok else 1)
