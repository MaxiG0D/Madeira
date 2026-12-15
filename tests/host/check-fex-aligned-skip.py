#!/usr/bin/env python3
"""Host verification for build/fex-patches/0008-windows-fex-aligned-skip.patch."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
PATCH_DIR = R / "build/fex-patches"
FEX_DIR = R / "FEX"
P08 = PATCH_DIR / "0008-windows-fex-aligned-skip.patch"

ok = True


def check(what, cond):
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


check("0008 patch exists", P08.is_file())
readme = (PATCH_DIR / "README.md").read_text(encoding="utf-8")
check("README documents 0008 patch", P08.name in readme)

for dll_rel in ("arm64ec-windows/xtajit64.dll", "aarch64-windows/xtajit.dll"):
    p = R / "app/Madeira" / dll_rel
    check(f"{dll_rel} exists", p.is_file())
    if p.is_file():
        data = p.read_bytes()
        check(f"{dll_rel} contains MADEIRA_FEX_ALIGNED_SKIP", b"MADEIRA_FEX_ALIGNED_SKIP" in data)

if not (FEX_DIR / "Source/Windows/Common/InvalidationTracker.cpp").is_file():
    print("WARN FEX submodule absent; skipping patch apply/source checks")
    sys.exit(0 if ok else 1)

patches = sorted(PATCH_DIR.glob("*.patch"))
touched = []
for p in patches:
    for m in re.finditer(r"^diff --git a/(.+?) b/(.+?)$", p.read_text(encoding="utf-8"), re.M):
        for rel in (m.group(1), m.group(2)):
            if rel != "/dev/null" and rel not in touched:
                touched.append(rel)

with tempfile.TemporaryDirectory() as tmp:
    fex_tmp = Path(tmp) / "FEX"
    for rel in touched:
        dst = fex_tmp / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        head = subprocess.run(["git", "-C", str(FEX_DIR), "show", f"HEAD:{rel}"], capture_output=True, check=True)
        dst.write_bytes(head.stdout)
    subprocess.run(["git", "-C", str(fex_tmp), "init", "-q"], check=True)

    for p in patches:
        ap = subprocess.run(["git", "-C", str(fex_tmp), "apply", str(p)], capture_output=True, text=True)
        check(f"{p.name} applies cleanly in stack", ap.returncode == 0)
        if ap.returncode:
            print(ap.stderr)

    it_cpp = (fex_tmp / "Source/Windows/Common/InvalidationTracker.cpp").read_text(encoding="utf-8")
    check("AlignedSkipEnabled checks MADEIRA_FEX_ALIGNED_SKIP (default on)",
          'getenv("MADEIRA_FEX_ALIGNED_SKIP")' in it_cpp and "Env[0] == '0'" in it_cpp)

    idx = it_cpp.find("InvalidateAlignedInterval(")
    check("Found InvalidateAlignedInterval in InvalidationTracker.cpp", idx >= 0)
    if idx >= 0:
        fn_body = it_cpp[idx:idx + 2500]
        check("InvalidateAlignedInterval guards Address && AlignedSize && AlignedSkipEnabled()",
              "if (Address && AlignedSize && AlignedSkipEnabled())" in fn_body)
        check("InvalidateAlignedInterval prevents AlignedBase + AlignedSize overflow",
              "AlignedSize > std::numeric_limits<uint64_t>::max() - AlignedBase" in fn_body)
        check("InvalidateAlignedInterval takes std::shared_lock(IntervalsLock)",
              "std::shared_lock Lock(IntervalsLock);" in fn_body)
        check("InvalidateAlignedInterval queries XIntervals and RWXIntervals",
              "XIntervals.Intersect({AlignedBase, End})" in fn_body and
              "RWXIntervals.Intersect({AlignedBase, End})" in fn_body)
        check("InvalidateAlignedInterval checks IosSubfloorEnum on ARM64EC iOS host",
              "IosSubfloorEnum(i, &Low, &Real, &WinSize)" in fn_body)
        check("InvalidateAlignedInterval returns before InvalidateIntervalInternal when !Executable",
              "if (!Executable)" in fn_body and "return;" in fn_body
              and fn_body.find("if (!Executable)") < fn_body.find("InvalidateIntervalInternal("))

    for p in reversed(patches):
        rv = subprocess.run(["git", "-C", str(fex_tmp), "apply", "--reverse", str(p)], capture_output=True, text=True)
        check(f"{p.name} reverses cleanly in stack", rv.returncode == 0)
        if rv.returncode:
            print(rv.stderr)

sys.exit(0 if ok else 1)
