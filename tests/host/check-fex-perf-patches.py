#!/usr/bin/env python3
"""Host verification for FEX Tier 1/2 perf patches:
  - 0003-windows-arm64ec-alias-pool-direct-map.patch (IosAliasPoolDirect O(1) fast-out)
  - 0004-windows-fex-section-skip.patch (MADEIRA_FEX_SECTION_SKIP)
  - 0005-windows-fex-callret-lean.patch (MADEIRA_FEX_CALLRET_LEAN)
"""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
PATCH_DIR = R / "build/fex-patches"
FEX_DIR = R / "FEX"
ok = True


def check(what, cond):
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


p03 = PATCH_DIR / "0003-windows-arm64ec-alias-pool-direct-map.patch"
p04 = PATCH_DIR / "0004-windows-fex-section-skip.patch"
p05 = PATCH_DIR / "0005-windows-fex-callret-lean.patch"
for p in (p03, p04, p05):
    check(f"{p.name} exists", p.is_file())

p03_text = p03.read_text(encoding="utf-8")
mod_s_added = []
in_mod_s = False
for l in p03_text.splitlines():
    if l.startswith("diff --git"):
        in_mod_s = l.endswith("Module.S")
    elif in_mod_s and l.startswith("+") and not l.startswith("+++"):
        mod_s_added.append(l[1:])
regs_used = set(re.findall(r"\b(?:x|w)(?:[0-9]|[12][0-9]|30)\b", "\n".join(mod_s_added)))
check(f"0003 Module.S only uses allowed registers ({sorted(regs_used)})",
      regs_used.issubset({"x4", "x9", "x16", "x17", "x23"}))

if (FEX_DIR / "Source/Windows/ARM64EC/IosJitAlias.cpp").is_file():
    patches = sorted(PATCH_DIR.glob("*.patch"))
    touched = []
    for p in patches:
        for m in re.finditer(r"^diff --git a/(.+?) b/(.+?)$", p.read_text(), re.M):
            for rel in (m.group(1), m.group(2)):
                if rel != "/dev/null" and rel not in touched:
                    touched.append(rel)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        fex_tmp = tmp_dir / "FEX"
        for rel in touched:
            dst = fex_tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            # Read pristine HEAD version from FEX submodule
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

        inv_txt = (fex_tmp / "Source/Windows/Common/InvalidationTracker.cpp").read_text()
        jit_txt = (fex_tmp / "FEXCore/Source/Interface/Core/JIT/JIT.cpp").read_text()
        check("0004 wires MADEIRA_FEX_SECTION_SKIP and sub-floor check",
              "MADEIRA_FEX_SECTION_SKIP" in inv_txt and "IosSubfloorEnum" in inv_txt)
        check("0005 wires MADEIRA_FEX_CALLRET_LEAN in EmitEntryPoint",
              "MADEIRA_FEX_CALLRET_LEAN" in jit_txt and "SkipSuspendCheck" in jit_txt)

        # Host C++20 test harness for IosAliasPoolDirect (with 0001+0002+0003 applied)
        shutil.copy2(fex_tmp / "Source/Windows/ARM64EC/IosJitAlias.cpp", tmp_dir / "patched_alias.cpp")
        shutil.copy2(FEX_DIR / "Source/Windows/ARM64EC/IosMonoBridge.h", tmp_dir / "IosMonoBridge.h")
        (tmp_dir / "FEXCore/Utils").mkdir(parents=True)
        (tmp_dir / "FEXCore/Utils/LogManager.h").write_text(
            "#pragma once\nnamespace LogMan::Msg { template<typename... A> void EFmt(const char*, A&&...) {} }\n")
        (tmp_dir / "windows.h").write_text("#pragma once\n#include <cstdint>\n")
        (tmp_dir / "winternl.h").write_text(
            "#pragma once\nstruct FakeTEB { void* ProcessEnvironmentBlock; };\n"
            "inline FakeTEB* NtCurrentTeb() { static FakeTEB t{}; return &t; }\n")

        harness = tmp_dir / "test_pool_alias.cpp"
        harness.write_text(r'''
#define FEX_IOS_HOST 1
#include "patched_alias.cpp"
#include <cassert>
#include <cstdio>

extern "C" {
uint64_t ios_fex_rip_from_hostpc(uint64_t, uint64_t) { return 0; }
void ios_fex_mono_bridge_publish(void*) {}
void ios_fex_mono_report_armed(uint64_t, uint64_t) {}
}

struct AsmResult {
  uint64_t target;
  enum { PE_HIT, POOL_HIT, WALK_HIT, WALK_MISS } path;
};

static AsmResult asm_exit_sim(uint64_t x9) {
  uint64_t slot = (x9 >> 16) & kDirectMask;
  IosAliasEntry* pe = IosAliasDirect[slot];
  if (pe && (x9 - pe->PeBase) < pe->Size) {
    return {pe->JitBase + (x9 - pe->PeBase), AsmResult::PE_HIT};
  }
  IosAliasEntry* pool = IosAliasPoolDirect[slot];
  if (pool && (x9 - pool->JitBase) < pool->Size) {
    return {x9, AsmResult::POOL_HIT};
  }
  int n = IosAliasCount;
  for (int i = n - 1; i >= 0; i--) {
    if ((x9 - IosAliasEntries[i].PeBase) < IosAliasEntries[i].Size) {
      IosAliasDirect[slot] = &IosAliasEntries[i];
      return {IosAliasEntries[i].JitBase + (x9 - IosAliasEntries[i].PeBase), AsmResult::WALK_HIT};
    }
  }
  return {x9, AsmResult::WALK_MISS};
}

int main() {
  uint64_t pe = 0x71eb000000ULL;
  uint64_t jit = 0x148000000ULL;
  for (int i = 0; i < 160; i++) {
    BTCpu64IosAddAliasMapping(pe, jit, 0x100000);
    pe += 0x140000;
    jit += 0x110000;
  }

  // COM vtable calls directly into JIT-pool copies (e.g. d3d11, dxgi, xaudio2)
  uint64_t com_pool_targets[4] = {
      0x148000000ULL + 0x1234,
      0x148000000ULL + 25 * 0x110000ULL + 0x4560,
      0x148000000ULL + 99 * 0x110000ULL + 0x89ab,
      0x148000000ULL + 159 * 0x110000ULL + 0xcdef,
  };
  for (int r = 0; r < 5000; r++) {
    uint64_t addr = com_pool_targets[r & 3];
    auto res = asm_exit_sim(addr);
    assert(res.path == AsmResult::POOL_HIT);
    assert(res.target == addr);
    assert(IosJitTranslate(addr) == addr);
  }
  assert(IosJitReverseTranslate(com_pool_targets[1]) == 0x71eb000000ULL + 25 * 0x140000ULL + 0x4560);

  // PE call targets still hit PE_HIT and translate to pool
  uint64_t pe_addr = 0x71eb000000ULL + 25 * 0x140000ULL + 0x4560;
  auto pe_res = asm_exit_sim(pe_addr);
  assert(pe_res.path == AsmResult::PE_HIT);
  assert(pe_res.target == com_pool_targets[1]);

  // Retiring an entry via JIT-range overlap clears both IosAliasDirect and IosAliasPoolDirect
  uint64_t dead_pool = 0x148000000ULL + 25 * 0x110000ULL;
  uint64_t new_pe = 0x7250000000ULL;
  BTCpu64IosAddAliasMapping(new_pe, dead_pool + 0x40000, 0x80000);
  // First 256 KB of dead_pool was retired -> must NOT hit POOL_HIT anymore
  auto retired_res = asm_exit_sim(dead_pool + 0x100);
  assert(retired_res.path == AsmResult::WALK_MISS);
  assert(IosJitReverseTranslate(dead_pool + 0x100) == dead_pool + 0x100);
  // Old PE address for retired entry must also miss cleanly
  auto old_pe_res = asm_exit_sim(pe_addr);
  assert(old_pe_res.path == AsmResult::WALK_MISS);
  assert(old_pe_res.target == pe_addr);
  // New overlapping entry works in both directions
  auto new_pool = dead_pool + 0x40000 + 0x200;
  assert(asm_exit_sim(new_pool).path == AsmResult::POOL_HIT);
  assert(IosJitReverseTranslate(new_pool) == new_pe + 0x200);
  assert(asm_exit_sim(new_pe + 0x200).target == new_pool);

  std::printf("pool alias cache harness ok\n");
  return 0;
}
''')
        cxx = shutil.which("clang++") or shutil.which("c++") or shutil.which("g++")
        exe = tmp_dir / "test_pool_alias"
        b = subprocess.run([cxx, "-std=c++20", "-O2", "-Wall", "-Werror", "-I", str(tmp_dir),
                            str(harness), "-o", str(exe)], capture_output=True, text=True)
        check("IosAliasPoolDirect host harness compiles cleanly with -Wall -Werror", b.returncode == 0)
        if b.returncode:
            print(b.stderr[-2000:])
        else:
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            print(run.stdout.strip())
            check("IosAliasPoolDirect host tests pass", run.returncode == 0)

dll64 = R / "app/Madeira/arm64ec-windows/xtajit64.dll"
dll32 = R / "app/Madeira/aarch64-windows/xtajit.dll"
if dll64.is_file():
    raw64 = dll64.read_bytes()
    check("xtajit64.dll contains MADEIRA_FEX_SECTION_SKIP", b"MADEIRA_FEX_SECTION_SKIP" in raw64)
    check("xtajit64.dll contains MADEIRA_FEX_CALLRET_LEAN", b"MADEIRA_FEX_CALLRET_LEAN" in raw64)
    if shutil.which("objdump"):
        out = subprocess.run(["objdump", "-t", str(dll64)], capture_output=True, text=True)
        check("xtajit64.dll contains IosAliasPoolDirect", "IosAliasPoolDirect" in out.stdout)
if dll32.is_file():
    raw32 = dll32.read_bytes()
    check("xtajit.dll contains MADEIRA_FEX_SECTION_SKIP", b"MADEIRA_FEX_SECTION_SKIP" in raw32)

print("PASS: fex-perf-patches" if ok else "FAILED: fex-perf-patches")
sys.exit(0 if ok else 1)
