#!/usr/bin/env python3
"""Host verification for lock-safe persistent Mach holds (build/wineserver/mach_ios.c)
and FEX WritePriorityMutex exclusive write-hold TEB+0x16f4 stamping (0006 patch).
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MACH_IOS = ROOT / "build/wineserver/mach_ios.c"
PATCH_0006 = ROOT / "build/fex-patches/0006-windows-fex-wpm-write-teb-stamp.patch"


def extract_between(text: str, start: str, end: str) -> str:
    s = text.index(start)
    e = text.index(end, s)
    return text[s:e]


def check_mach_ios_c() -> None:
    src = MACH_IOS.read_text(encoding="utf-8")

    # Extract ios_safe_read and the entire ml730 safe-hold block directly from mach_ios.c
    safe_read_start = src.index("static int ios_safe_read(")
    safe_read_end = src.index("\n}", safe_read_start) + 2
    safe_read_src = src[safe_read_start:safe_read_end]

    ml730_start = src.index("int ios_real_suspend_enabled(void)")
    ml730_end = src.index("\n/* ================= WoW64", ml730_start)
    ml730_src = src[ml730_start:ml730_end]

    # Sanity check invariants: permanent rpmalloc breadcrumbs +0x16d8/+0x16e0 must NOT be checked,
    # and libsystem_kernel.dylib must NOT be in the unsafe host list.
    check_fn = extract_between(ml730_src, "static int ios_rs_check_unsafe(", "\nstatic void ios_rs_backoff(")
    assert "stamps[1]" not in check_fn and "stamps[2]" not in check_fn, \
        "rpmalloc breadcrumbs stamps[1]/stamps[2] (+0x16d8/+0x16e0) must never be checked"
    assert "libsystem_kernel.dylib" not in ml730_src, \
        "libsystem_kernel.dylib must not be marked unsafe (syscall waiters are safe to hold)"
    assert "arm.__lr" not in ml730_src, \
        "arm.__lr must not be checked against ios_jit_pool_pc_is_fex"

    harness = r"""
#define _DARWIN_C_SOURCE
#include <assert.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach/mach.h>
#include <mach/mach_vm.h>
#include <mach/thread_act.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

struct thread {
    unsigned int id;
    int unix_pid;
    unsigned int unix_tid;
    uint64_t teb;
    int ios_mach_suspended;
};

static int g_mock_fex_pc_hit = 0;
static uint64_t g_mock_fex_pc = 0;

""" + safe_read_src + "\n" + ml730_src + r"""

int ios_jit_pool_pc_is_fex(uintptr_t pc) {
    return (g_mock_fex_pc_hit && pc == (uintptr_t)g_mock_fex_pc) ? 1 : 0;
}

__attribute__((noinline))
static void self_binary_marker_fn(void) {
    __asm__ volatile("" ::: "memory");
}

struct worker_ctx {
    _Alignas(16) uint8_t fake_teb[0x1800];
    _Atomic int ready;
    _Atomic int stop;
    _Atomic uint64_t ticks;
    mach_port_t mach_tid;
    int clear_after_ms;
};

static void *worker_main(void *arg) {
    struct worker_ctx *ctx = (struct worker_ctx *)arg;
    ctx->mach_tid = pthread_mach_thread_np(pthread_self());
    atomic_store_explicit(&ctx->ready, 1, memory_order_release);

    if (ctx->clear_after_ms > 0) {
        usleep((useconds_t)ctx->clear_after_ms * 1000u);
        uint64_t zero = 0;
        *(uint64_t *)(ctx->fake_teb + 0x16f8) = zero;
        atomic_thread_fence(memory_order_seq_cst);
    }

    while (!atomic_load_explicit(&ctx->stop, memory_order_acquire)) {
        atomic_fetch_add_explicit(&ctx->ticks, 1, memory_order_relaxed);
        usleep(200);
    }
    return NULL;
}

static uint64_t strip_ptr(void *p) {
    return (uint64_t)(uintptr_t)p;
}

int main(void) {
    setenv("MADEIRA_REAL_SUSPEND", "1", 1);
    assert(ios_real_suspend_enabled() == 1);

    /* 1. Test ios_rs_init_unsafe_ranges() */
    ios_rs_init_unsafe_ranges();
    assert(ios_rs_unsafe_range_count >= 5);

    struct thread t;
    memset(&t, 0, sizeof(t));
    _Alignas(16) uint8_t teb[0x1800];
    memset(teb, 0, sizeof(teb));
    t.id = 0x00e8;
    t.unix_pid = getpid();
    t.teb = (uint64_t)(uintptr_t)teb;

    uint64_t stamp = 0;
#if defined(__has_feature) && __has_feature(address_sanitizer)
    void *fn_malloc = dlsym(RTLD_DEFAULT, "malloc_zone_statistics");
    void *fn_libc = dlsym(RTLD_DEFAULT, "strftime");
    void *fn_read = dlsym(RTLD_DEFAULT, "mach_absolute_time");
#else
    void *fn_malloc = dlsym(RTLD_DEFAULT, "malloc");
    void *fn_libc = dlsym(RTLD_DEFAULT, "snprintf");
    void *fn_read = dlsym(RTLD_DEFAULT, "read");
#endif
    void *fn_pthread = dlsym(RTLD_DEFAULT, "pthread_mutex_lock");
    void *fn_getpid = dlsym(RTLD_DEFAULT, "getpid");
    assert(fn_malloc && fn_pthread && fn_libc && fn_getpid && fn_read);

    assert(ios_rs_check_unsafe(&t, strip_ptr(fn_malloc), &stamp) == IOS_RS_UNSAFE_HOST_PC);
    assert(ios_rs_check_unsafe(&t, strip_ptr(fn_pthread), &stamp) == IOS_RS_UNSAFE_HOST_PC);
    assert(ios_rs_check_unsafe(&t, strip_ptr(fn_libc), &stamp) == IOS_RS_UNSAFE_HOST_PC);
    assert(ios_rs_check_unsafe(&t, strip_ptr((void *)&self_binary_marker_fn), &stamp) == IOS_RS_UNSAFE_HOST_PC);

    /* libsystem_kernel.dylib syscall entry points and anonymous JIT/guest memory must NOT be flagged */
    assert(ios_rs_check_unsafe(&t, strip_ptr(fn_getpid), &stamp) == IOS_RS_SAFE);
    assert(ios_rs_check_unsafe(&t, strip_ptr(fn_read), &stamp) == IOS_RS_SAFE);

    void *anon = mmap(NULL, 16384, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(anon != MAP_FAILED);
    assert(ios_rs_check_unsafe(&t, (uint64_t)(uintptr_t)anon + 64, &stamp) == IOS_RS_SAFE);
    munmap(anon, 16384);

    /* 2. Test TEB stamps and FEX PC checks */
    assert(ios_rs_check_unsafe(&t, 0x7010000000ULL, &stamp) == IOS_RS_SAFE && stamp == 0);

    /* Permanent rpmalloc breadcrumbs (+0x16d8, +0x16e0) and upper bytes of +0x1700 must be ignored */
    *(uint64_t *)(teb + 0x16d8) = 0xdeadbeef1111ULL;
    *(uint64_t *)(teb + 0x16e0) = 0xdeadbeef2222ULL;
    *(uint64_t *)(teb + 0x1700) = 0x1122334455667700ULL; /* byte 0 == 0 */
    assert(ios_rs_check_unsafe(&t, 0x7010000000ULL, &stamp) == IOS_RS_SAFE);

    /* +0x16d0 unpub-compile depth */
    *(uint64_t *)(teb + 0x16d0) = 1;
    assert(ios_rs_check_unsafe(&t, 0, &stamp) == IOS_RS_UNSAFE_FEX_LOCK && stamp == 1);
    *(uint64_t *)(teb + 0x16d0) = 0;

    /* +0x16e8 CodeBufferWriteMutex */
    *(uint64_t *)(teb + 0x16e8) = 0x7c00001000ULL;
    assert(ios_rs_check_unsafe(&t, 0, &stamp) == IOS_RS_UNSAFE_FEX_LOCK && stamp == 0x7c00001000ULL);
    *(uint64_t *)(teb + 0x16e8) = 0;

    /* +0x16f0 shared depth */
    *(uint32_t *)(teb + 0x16f0) = 2;
    assert(ios_rs_check_unsafe(&t, 0, &stamp) == IOS_RS_UNSAFE_FEX_LOCK && stamp != 0);
    *(uint32_t *)(teb + 0x16f0) = 0;

    /* +0x16f4 write depth (new FEX patch 0006) */
    *(uint32_t *)(teb + 0x16f4) = 1;
    assert(ios_rs_check_unsafe(&t, 0, &stamp) == IOS_RS_UNSAFE_FEX_LOCK && stamp != 0);
    *(uint32_t *)(teb + 0x16f4) = 0;

    /* +0x16f8 WPM shared mutex address */
    *(uint64_t *)(teb + 0x16f8) = 0x7c31ce0108ULL;
    assert(ios_rs_check_unsafe(&t, 0, &stamp) == IOS_RS_UNSAFE_FEX_LOCK && stamp == 0x7c31ce0108ULL);
    *(uint64_t *)(teb + 0x16f8) = 0;

    /* +0x1700 byte 0 NotifyReadFile flag */
    *(uint8_t *)(teb + 0x1700) = 1;
    assert(ios_rs_check_unsafe(&t, 0, &stamp) == IOS_RS_UNSAFE_FEX_LOCK && stamp == 1);
    *(uint64_t *)(teb + 0x1700) = 0;

    /* FEX module PC */
    g_mock_fex_pc_hit = 1;
    g_mock_fex_pc = 0x132ee1e2cULL;
    assert(ios_rs_check_unsafe(&t, g_mock_fex_pc, &stamp) == IOS_RS_UNSAFE_FEX_PC);
    g_mock_fex_pc_hit = 0;

    /* 3. Live thread retry -> clears stamp -> hold succeeds */
    struct worker_ctx w1;
    memset(&w1, 0, sizeof(w1));
    *(uint64_t *)(w1.fake_teb + 0x16f8) = 0x7c31ce0108ULL;
    w1.clear_after_ms = 4;

    pthread_t p1;
    assert(pthread_create(&p1, NULL, worker_main, &w1) == 0);
    while (!atomic_load_explicit(&w1.ready, memory_order_acquire)) sched_yield();

    struct thread tw1 = { .id = 0x0164, .unix_pid = getpid(), .unix_tid = w1.mach_tid,
                          .teb = (uint64_t)(uintptr_t)w1.fake_teb, .ios_mach_suspended = 0 };
    assert(ios_thread_mach_hold(&tw1) == 1);
    assert(tw1.ios_mach_suspended == 1);
    assert(rs_retries > 0);
    assert(rs_deferred_ok == 1);
    assert(ios_thread_mach_release(&tw1) == 1);
    assert(tw1.ios_mach_suspended == 0);

    atomic_store_explicit(&w1.stop, 1, memory_order_release);
    pthread_join(p1, NULL);

    /* 4. Live thread keeps permanent write stamp -> deferred skip without deadlock */
    struct worker_ctx w2;
    memset(&w2, 0, sizeof(w2));
    *(uint32_t *)(w2.fake_teb + 0x16f4) = 1;
    w2.clear_after_ms = 0;

    pthread_t p2;
    assert(pthread_create(&p2, NULL, worker_main, &w2) == 0);
    while (!atomic_load_explicit(&w2.ready, memory_order_acquire)) sched_yield();

    struct thread tw2 = { .id = 0x00e8, .unix_pid = getpid(), .unix_tid = w2.mach_tid,
                          .teb = (uint64_t)(uintptr_t)w2.fake_teb, .ios_mach_suspended = 0 };
    unsigned int prev_skips = rs_deferred_skip;
    assert(ios_thread_mach_hold(&tw2) == 0);
    assert(tw2.ios_mach_suspended == 0);
    assert(rs_deferred_skip == prev_skips + 1);

    /* Verify worker thread was resumed and continues making progress */
    uint64_t t0 = atomic_load_explicit(&w2.ticks, memory_order_relaxed);
    usleep(3000);
    uint64_t t1 = atomic_load_explicit(&w2.ticks, memory_order_relaxed);
    assert(t1 > t0);

    /* Verify ios_hold_deferred_thread handshake avoids a second 31ms wait */
    ios_hold_deferred_thread = &tw2;
    unsigned int retries_before = rs_retries;
    assert(ios_thread_mach_hold(&tw2) == 0);
    assert(ios_hold_deferred_thread == NULL);
    assert(rs_retries == retries_before);

    atomic_store_explicit(&w2.stop, 1, memory_order_release);
    pthread_join(p2, NULL);

    puts("PASS: lock-safe Mach hold ranges, TEB stamps, retry->hold, and deferred-skip verified");
    return 0;
}
"""
    with tempfile.TemporaryDirectory(prefix="madeira-safe-hold-") as td:
        td_path = Path(td)
        c_file = td_path / "test.c"
        c_file.write_text(harness, encoding="utf-8")
        for label, san in (("asan+ubsan", "address,undefined"), ("ubsan", "undefined")):
            exe = td_path / f"test-{label}"
            subprocess.run(
                ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", f"-fsanitize={san}",
                 str(c_file), "-lpthread", "-o", str(exe)],
                check=True,
            )
            res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
            print(f"[{label}] {res.stdout}", end="")


def check_fex_patch_0006() -> None:
    assert PATCH_0006.is_file(), f"Missing patch: {PATCH_0006}"
    head_hdr = subprocess.check_output(
        ["git", "-C", str(ROOT / "FEX"), "show", "HEAD:FEXCore/include/FEXCore/Utils/WritePriorityMutex.h"]
    )
    with tempfile.TemporaryDirectory(prefix="madeira-fex-0006-") as td:
        tmp = Path(td)
        hdr = tmp / "FEXCore/include/FEXCore/Utils/WritePriorityMutex.h"
        hdr.parent.mkdir(parents=True)
        hdr.write_bytes(head_hdr)
        subprocess.run(["git", "apply", str(PATCH_0006)], cwd=tmp, check=True)
        patched = hdr.read_text(encoding="utf-8")
        acq = patched[patched.index("void NoteWriteAcquired()"):patched.index("void NoteWriteReleased()")]
        rel = patched[patched.index("void NoteWriteReleased()"):patched.index("bool IosWriterSelfShared()")]
        assert "Teb + 0x16f4" in acq and "++*reinterpret_cast<uint32_t*>(Teb + 0x16f4)" in acq
        assert "Teb + 0x16f4" in rel and "--*WriteDepth" in rel
    print("PASS: FEX patch 0006 applies cleanly and stamps TEB+0x16f4 in NoteWriteAcquired/Released")


if __name__ == "__main__":
    check_mach_ios_c()
    check_fex_patch_0006()
    sys.exit(0)
