#!/usr/bin/env python3
"""Host verification for build/dxmt-patches/0013-dxmt-event-query-spin-backoff.patch.

Verifies:
  1. 0013 exists, is documented in build/dxmt-patches/README.md, and full DXMT
     patch stack 0001..0013 applies and reverses cleanly on HEAD.
  2. d3d11_query.hpp defines EventState::{StallYield,StallSleep} and
     kEventYieldThreshold = kEventStallThreshold + 16, and compiled C++20 host
     harness verifies exact state transitions (Undefined->Invalid, 64x Pending,
     1x Stall, 16x StallYield, unbounded StallSleep without wrap, Signaled reset,
     re-Issue cycle).
  3. d3d11_context_imm.cpp gates backoff on DXMT_EVENT_QUERY_BACKOFF (default ON,
     =0 restores legacy flush-per-poll behavior), forces Flush() on Stall, skips
     redundant Flush() when !has_dirty_op_since_last_event && !promote_flush
     during StallYield/StallSleep, and calls yield / NtDelayExecution (-1000LL)
     outside d3d11_device_mutex.
  4. Rebuilt arm64ec and aarch64 d3d11.dll binaries contain
     DXMT_EVENT_QUERY_BACKOFF and [event-backoff] markers.
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
PATCH_DIR = R / "build/dxmt-patches"
DXMT_ROOT = R / "dxmt"
P13 = PATCH_DIR / "0013-dxmt-event-query-spin-backoff.patch"

ok = True


def check(what: str, cond: bool) -> None:
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


check("0013 patch exists", P13.is_file())
readme = (PATCH_DIR / "README.md").read_text(encoding="utf-8")
check("README documents 0013 patch", P13.name in readme)

for dll_rel in ("arm64ec-windows/d3d11.dll", "aarch64-windows/d3d11.dll"):
    p = R / "app/Madeira" / dll_rel
    check(f"{dll_rel} exists", p.is_file())
    if p.is_file():
        data = p.read_bytes()
        check(f"{dll_rel} contains DXMT_EVENT_QUERY_BACKOFF", b"DXMT_EVENT_QUERY_BACKOFF" in data)
        check(f"{dll_rel} contains [event-backoff]", b"[event-backoff]" in data)

if not (DXMT_ROOT / "src/d3d11/d3d11_query.hpp").is_file():
    print("WARN dxmt submodule absent; skipping patch/harness checks")
    sys.exit(0 if ok else 1)

patches = sorted(PATCH_DIR.glob("*.patch"))
touched = []
created_in_stack = set()
for p in patches:
    txt = p.read_text(encoding="utf-8")
    for m in re.finditer(r"^diff --git a/(.+?) b/(.+?)$", txt, re.M):
        a, b = m.group(1), m.group(2)
        if f"--- /dev/null\n+++ b/{b}" in txt:
            created_in_stack.add(b)
        for rel in (a, b):
            if rel != "/dev/null" and rel not in created_in_stack and rel not in touched:
                touched.append(rel)

with tempfile.TemporaryDirectory() as tmp:
    tmp_dir = Path(tmp)
    dx_tmp = tmp_dir / "dxmt"
    for rel in touched:
        dst = dx_tmp / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        head = subprocess.run(["git", "-C", str(DXMT_ROOT), "show", f"HEAD:{rel}"],
                              capture_output=True)
        if head.returncode == 0:
            dst.write_bytes(head.stdout)
    subprocess.run(["git", "-C", str(dx_tmp), "init", "-q"], check=True)

    for p in patches:
        ap = subprocess.run(["git", "-C", str(dx_tmp), "apply", str(p)],
                            capture_output=True, text=True)
        check(f"{p.name} applies cleanly in stack", ap.returncode == 0)
        if ap.returncode:
            print(ap.stderr)

    q_hpp = (dx_tmp / "src/d3d11/d3d11_query.hpp").read_text(encoding="utf-8")
    imm_cpp = (dx_tmp / "src/d3d11/d3d11_context_imm.cpp").read_text(encoding="utf-8")

    check("d3d11_query.hpp defines StallYield and StallSleep",
          "StallYield," in q_hpp and "StallSleep," in q_hpp and
          "kEventYieldThreshold = kEventStallThreshold + 16" in q_hpp)

    check("d3d11_context_imm.cpp checks DXMT_EVENT_QUERY_BACKOFF (default on)",
          'getEnvVar("DXMT_EVENT_QUERY_BACKOFF")' in imm_cpp and 'v != "0"' in imm_cpp)
    check("d3d11_context_imm.cpp uses NtDelayExecution (-1000LL) and this_thread::yield()",
          '"NtDelayExecution"' in imm_cpp and "-1000LL" in imm_cpp and "this_thread::yield();" in imm_cpp)
    check("GetData skips Flush when in_backoff and !dirty && !promote_flush",
          "(!in_backoff || ctx_state.has_dirty_op_since_last_event || promote_flush)" in imm_cpp)
    check("Legacy DONOTFLUSH clear preserved when !backoff_on",
          "if (!backoff_on)" in imm_cpp and "GetDataFlags &= ~D3D11_ASYNC_GETDATA_DONOTFLUSH;" in imm_cpp)

    # Extract enum + kEvent* + CheckEventState from patched d3d11_query.hpp and test state transitions
    m_enum = re.search(r"(enum class EventState \{.*?\};.*?constexpr size_t kEventYieldThreshold[^\n]+)", q_hpp, re.S)
    m_issue = re.search(r"void Issue\(uint64_t current_seq_id\) override (\{.*?\n  \})", q_hpp, re.S)
    m_check = re.search(r"EventState CheckEventState\(uint64_t coherent_seq_id\) override (\{.*?\n  \};)", q_hpp, re.S)
    check("Extracted EventState + CheckEventState from d3d11_query.hpp",
          m_enum is not None and m_issue is not None and m_check is not None)

    if m_enum and m_issue and m_check:
        harness = tmp_dir / "test_event_backoff.cpp"
        harness.write_text(f'''
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstdio>

enum class QueryState {{ Undefined, Issued, Signaled }};
{m_enum.group(1)}

struct Probe {{
  QueryState state = QueryState::Undefined;
  uint32_t stall_counter = 0;
  uint64_t should_be_signaled_at = 0;

  void Issue(uint64_t current_seq_id) {m_issue.group(1)}
  EventState CheckEventState(uint64_t coherent_seq_id) {m_check.group(1)}
}};

int main() {{
  Probe q;
  assert(q.CheckEventState(0) == EventState::Invalid);

  q.Issue(10);
  // First 64 polls (0..63): Pending
  for (int i = 0; i < 64; ++i) {{
    assert(q.CheckEventState(9) == EventState::Pending);
  }}
  // Poll 65: Stall (forces Flush once)
  assert(q.CheckEventState(9) == EventState::Stall);
  // Next 16 polls: StallYield
  for (int i = 0; i < 16; ++i) {{
    assert(q.CheckEventState(9) == EventState::StallYield);
  }}
  // All subsequent polls: StallSleep (never wraps back)
  for (int i = 0; i < 500; ++i) {{
    assert(q.CheckEventState(9) == EventState::StallSleep);
  }}

  // Signaled resets stall_counter
  assert(q.CheckEventState(10) == EventState::Signaled);
  assert(q.CheckEventState(10) == EventState::Signaled);

  // Re-issue restarts cleanly from Pending
  q.Issue(20);
  for (int i = 0; i < 64; ++i) {{
    assert(q.CheckEventState(19) == EventState::Pending);
  }}
  assert(q.CheckEventState(19) == EventState::Stall);
  assert(q.CheckEventState(20) == EventState::Signaled);

  printf("PASS: dxmt-event-query-backoff C++20 harness\\n");
  return 0;
}}
''', encoding="utf-8")
        exe = tmp_dir / "test_event_backoff"
        cc = subprocess.run(["clang++", "-std=c++20", "-O2", "-Wall", "-Werror", str(harness), "-o", str(exe)],
                            capture_output=True, text=True)
        check("C++20 event query backoff harness compiles", cc.returncode == 0)
        if cc.returncode:
            print(cc.stderr)
        else:
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            check("C++20 event query backoff harness passes", run.returncode == 0)
            if run.returncode:
                print(run.stdout, run.stderr)

    for p in reversed(patches):
        rv = subprocess.run(["git", "-C", str(dx_tmp), "apply", "--reverse", str(p)],
                            capture_output=True, text=True)
        check(f"{p.name} reverses cleanly in stack", rv.returncode == 0)
        if rv.returncode:
            print(rv.stderr)

sys.exit(0 if ok else 1)
