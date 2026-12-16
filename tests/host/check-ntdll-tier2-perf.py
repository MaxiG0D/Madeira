#!/usr/bin/env python3
"""Host verification for Tier 2 ntdll optimizations (SRW wake elision, GetCurrentThreadId x64 fast path, QPC trim)."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]

SRW_STRESS_C = r"""
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    int16_t exclusive_waiters;
    uint16_t owners;
    int32_t shared_waiters;
} srw_lock_t;

_Static_assert(sizeof(srw_lock_t) == 8, "64-bit SRW lock must be 8 bytes");

typedef union {
    srw_lock_t s;
    int64_t l;
} srw_word_u;

/* Mock RtlWaitOnAddress / RtlWakeAddress* using 256 futex buckets like Wine. */
#define BUCKETS 256
typedef struct futex_node {
    const void *addr;
    pthread_cond_t cond;
    bool signaled;
    struct futex_node *next;
} futex_node_t;

typedef struct {
    pthread_mutex_t mu;
    futex_node_t *head;
} bucket_t;

static bucket_t buckets[BUCKETS];
static atomic_uint_fast64_t g_wake_single = 0;
static atomic_uint_fast64_t g_wake_all = 0;

static bucket_t *get_bucket(const void *addr) {
    uintptr_t v = (uintptr_t)addr;
    return &buckets[((v >> 2) ^ (v >> 10)) & (BUCKETS - 1)];
}

static bool cmp_addr(const void *addr, const void *cmp, size_t size) {
    if (size == 2) {
        return __atomic_load_n((const uint16_t *)addr, __ATOMIC_SEQ_CST) == *(const uint16_t *)cmp;
    }
    if (size == 8) {
        return __atomic_load_n((const uint64_t *)addr, __ATOMIC_SEQ_CST) == *(const uint64_t *)cmp;
    }
    assert(0 && "unsupported size");
    return false;
}

static void mock_wait_on_address(const void *addr, const void *cmp, size_t size) {
    bucket_t *b = get_bucket(addr);
    futex_node_t node;
    node.addr = addr;
    node.signaled = false;
    node.next = NULL;
    pthread_cond_init(&node.cond, NULL);

    pthread_mutex_lock(&b->mu);
    if (!cmp_addr(addr, cmp, size)) {
        pthread_mutex_unlock(&b->mu);
        pthread_cond_destroy(&node.cond);
        return;
    }
    /* Append at tail for fairness. */
    futex_node_t **pp = &b->head;
    while (*pp) pp = &(*pp)->next;
    *pp = &node;

    while (!node.signaled) {
        pthread_cond_wait(&node.cond, &b->mu);
    }
    pthread_mutex_unlock(&b->mu);
    pthread_cond_destroy(&node.cond);
}

static void mock_wake_single(const void *addr) {
    atomic_fetch_add_explicit(&g_wake_single, 1, __ATOMIC_RELAXED);
    bucket_t *b = get_bucket(addr);
    pthread_mutex_lock(&b->mu);
    futex_node_t **pp = &b->head;
    while (*pp) {
        futex_node_t *n = *pp;
        if (n->addr == addr) {
            *pp = n->next;
            n->next = NULL;
            n->signaled = true;
            pthread_cond_signal(&n->cond);
            break;
        }
        pp = &(*pp)->next;
    }
    pthread_mutex_unlock(&b->mu);
}

static void mock_wake_all(const void *addr) {
    atomic_fetch_add_explicit(&g_wake_all, 1, __ATOMIC_RELAXED);
    bucket_t *b = get_bucket(addr);
    pthread_mutex_lock(&b->mu);
    futex_node_t **pp = &b->head;
    while (*pp) {
        futex_node_t *n = *pp;
        if (n->addr == addr) {
            *pp = n->next;
            n->next = NULL;
            n->signaled = true;
            pthread_cond_signal(&n->cond);
        } else {
            pp = &(*pp)->next;
        }
    }
    pthread_mutex_unlock(&b->mu);
}

static inline int64_t srw_load(volatile int64_t *p) {
    return __atomic_load_n(p, __ATOMIC_SEQ_CST);
}

static inline int64_t srw_cmpxchg(volatile int64_t *p, int64_t n, int64_t o) {
    __atomic_compare_exchange_n(p, &o, n, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
    return o;
}

static void srw_acq_excl(srw_lock_t *lock) {
    volatile int64_t *l = (volatile int64_t *)lock;
    srw_word_u fast_new = {.s = {1, 1, 0}};
    if (srw_cmpxchg(l, fast_new.l, 0) == 0)
        return;

    __atomic_fetch_add(&lock->exclusive_waiters, 2, __ATOMIC_SEQ_CST);
    for (;;) {
        srw_word_u old, nw;
        bool wait;
        do {
            old.l = srw_load(l);
            nw = old;
            if (!old.s.owners) {
                nw.s.owners = 1;
                nw.s.exclusive_waiters -= 2;
                nw.s.exclusive_waiters |= 1;
                wait = false;
            } else {
                wait = true;
            }
        } while (srw_cmpxchg(l, nw.l, old.l) != old.l);

        if (!wait) return;
        mock_wait_on_address(&lock->owners, &nw.s.owners, sizeof(uint16_t));
    }
}

static void srw_acq_shared(srw_lock_t *lock) {
    volatile int64_t *l = (volatile int64_t *)lock;
    bool waiting = false;
    for (;;) {
        srw_word_u old, nw;
        bool wait, need_cas;
        do {
            old.l = srw_load(l);
            nw = old;
            if (!old.s.exclusive_waiters) {
                ++nw.s.owners;
                if (waiting) --nw.s.shared_waiters;
                wait = false;
                need_cas = true;
            } else {
                wait = true;
                if (!waiting) {
                    ++nw.s.shared_waiters;
                    need_cas = true;
                } else {
                    need_cas = false;
                }
            }
        } while (need_cas && srw_cmpxchg(l, nw.l, old.l) != old.l);

        if (!wait) return;
        waiting = true;
        mock_wait_on_address(lock, &nw.s, sizeof(srw_lock_t));
    }
}

static void srw_rel_excl(srw_lock_t *lock) {
    volatile int64_t *l = (volatile int64_t *)lock;
    srw_word_u old, nw;
    do {
        old.l = srw_load(l);
        nw = old;
        assert(old.s.exclusive_waiters & 1);
        nw.s.owners = 0;
        nw.s.exclusive_waiters &= ~1;
    } while (srw_cmpxchg(l, nw.l, old.l) != old.l);

    if (nw.s.exclusive_waiters)
        mock_wake_single(&lock->owners);
    else if (nw.s.shared_waiters)
        mock_wake_all(lock);
}

static void srw_rel_shared(srw_lock_t *lock) {
    volatile int64_t *l = (volatile int64_t *)lock;
    srw_word_u old, nw;
    do {
        old.l = srw_load(l);
        nw = old;
        assert(!(old.s.exclusive_waiters & 1));
        assert(old.s.owners > 0);
        --nw.s.owners;
    } while (srw_cmpxchg(l, nw.l, old.l) != old.l);

    if (!nw.s.owners && nw.s.exclusive_waiters)
        mock_wake_single(&lock->owners);
}

static bool srw_try_excl(srw_lock_t *lock) {
    volatile int64_t *l = (volatile int64_t *)lock;
    srw_word_u old, nw;
    bool ret;
    do {
        old.l = srw_load(l);
        nw = old;
        if (!old.s.owners) {
            nw.s.owners = 1;
            nw.s.exclusive_waiters |= 1;
            ret = true;
        } else {
            ret = false;
        }
    } while (srw_cmpxchg(l, nw.l, old.l) != old.l);
    return ret;
}

static bool srw_try_shared(srw_lock_t *lock) {
    volatile int64_t *l = (volatile int64_t *)lock;
    srw_word_u old, nw;
    bool ret;
    do {
        old.l = srw_load(l);
        nw = old;
        if (!old.s.exclusive_waiters) {
            ++nw.s.owners;
            ret = true;
        } else {
            ret = false;
        }
    } while (srw_cmpxchg(l, nw.l, old.l) != old.l);
    return ret;
}

static srw_lock_t g_lock = {0, 0, 0};
static atomic_int g_active_writers = 0;
static atomic_int g_active_readers = 0;
static uint64_t g_shared_counter = 0;

static void *worker(void *arg) {
    uint64_t rng = 0x9e3779b97f4a7c15ULL ^ ((uintptr_t)arg * 0xbf58476d1ce4e5b9ULL);
    for (int i = 0; i < 40000; i++) {
        rng ^= rng >> 12;
        rng ^= rng << 25;
        rng ^= rng >> 27;
        uint32_t op = (uint32_t)((rng * 0x2545F4914F6CDD1DULL) >> 60);
        if (op < 4) {
            srw_acq_excl(&g_lock);
            int w = atomic_fetch_add(&g_active_writers, 1);
            int r = atomic_load(&g_active_readers);
            assert(w == 0 && r == 0);
            g_shared_counter++;
            atomic_fetch_sub(&g_active_writers, 1);
            srw_rel_excl(&g_lock);
        } else if (op < 12) {
            srw_acq_shared(&g_lock);
            atomic_fetch_add(&g_active_readers, 1);
            assert(atomic_load(&g_active_writers) == 0);
            volatile uint64_t snap = g_shared_counter;
            (void)snap;
            atomic_fetch_sub(&g_active_readers, 1);
            srw_rel_shared(&g_lock);
        } else if (op < 14) {
            if (srw_try_excl(&g_lock)) {
                int w = atomic_fetch_add(&g_active_writers, 1);
                int r = atomic_load(&g_active_readers);
                assert(w == 0 && r == 0);
                g_shared_counter++;
                atomic_fetch_sub(&g_active_writers, 1);
                srw_rel_excl(&g_lock);
            }
        } else {
            if (srw_try_shared(&g_lock)) {
                atomic_fetch_add(&g_active_readers, 1);
                assert(atomic_load(&g_active_writers) == 0);
                atomic_fetch_sub(&g_active_readers, 1);
                srw_rel_shared(&g_lock);
            }
        }
    }
    return NULL;
}

int main(void) {
    for (int i = 0; i < BUCKETS; i++)
        pthread_mutex_init(&buckets[i].mu, NULL);

    /* 1. Uncontended fast-path check: zero wakes allowed. */
    srw_lock_t uncont = {0, 0, 0};
    for (int i = 0; i < 10000; i++) {
        srw_acq_shared(&uncont);
        srw_rel_shared(&uncont);
        srw_acq_excl(&uncont);
        srw_rel_excl(&uncont);
        assert(srw_try_shared(&uncont));
        srw_rel_shared(&uncont);
        assert(srw_try_excl(&uncont));
        srw_rel_excl(&uncont);
    }
    assert(*(int64_t *)&uncont == 0);
    assert(atomic_load(&g_wake_single) == 0);
    assert(atomic_load(&g_wake_all) == 0);

    /* 2. 8-thread stress check. */
    pthread_t th[8];
    for (int i = 0; i < 8; i++)
        assert(pthread_create(&th[i], NULL, worker, (void *)(uintptr_t)(i + 1)) == 0);
    for (int i = 0; i < 8; i++)
        pthread_join(th[i], NULL);

    assert(*(int64_t *)&g_lock == 0);
    assert(atomic_load(&g_active_writers) == 0);
    assert(atomic_load(&g_active_readers) == 0);
    uint64_t ws = atomic_load(&g_wake_single);
    uint64_t wa = atomic_load(&g_wake_all);
    printf("SRW stress OK: counter=%llu wake_single=%llu wake_all=%llu\n",
           (unsigned long long)g_shared_counter,
           (unsigned long long)ws,
           (unsigned long long)wa);
    assert(ws > 0 && wa > 0);
    return 0;
}
"""


def check_srw_stress() -> None:
    cc = shutil.which("clang") or shutil.which("cc")
    assert cc, "C compiler required for SRW stress test"
    with tempfile.TemporaryDirectory(prefix="srw-tier2-") as tmp:
        src = Path(tmp) / "srw_stress.c"
        exe = Path(tmp) / "srw_stress"
        src.write_text(SRW_STRESS_C, encoding="utf-8")
        subprocess.run([cc, "-O2", "-pthread", str(src), "-o", str(exe)], check=True)
        out = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
        print(out.stdout.strip())


def check_qpc_math() -> None:
    ticks_per_sec = 10_000_000
    samples = [
        0, 1, 2, 3, 7, 11, 12, 13, 24, 99, 100, 101, 999_999, 23_999_999, 24_000_000, 24_000_001,
        999_999_999, 1_000_000_000, 1_000_000_001,
        1 << 32, (1 << 40) + 1234567, (1 << 56) + 987654321, (1 << 61) - 1,
    ]
    for freq, fast_fn, label in (
        (24_000_000, lambda c: (c * 5) // 12, "24MHz"),
        (1_000_000_000, lambda c: c // 100, "1GHz"),
    ):
        for c in samples:
            fast = fast_fn(c)
            exact = (c // freq) * ticks_per_sec + ((c % freq) * ticks_per_sec) // freq
            assert fast == exact, f"{label} QPC mismatch at c={c}: fast={fast} != exact={exact}"
    print(f"PASS: qpc_to_ticks 24MHz & 1GHz fast paths bit-exact across {len(samples)} edge values")


def check_sources_and_binary() -> None:
    misc = (ROOT / "wine/dlls/ntdll/ntdll_misc.h").read_text(encoding="utf-8")
    assert "extern BOOL ios_qpc_hist_off;" in misc

    sync = (ROOT / "wine/dlls/ntdll/sync.c").read_text(encoding="utf-8")
    assert "LONG shared_waiters;" in sync
    assert "InterlockedCompareExchange64" in sync
    assert "if (!new.s.owners && new.s.exclusive_waiters)" in sync
    assert "else if (new.s.shared_waiters)" in sync
    assert "ios_qpc_hist_off = TRUE;" in sync
    assert "buffer[0] == '0'" in sync

    fp = (ROOT / "wine/dlls/ntdll/cs_x64_fastpath.c").read_text(encoding="utf-8")
    assert "tid_get_x64[]" in fp
    assert 'flag( L"MADEIRA_TID_X64", TRUE )' in fp
    assert 'flag( L"MADEIRA_TLS_X64", TRUE )' in fp
    assert 'flag( L"MADEIRA_CS_X64", TRUE )' in fp
    assert 'ERR( "[tid-x64] v1' in fp

    tm = (ROOT / "wine/dlls/ntdll/time.c").read_text(encoding="utf-8")
    assert "if (qpc_freq == 24000000 && c < (1ULL << 61))" in tm
    assert "if (qpc_freq == 1000000000)" in tm
    assert "if (!ios_qpc_hist_off)" in tm
    assert "NtCurrentTeb()->ClientId.UniqueThread" in tm

    pkg = (ROOT / "tools/build/package-local-ipa.py").read_text(encoding="utf-8")
    assert '"ntdll.dll"' in pkg
    ver = (ROOT / "tools/build/verify-runtime-bundle.py").read_text(encoding="utf-8")
    assert 'b"[tid-x64]"' in ver
    assert '"ntdll.dll"' in ver

    ntdll = ROOT / "app/Madeira/arm64ec-windows/ntdll.dll"
    assert ntdll.is_file(), f"missing {ntdll}"
    data = ntdll.read_bytes()
    for marker in (b"tls-jit-sync", b"[tid-x64]", b"[sync-lean]"):
        assert marker in data, f"missing marker {marker!r} in {ntdll}"
    for utf16_name in ("MADEIRA_TID_X64", "MADEIRA_TLS_X64", "MADEIRA_SYNC_LEAN"):
        assert utf16_name.encode("utf-16le") in data, f"missing UTF-16LE {utf16_name} in {ntdll}"

    fex_patch = (ROOT / "build/fex-patches/0004-windows-fex-section-skip.patch").read_text(encoding="utf-8")
    assert "!(Env && Env[0] == '0' && !Env[1])" in fex_patch
    srv = (ROOT / "build/ntdll-unix/server_ios.c").read_text(encoding="utf-8")
    assert 'ios_lean_diag = !(lean_env && strcmp(lean_env, "0") == 0);' in srv
    print(f"PASS: source anchors and rebuilt {ntdll.relative_to(ROOT)} markers verified")


def main() -> int:
    check_srw_stress()
    check_qpc_math()
    check_sources_and_binary()
    print("check-ntdll-tier2-perf: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
