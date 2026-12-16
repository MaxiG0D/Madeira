#!/usr/bin/env python3
"""Host verification for build/fex-patches/0009-windows-fex-l1-2way-and-lean-cb.patch."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
PATCH_DIR = R / "build/fex-patches"
FEX_DIR = R / "FEX"
P09 = PATCH_DIR / "0009-windows-fex-l1-2way-and-lean-cb.patch"

ok = True


def check(what, cond):
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


check("0009 patch exists", P09.is_file())
readme = (PATCH_DIR / "README.md").read_text(encoding="utf-8")
check("README documents 0009 patch", P09.name in readme)

xt64 = R / "app/Madeira/arm64ec-windows/xtajit64.dll"
check("xtajit64.dll exists", xt64.is_file())
if xt64.is_file():
    data = xt64.read_bytes()
    check("xtajit64.dll contains MADEIRA_FEX_CB_DIAG", b"MADEIRA_FEX_CB_DIAG" in data)
    check("xtajit64.dll contains ways= log marker", b"ways=" in data)

if not (FEX_DIR / "FEXCore/Source/Interface/Core/LookupCache.h").is_file():
    print("WARN FEX submodule absent; skipping patch/harness checks")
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
        head = subprocess.run(["git", "-C", str(FEX_DIR), "show", f"HEAD:{rel}"], capture_output=True, check=True)
        dst.write_bytes(head.stdout)
    subprocess.run(["git", "-C", str(fex_tmp), "init", "-q"], check=True)

    for p in patches:
        ap = subprocess.run(["git", "-C", str(fex_tmp), "apply", str(p)], capture_output=True, text=True)
        check(f"{p.name} applies cleanly in stack", ap.returncode == 0)
        if ap.returncode:
            print(ap.stderr)

    lc_h = (fex_tmp / "FEXCore/Source/Interface/Core/LookupCache.h").read_text(encoding="utf-8")
    lc_cpp = (fex_tmp / "FEXCore/Source/Interface/Core/LookupCache.cpp").read_text(encoding="utf-8")
    disp = (fex_tmp / "FEXCore/Source/Interface/Core/Dispatcher/Dispatcher.cpp").read_text(encoding="utf-8")
    br = (fex_tmp / "FEXCore/Source/Interface/Core/JIT/BranchOps.cpp").read_text(encoding="utf-8")
    core = (fex_tmp / "FEXCore/Source/Interface/Core/Core.cpp").read_text(encoding="utf-8")

    # 1. LookupCache.h / LookupCache.cpp checks
    check("LookupCache.h defines L1_WAYS = 2", "constexpr static size_t L1_WAYS = 2;" in lc_h)
    check("LookupCache.h defines L1HashShift = 16", "constexpr static unsigned L1HashShift = 16;" in lc_h)
    check("LookupCache.cpp logs ways={} with L1_WAYS", "ways={}" in lc_cpp and "LookupCache::L1_WAYS" in lc_cpp)
    check("LookupCache.h GetScaledL1PointerMask uses >> 1 and + 1 shift",
          "(L1PointerMask >> 1) << (FEXCore::ilog2(sizeof(LookupCache::LookupCacheEntry)) + 1);" in lc_h)
    check("LookupCache.h FindBlock checks Base and Base + 1",
          "L1Entries[Base].GuestCode == Address" in lc_h and "L1Entries[Base + 1].GuestCode == Address" in lc_h)
    check("LookupCache.h invalidation loops across L1_WAYS",
          "for (size_t Way = 0; Way < L1_WAYS; ++Way)" in lc_h)

    # 2. Dispatcher.cpp checks (all 3 L1 sites use 2-way probes)
    check("Dispatcher.cpp uses << (ilog2(entry)+1) at all 3 L1 sites",
          len(re.findall(r"ilog2\(sizeof\(LookupCache::LookupCacheEntry\)\) \+ 1", disp)) == 3)
    check("Dispatcher.cpp EC return checks Way0 (0) and Way1 (sizeof Entry)",
          "ldp<ARMEmitter::IndexType::OFFSET>(TMP4, TMP2, TMP1, 0);" in disp and
          "ldp<ARMEmitter::IndexType::OFFSET>(TMP4, TMP2, TMP1, sizeof(LookupCache::LookupCacheEntry));" in disp and
          disp.count("cbnz(ARMEmitter::Size::i64Bit, TMP2, &Way1)") == 1 and
          disp.count("cbnz(ARMEmitter::Size::i64Bit, TMP2, &L1Way1)") == 1)

    # 3. BranchOps.cpp keeps TMP1 intact for Way 0 probe before Way 1
    check("BranchOps.cpp probes Way 0 with TMP2, TMP3 keeping TMP1 intact, then Way 1",
          "ldp<ARMEmitter::IndexType::OFFSET>(TMP2, TMP3, TMP1, 0);" in br and
          "sub(TMP3, TMP3, RipReg.X());" in br and
          "(void)cbz(ARMEmitter::Size::i64Bit, TMP3, &SkipFullLookup);" in br and
          "ldp<ARMEmitter::IndexType::OFFSET>(TMP2, TMP1, TMP1, sizeof(LookupCache::LookupCacheEntry));" in br)

    # 4. Core.cpp POD-only MADEIRA_FEX_CB_DIAG gating (no __cxa_guard_acquire, no thread_local)
    cb_start = core.find("g_cb_diag_state")
    cb_end = core.find("CompileCode(Thread, GuestRIP, MaxInst)", cb_start)
    check("Core.cpp uses POD g_cb_diag_state in CompileBlock", cb_start > 0 and cb_end > cb_start)
    if cb_start > 0 and cb_end > cb_start:
        cb_slice = core[cb_start - 80:cb_end]
        check("Core.cpp checks MADEIRA_FEX_CB_DIAG", 'getenv("MADEIRA_FEX_CB_DIAG")' in cb_slice)
        check("Core.cpp CompileBlock avoids thread_local", "thread_local" not in cb_slice)
        check("Core.cpp CompileBlock avoids static lambda guard (__cxa_guard_acquire)",
              "static const bool" not in cb_slice)
        check("Core.cpp still drains rpm_cas_snapshot_take in lean path",
              "g_rpm_cb_ticks" in cb_slice and "rpm_cas_snapshot_take" in cb_slice)

    # 5. Extract L1SetBase + InsertL1 from LookupCache.h and run C++20 2-way cache tests
    m_hash = re.search(
        r"(constexpr static size_t L1_WAYS = 2;.*?static size_t L1SetBase\([^\)]*\)\s*\{[^}]+\})",
        lc_h,
        re.S,
    )
    m_ins = re.search(r"(void InsertL1\(uint64_t Address, uintptr_t HostCode\)\s*\{.*?\n  \})", lc_h, re.S)
    check("Extracted L1SetBase and InsertL1 from LookupCache.h", m_hash is not None and m_ins is not None)
    if m_hash and m_ins:
        harness = tmp_dir / "test_l1_2way.cpp"
        harness.write_text(f'''
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <vector>

struct LookupCacheEntry {{
  uintptr_t HostCode;
  uintptr_t GuestCode;
}};

struct Probe {{
  {m_hash.group(1)}
  std::vector<LookupCacheEntry> mem;
  uintptr_t L1Pointer = 0;
  uintptr_t L1PointerMask = 0;

  explicit Probe(size_t entries) : mem(entries, {{0, 0}}), L1Pointer(reinterpret_cast<uintptr_t>(mem.data())), L1PointerMask(entries - 1) {{}}

  uintptr_t GetScaledL1PointerMask() const {{
    return (L1PointerMask >> 1) << 5;
  }}

  uintptr_t FindL1(uint64_t Address) const {{
    auto* L1Entries = reinterpret_cast<LookupCacheEntry*>(L1Pointer);
    const size_t Base = L1SetBase(Address, L1PointerMask);
    if (L1Entries[Base].GuestCode == Address) return L1Entries[Base].HostCode;
    if (L1Entries[Base + 1].GuestCode == Address) return L1Entries[Base + 1].HostCode;
    return 0;
  }}

  void Invalidate(uint64_t Address) {{
    auto* Set = &reinterpret_cast<LookupCacheEntry*>(L1Pointer)[L1SetBase(Address, L1PointerMask)];
    for (size_t Way = 0; Way < L1_WAYS; ++Way) {{
      if (Set[Way].GuestCode == Address) {{
        Set[Way].GuestCode = 0;
      }}
    }}
  }}

  {m_ins.group(1)}
}};

static uint64_t arm64_set_byte_off(uint64_t rip, uint64_t scaled_mask) {{
  uint64_t tmp = rip ^ (rip >> Probe::L1HashShift);
  return (tmp << 5) & scaled_mask;
}}

int main() {{
  // Parity across 8K..128K entries for Way 0 (+0) and Way 1 (+16)
  for (unsigned shift = 13; shift <= 17; ++shift) {{
    size_t entries = size_t{{1}} << shift;
    Probe p(entries);
    uint64_t sm = p.GetScaledL1PointerMask();
    uint64_t set_entries = entries >> 1;
    uint64_t stride = set_entries << 1; // guaranteed same (rip ^ (rip >> 16)) & (mask >> 1) when above bit 16
    (void)stride;
    for (uint64_t rip : {{0x140001000ULL, 0x180023450ULL, 0x7ff6abc12340ULL, 0x140001000ULL + (1ULL << 16)}}) {{
      size_t base = Probe::L1SetBase(rip, p.L1PointerMask);
      assert(base % 2 == 0);
      assert(base * 16ULL == arm64_set_byte_off(rip, sm));
      assert((base + 1) * 16ULL == arm64_set_byte_off(rip, sm) + 16ULL);
    }}
  }}

  // Collision test: choose 3 addresses guaranteed to map to the exact same 2-way set in 128K-entry cache.
  // Pick a' = A + k * 2^32 with k ^ (k << 16) = 0? No: flip bits b and b+16 simultaneously so (A ^ (A >> 16)) bits < 16 are unchanged!
  Probe cache(128 * 1024);
  const uint64_t A = 0x140001234ULL;
  const uint64_t B = A ^ ((1ULL << 10) | (1ULL << 26));
  const uint64_t C = A ^ ((1ULL << 11) | (1ULL << 27));
  assert(Probe::L1SetBase(A, cache.L1PointerMask) == Probe::L1SetBase(B, cache.L1PointerMask));
  assert(Probe::L1SetBase(A, cache.L1PointerMask) == Probe::L1SetBase(C, cache.L1PointerMask));

  cache.InsertL1(A, 0xA0001);
  cache.InsertL1(B, 0xB0002);
  assert(cache.FindL1(A) == 0xA0001);
  assert(cache.FindL1(B) == 0xB0002);

  // Update Way 1 in place without duplicating or evicting Way 0
  cache.InsertL1(B, 0xB0003);
  assert(cache.FindL1(A) == 0xA0001);
  assert(cache.FindL1(B) == 0xB0003);

  // Inserting C shifts Way 0 (A) -> Way 1, C -> Way 0, evicting B
  cache.InsertL1(C, 0xC0004);
  assert(cache.FindL1(C) == 0xC0004);
  assert(cache.FindL1(A) == 0xA0001);
  assert(cache.FindL1(B) == 0);

  // Invalidate A (Way 1) and verify C (Way 0) survives
  cache.Invalidate(A);
  assert(cache.FindL1(A) == 0);
  assert(cache.FindL1(C) == 0xC0004);

  // Invalidate C (Way 0)
  cache.Invalidate(C);
  assert(cache.FindL1(C) == 0);

  printf("PASS: l1-2way C++20 harness\\n");
  return 0;
}}
''', encoding="utf-8")
        exe = tmp_dir / "test_l1_2way"
        cc = subprocess.run(["clang++", "-std=c++20", "-O2", "-Wall", "-Werror", str(harness), "-o", str(exe)],
                            capture_output=True, text=True)
        check("C++20 L1 2-way harness compiles", cc.returncode == 0)
        if cc.returncode:
            print(cc.stderr)
        else:
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            check("C++20 L1 2-way harness passes", run.returncode == 0)
            if run.returncode:
                print(run.stdout, run.stderr)

    for p in reversed(patches):
        rv = subprocess.run(["git", "-C", str(fex_tmp), "apply", "--reverse", str(p)], capture_output=True, text=True)
        check(f"{p.name} reverses cleanly in stack", rv.returncode == 0)
        if rv.returncode:
            print(rv.stderr)

sys.exit(0 if ok else 1)
