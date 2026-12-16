#!/usr/bin/env python3
"""Host verification for Winios.m stack_timer watchdog gate (MADEIRA_STACK_TIMER)
and wineserver fd_ios.c qdump_on gate (MADEIRA_LEAN_DIAG).
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
WINIOS = R / "app/Madeira/Winios/Winios.m"
FD_IOS = R / "build/wineserver/fd_ios.c"

ok = True


def check(what: str, cond: bool) -> None:
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


winios_src = WINIOS.read_text(encoding="utf-8")
fd_src = FD_IOS.read_text(encoding="utf-8")

# 1. Static verification of Winios.m stack_timer watchdog
m_timer = re.search(
    r"static dispatch_source_t stack_timer;.*?dispatch_resume\(stack_timer\);\s*\}",
    winios_src,
    re.S,
)
check("Found stack_timer block in Winios.m", m_timer is not None)
if m_timer:
    blk = m_timer.group(0)
    check("stack_timer reads MADEIRA_STACK_TIMER", 'getenv("MADEIRA_STACK_TIMER")' in blk)
    check("stack_timer checks wfz_bg_now", "wfz_bg_now" in blk)
    check("stack_timer checks madeira_frame_count()", "madeira_frame_count()" in blk)
    check("stack_timer caps dumps per stall episode (< 4)", "s_stall_dumps < 4" in blk)

decl_pos = winios_src.find("extern uint64_t madeira_frame_count(void);")
timer_pos = winios_src.find("static dispatch_source_t stack_timer;")
check("madeira_frame_count forward-declared before stack_timer",
      0 <= decl_pos < timer_pos)

# 2. Static verification of fd_ios.c qdump_on gate
m_qdump = re.search(
    r"if \(qdump_on < 0\)\s*\{.*?\}",
    fd_src,
    re.S,
)
check("Found qdump_on init block in fd_ios.c", m_qdump is not None)
if m_qdump:
    qb = m_qdump.group(0)
    check("qdump_on checks MADEIRA_DESKTOP", 'getenv("MADEIRA_DESKTOP")' in qb)
    check("qdump_on checks MADEIRA_LEAN_DIAG", 'getenv("MADEIRA_LEAN_DIAG")' in qb)
    check("qdump_on checks MADEIRA_STUCK_WAIT_SECS", 'getenv("MADEIRA_STUCK_WAIT_SECS")' in qb)
    check("qdump_on default-gates on (!lean_on || (stuck && *stuck))",
          "(!lean_on || (stuck && *stuck))" in qb)

# 3. Compiled C host harness testing both state machines
with tempfile.TemporaryDirectory(prefix="madeira-stack-gate-") as tmp:
    c_file = Path(tmp) / "test_gate.c"
    exe = Path(tmp) / "test_gate"
    c_file.write_text(r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/* Mirror Winios.m stack_timer handler exactly */
struct TimerHarness {
  bool always_dump;
  bool wfz_bg_now;
  uint64_t frames;
  uint64_t s_last_frames;
  int s_stall_dumps;
  int dumps;
};

static void timer_tick(struct TimerHarness *h) {
  if (h->always_dump) {
    h->dumps++;
    return;
  }
  if (h->wfz_bg_now) {
    h->s_stall_dumps = 0;
    return;
  }
  uint64_t cur = h->frames;
  if (cur != h->s_last_frames) {
    h->s_last_frames = cur;
    h->s_stall_dumps = 0;
    return;
  }
  if (h->s_stall_dumps < 4) {
    h->s_stall_dumps++;
    h->dumps++;
  }
}

/* Mirror fd_ios.c qdump_on formula exactly */
static int compute_qdump_on(const char *d, const char *lean, const char *stuck) {
  int lean_on = !(lean && lean[0] == '0' && !lean[1]);
  return (d && *d == '1') && (!lean_on || (stuck && *stuck));
}

int main(void) {
  /* (a) Advancing frames -> 0 dumps */
  struct TimerHarness h = { .always_dump = false };
  for (int i = 1; i <= 20; ++i) {
    h.frames = (uint64_t)i * 600ULL;
    timer_tick(&h);
  }
  assert(h.dumps == 0);

  /* (b) Freeze at current frame count -> dumps 4 times then caps at 4 */
  for (int i = 0; i < 10; ++i) {
    timer_tick(&h);
  }
  assert(h.dumps == 4);

  /* (c) Frames resume, then freeze again -> cap resets and dumps up to 4 more */
  h.frames += 1;
  timer_tick(&h);
  assert(h.dumps == 4);
  for (int i = 0; i < 6; ++i) {
    timer_tick(&h);
  }
  assert(h.dumps == 8);

  /* (d) Backgrounded (wfz_bg_now=1) -> 0 dumps and resets stall counter */
  h.wfz_bg_now = true;
  for (int i = 0; i < 5; ++i) {
    timer_tick(&h);
  }
  assert(h.dumps == 8);
  assert(h.s_stall_dumps == 0);

  /* (e) MADEIRA_STACK_TIMER=1 -> always dumps every tick even while frames advance */
  struct TimerHarness forced = { .always_dump = true };
  for (int i = 1; i <= 5; ++i) {
    forced.frames = (uint64_t)i * 60ULL;
    timer_tick(&forced);
  }
  assert(forced.dumps == 5);

  /* Truth table for fd_ios.c qdump_on */
  assert(compute_qdump_on(NULL, NULL, NULL) == 0);
  assert(compute_qdump_on("0", "0", "30") == 0);
  assert(compute_qdump_on("1", NULL, NULL) == 0);
  assert(compute_qdump_on("1", "1", NULL) == 0);
  assert(compute_qdump_on("1", "1", "") == 0);
  assert(compute_qdump_on("1", NULL, "30") == 1);
  assert(compute_qdump_on("1", "1", "30") == 1);
  assert(compute_qdump_on("1", "0", NULL) == 1);
  assert(compute_qdump_on("1", "0", "30") == 1);

  printf("PASS: winios-stack-timer-gate C harness\n");
  return 0;
}
''', encoding="utf-8")
    cc = subprocess.run(["clang", "-std=gnu11", "-O2", "-Wall", "-Werror", str(c_file), "-o", str(exe)],
                        capture_output=True, text=True)
    check("C stack_timer/qdump harness compiles", cc.returncode == 0)
    if cc.returncode:
        print(cc.stderr)
    else:
        run = subprocess.run([str(exe)], capture_output=True, text=True)
        check("C stack_timer/qdump harness passes", run.returncode == 0)
        if run.returncode:
            print(run.stdout, run.stderr)

sys.exit(0 if ok else 1)
