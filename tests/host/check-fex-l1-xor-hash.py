#!/usr/bin/env python3
"""Host verification for build/fex-patches/0007-windows-fex-l1-xor-hash.patch.

Verifies:
1. Full FEX patch stack (0001..0007) applies and reverses cleanly on HEAD.
2. All 4 C++ L1 index sites in LookupCache.h use L1Index(..., ...) and no raw
   unhashed `[Address & ...]` L1 indexing remains.
3. All 4 ARM64 JIT/Dispatcher L1 lookup/fill sites fold `(RIP >> L1HashShift)`
   via `eor` before `and_` with pre-scaled `L1Mask`, and the L2-hit fill in
   Dispatcher.cpp preserves `TMP4` (HostCode) and `RipReg` (TMP3).
4. Compiled C++20 harness extracted from patched LookupCache.h proves bit-exact
   byte-offset parity with the ARM64 instruction sequence across all dynamic L1
   sizes (8K..128K entries) and zero aliasing across 2MB-spaced guest regions.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
PATCH_DIR = R / "build/fex-patches"
FEX_DIR = R / "FEX"
P07 = PATCH_DIR / "0007-windows-fex-l1-xor-hash.patch"

ok = True


def check(what, cond):
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


check("0007 patch exists", P07.is_file())
readme = (PATCH_DIR / "README.md").read_text(encoding="utf-8")
check("README documents 0007 patch", P07.name in readme)

if not (FEX_DIR / "FEXCore/Source/Interface/Core/LookupCache.h").is_file():
    print("WARN FEX submodule absent; skipping FEX stack & harness checks")
    sys.exit(0 if ok else 1)

patches = sorted(PATCH_DIR.glob("*.patch"))
touched = []
for p in patches:
    for m in re.finditer(r"^diff --git a/(.+?) b/(.+?)$", p.read_text(encoding="utf-8"), re.M):
        for rel in (m.group(1), m.group(2)):
            if rel != "/dev/null" and rel not in touched:
                touched.append(rel)

with tempfile.TemporaryDirectory() as tmp:
    tmp_dir = Path(tmp)
    fex_tmp = tmp_dir / "FEX"
    for rel in touched:
        dst = fex_tmp / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        head = subprocess.run(["git", "-C", str(FEX_DIR), "show", f"HEAD:{rel}"],
                              capture_output=True, check=True)
        dst.write_bytes(head.stdout)
    subprocess.run(["git", "-C", str(fex_tmp), "init", "-q"], check=True)

    for p in patches:
        ap = subprocess.run(["git", "-C", str(fex_tmp), "apply", str(p)],
                            capture_output=True, text=True)
        check(f"{p.name} applies cleanly in stack", ap.returncode == 0)
        if ap.returncode:
            print(ap.stderr)

    lc_h = (fex_tmp / "FEXCore/Source/Interface/Core/LookupCache.h").read_text(encoding="utf-8")
    disp = (fex_tmp / "FEXCore/Source/Interface/Core/Dispatcher/Dispatcher.cpp").read_text(encoding="utf-8")
    br = (fex_tmp / "FEXCore/Source/Interface/Core/JIT/BranchOps.cpp").read_text(encoding="utf-8")

    # Verify all C++ L1 index sites
    check("LookupCache.h defines L1_WAYS = 2", "constexpr static size_t L1_WAYS = 2;" in lc_h)
    check("LookupCache.h defines L1HashShift = 16", "constexpr static unsigned L1HashShift = 16;" in lc_h)
    check("LookupCache.h defines L1SetBase", "static size_t L1SetBase(uint64_t Address, uintptr_t EntriesMask)" in lc_h)
    l1_calls = re.findall(r"L1SetBase\([^)]+\)", lc_h)
    # 1 definition + 4 call sites (FindBlock, Invalidate dynamic, Invalidate static, InsertL1)
    check(f"LookupCache.h has 4 L1SetBase call/def sites ({len(l1_calls)})", len(l1_calls) == 5)
    check("CacheBlockMapping delegates L1 write to InsertL1", "InsertL1(Address, Entry.HostCode);" in lc_h)
    check("LookupCache.h has no leftover unhashed Address L1 indexing",
          "L1Pointer)[Address" not in lc_h)
    check("LookupCache.h scales L1PointerMask for 2-way sets",
          "return (L1PointerMask >> 1) << (FEXCore::ilog2(sizeof(LookupCache::LookupCacheEntry)) + 1);" in lc_h)

    # Verify all 3 Dispatcher.cpp L1 sites
    disp_eor = re.findall(r"eor\(ARMEmitter::Size::i64Bit, [^;]+LookupCache::L1HashShift\);", disp)
    check(f"Dispatcher.cpp has 3 L1HashShift eor instructions ({len(disp_eor)})", len(disp_eor) == 3)
    raw_disp_l1 = re.findall(
        r"and_\(ARMEmitter::Size::i64Bit, TMP2, TMP2, (?:RipReg|EC_CALL_CHECKER_PC_REG)",
        disp,
    )
    check("Dispatcher.cpp has no leftover unhashed L1 index and_", len(raw_disp_l1) == 0)

    # Specifically audit L2-hit L1 fill hazard: TMP4 (HostCode) & RipReg (TMP3) must not be clobbered.
    m_l2_fill = re.search(
        r"// update L1 cache(.*?)stp<ARMEmitter::IndexType::OFFSET>\(TMP4, RipReg, TMP1\);",
        disp,
        re.S,
    )
    check("Found L2-hit L1 fill block in Dispatcher.cpp", m_l2_fill is not None)
    if m_l2_fill:
        block = m_l2_fill.group(1)
        dest_regs = re.findall(r"(?:eor\([^,]+,|ldr\(|and_\([^,]+,|add\()\s*([A-Za-z0-9_.]+)", block)
        check(f"L2-hit L1 fill writes only TMP1/TMP2 ({dest_regs})",
              len(dest_regs) >= 4 and set(dest_regs).issubset({"TMP1", "TMP2"}))

    # Verify BranchOps.cpp indirect branch 2-way L1 probe
    check("BranchOps.cpp folds LookupCache::L1HashShift via TMP3 (+1 shift)",
          "eor(ARMEmitter::Size::i64Bit, TMP3, RipReg, RipReg, ARMEmitter::ShiftType::LSR, LookupCache::L1HashShift);" in br
          and "and_(ARMEmitter::Size::i64Bit, TMP2, TMP2, TMP3, ARMEmitter::ShiftType::LSL, FEXCore::ilog2(sizeof(LookupCache::LookupCacheEntry)) + 1);" in br)
    raw_br_l1 = re.findall(r"and_\(ARMEmitter::Size::i64Bit, TMP2, TMP2, RipReg", br)
    check("BranchOps.cpp has no leftover unhashed L1 index and_", len(raw_br_l1) == 0)

    # Extract L1HashShift + L1SetBase directly from patched LookupCache.h and run C++20 verification
    m_slice = re.search(
        r"(constexpr static unsigned L1HashShift.*?static size_t L1SetBase\([^\)]*\)\s*\{[^}]+\})",
        lc_h,
        re.S,
    )
    check("Extracted L1HashShift/L1SetBase slice from LookupCache.h", m_slice is not None)
    if m_slice:
        harness = tmp_dir / "test_l1_hash.cpp"
        harness.write_text(f'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <unordered_set>

struct Probe {{
  {m_slice.group(1)}
}};

static uint64_t arm64_byte_offset(uint64_t rip, uint64_t l1_mask_prescaled) {{
  uint64_t tmp = rip ^ (rip >> Probe::L1HashShift);
  return ((tmp << 5) & l1_mask_prescaled);
}}

int main() {{
  // 1. Parity across every L1 size from 8K (MIN_L1_ENTRIES) to 128K (MAX_L1_ENTRIES)
  const uint64_t addrs[] = {{
    0x0ULL,
    0x40001234ULL,
    0x180000000ULL,
    0x180020000ULL,
    0x180200000ULL,
    0x7ff6abc12340ULL,
    0x7ff6abc12340ULL ^ (1ULL << 16),
    0xffff800000010000ULL,
  }};
  for (unsigned shift = 13; shift <= 17; ++shift) {{
    uint64_t entries = 1ULL << shift;
    uint64_t mask = entries - 1;
    uint64_t scaled_mask = (mask >> 1) << 5;
    for (uint64_t a : addrs) {{
      uint64_t cpp_off = Probe::L1SetBase(a, mask) * 16ULL;
      uint64_t jit_off = arm64_byte_offset(a, scaled_mask);
      assert(cpp_off == jit_off);
      assert(cpp_off + 16ULL < entries * 16ULL);
    }}
  }}

  // 2. Zero set collisions across 16 consecutive 2MB-spaced regions at 128K entries
  const uint64_t max_mask = (128ULL * 1024ULL) - 1ULL;
  std::unordered_set<uint64_t> sets;
  for (uint64_t i = 0; i < 16; ++i) {{
    uint64_t addr = 0x180000000ULL + i * 0x200000ULL + 0x1230ULL;
    size_t base = Probe::L1SetBase(addr, max_mask);
    assert(sets.insert(base).second);
  }}

  // 3. Zero set collisions across 16 consecutive 1MB-spaced regions
  sets.clear();
  for (uint64_t i = 0; i < 16; ++i) {{
    uint64_t addr = 0x7ff600000000ULL + i * (1ULL << 20);
    assert(sets.insert(Probe::L1SetBase(addr, max_mask)).second);
  }}
  printf("PASS: l1-xor-hash C++20 harness (2-way)\\n");
  return 0;
}}
''', encoding="utf-8")
        exe = tmp_dir / "test_l1_hash"
        cc = subprocess.run(["clang++", "-std=c++20", "-O2", "-Wall", "-Werror", str(harness), "-o", str(exe)],
                            capture_output=True, text=True)
        check("C++20 L1 hash harness compiles", cc.returncode == 0)
        if cc.returncode:
            print(cc.stderr)
        else:
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            check("C++20 L1 hash harness passes", run.returncode == 0)
            if run.returncode:
                print(run.stdout, run.stderr)

    # Reverse all patches in stack and confirm exact restoration to HEAD
    for p in reversed(patches):
        rv = subprocess.run(["git", "-C", str(fex_tmp), "apply", "--reverse", str(p)],
                            capture_output=True, text=True)
        check(f"{p.name} reverses cleanly in stack", rv.returncode == 0)
        if rv.returncode:
            print(rv.stderr)

sys.exit(0 if ok else 1)
