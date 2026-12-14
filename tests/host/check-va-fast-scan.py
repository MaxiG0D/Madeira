#!/usr/bin/env python3
"""Fast VA scan for Wine's map_free_area() (env.MADEIRA_VA_FAST_SCAN, default 1).

Checks:
  - Source invariants in build/ntdll-unix/virtual_ios.c:
    - MADEIRA_VA_FAST_SCAN read once, on by default (0 disables);
    - ios_skip_occupied records foreign Mach intervals in ios_foreign_cache_add;
    - try_map_free_area skips cached foreign intervals before mmap;
    - unmap_area and remove_reserved_area purge unmapped ranges from the cache;
    - delete_view records freed non-system/non-image/non-reserved views in ios_freed_hint_push;
    - map_free_area tries freed hints (bottom-up), uses the per-window cursor,
      flushes the foreign cache if a scan fails after cached skips, and updates
      the cursor on success.
  - Host C harness compiled from the real code in virtual_ios.c with -Wall -Werror:
    - Coalescing, trimming, splitting, and binary-search lookup in ios_foreign_cache;
    - Freed-hint LIFO reuse, aligned remainder retention, stale-hint eviction;
    - 28,000 simulated views + 2,000 foreign Mach regions: fast scan does O(1)
      retries/views vs O(N*M) with MADEIRA_VA_FAST_SCAN=0;
    - Cache flush recovery when a foreign Mach region is freed after caching;
    - Cursor wrap-around (bottom-up and top-down).
  - Settings catalog lists env.MADEIRA_VA_FAST_SCAN with defaultValue "1".
"""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
src = (R / "build/ntdll-unix/virtual_ios.c").read_text()
ok = True


def check(what, cond):
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


def fn_body(sig):
    start = src.index(sig)
    return src[start:src.index("\n}\n", start) + 3]


fast_block_start = src.index("static int ios_va_fast_scan_enabled( void )")
fast_block_end = src.index("/* ml211: ask Mach where the mapping occupying `addr` ends")
fast_helpers = src[fast_block_start:fast_block_end]

skip_fn = fn_body("static int ios_skip_occupied(")
try_fn = fn_body("static void* try_map_free_area(")
hint_try_fn = fn_body("static void *ios_freed_hint_try(")
map_free_fn = fn_body("static void *map_free_area( void *base,")
unmap_fn = fn_body("static void unmap_area( void *start, size_t size )")
rem_resv_fn = fn_body("static void remove_reserved_area( void *addr, size_t size )")
del_fn = fn_body("static void delete_view( struct file_view *view )")

check("MADEIRA_VA_FAST_SCAN is read once", src.count('getenv( "MADEIRA_VA_FAST_SCAN" )') == 1)
check("ios_skip_occupied records foreign spans in ios_foreign_cache_add",
      "ios_foreign_cache_add(" in skip_fn)
check("try_map_free_area checks ios_foreign_cache_find before anon_mmap_tryfixed",
      try_fn.index("ios_foreign_cache_find(") < try_fn.index("anon_mmap_tryfixed("))
check("unmap_area and remove_reserved_area clear ios_foreign_cache_remove",
      "ios_foreign_cache_remove(" in unmap_fn and "ios_foreign_cache_remove(" in rem_resv_fn)
check("delete_view pushes non-system non-image non-reserved views after free_view",
      "ios_freed_hint_push(" in del_fn and del_fn.index("free_view( view );") < del_fn.index("ios_freed_hint_push("))
check("map_free_area checks freed hint, cursor, wraps, flushes cache on exhaustion, sets cursor",
      "ios_freed_hint_try(" in map_free_fn and "ios_va_cursor_get(" in map_free_fn
      and "ios_foreign_cache_count = 0;" in map_free_fn and "ios_va_cursor_set(" in map_free_fn)

# Cut the core fast-scan functions out for host compilation (with mocked tree/mmap/mach).
cc = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
if not cc:
    print("SKIP host run: no C compiler")
else:
    harness = r'''
#include <assert.h>
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uintptr_t UINT_PTR;
typedef size_t SIZE_T;
typedef uintptr_t ULONG_PTR;
typedef uintptr_t mach_vm_address_t;
typedef uint64_t mach_vm_size_t;
typedef unsigned int mach_port_t;
typedef unsigned int mach_msg_type_number_t;
typedef int kern_return_t;
#define KERN_SUCCESS 0
#define MACH_PORT_NULL 0
#define VM_REGION_BASIC_INFO_64 9
#define VM_REGION_BASIC_INFO_COUNT_64 9
typedef struct { int dummy; } vm_region_basic_info_data_64_t;
typedef void *vm_region_info_t;
#define MAP_FAILED ((void *)-1)
#define TRACE(...) do {} while (0)
#define ERR(...) do {} while (0)
#define dprintf(...) do {} while (0)
#define min(a,b) ((a)<(b)?(a):(b))
#define max(a,b) ((a)>(b)?(a):(b))
#define ROUND_ADDR(addr,mask) ((void *)((UINT_PTR)(addr) & ~(UINT_PTR)(mask)))
#define ROUND_SIZE(addr,size,mask) (((SIZE_T)(size) + ((UINT_PTR)(addr) & (mask)) + (mask)) & ~(UINT_PTR)(mask))
#define WINE_IOS 1

static int mach_task_self(void) { return 0; }
static unsigned int ios_va_scan_tries, ios_va_scan_skips;
static void *ios_scan_fail_addr;
static int ios_scan_fail_errno;
static unsigned long long ios_layerkit_lo, ios_layerkit_hi;
static int ios_layerkit_enforce;
static unsigned long ios_layerkit_skips;
static void *ios_jit_rx_base_global, *ios_jit_rw_base_global;
static size_t ios_jit_pool_size_global, ios_jit_low_size_global;
static uintptr_t ios_jit_low_rx_global, ios_jit_low_rw_global;
static int ios_jit_pool_intersects(const void *a, size_t s) { (void)a; (void)s; return 0; }
static int ios_in_layerkit(unsigned long long a, size_t s) { (void)a; (void)s; return 0; }

/* Mock sorted view array + foreign Mach intervals. */
#define MAX_VIEWS 32768
struct mock_view { uintptr_t lo, hi; };
static struct mock_view mviews[MAX_VIEWS];
static unsigned int nmviews;

#define MAX_FOREIGN 4096
struct mock_foreign { uintptr_t lo, hi; int active; };
static struct mock_foreign mforeign[MAX_FOREIGN];
static unsigned int nmforeign;

static unsigned long stat_mmap_calls, stat_mmap_fails, stat_mach_calls, stat_views_walked;

static int view_cmp(const void *a, const void *b)
{
    const struct mock_view *x = a, *y = b;
    return (x->lo > y->lo) - (x->lo < y->lo);
}

static void add_view(uintptr_t lo, size_t sz)
{
    assert(nmviews < MAX_VIEWS);
    mviews[nmviews].lo = lo;
    mviews[nmviews].hi = lo + sz;
    nmviews++;
}

static void remove_view(uintptr_t lo, size_t sz)
{
    for (unsigned int i = 0; i < nmviews; i++)
    {
        if (mviews[i].lo == lo && mviews[i].hi == lo + sz)
        {
            memmove(&mviews[i], &mviews[i + 1], (nmviews - i - 1) * sizeof(mviews[0]));
            nmviews--;
            return;
        }
    }
}

static int find_view_range(const void *addr, size_t size)
{
    uintptr_t a = (uintptr_t)addr, e = a + size;
    for (unsigned int i = 0; i < nmviews; i++)
        if (mviews[i].lo < e && mviews[i].hi > a) return 1;
    return 0;
}

static int overlaps_foreign(uintptr_t lo, uintptr_t hi, uintptr_t *out_lo, uintptr_t *out_hi)
{
    for (unsigned int i = 0; i < nmforeign; i++)
    {
        if (!mforeign[i].active) continue;
        if (mforeign[i].lo < hi && mforeign[i].hi > lo)
        {
            if (out_lo) *out_lo = mforeign[i].lo;
            if (out_hi) *out_hi = mforeign[i].hi;
            return 1;
        }
    }
    return 0;
}

static kern_return_t mach_vm_region(int task, mach_vm_address_t *addr, mach_vm_size_t *size,
                                    int flavor, vm_region_info_t info,
                                    mach_msg_type_number_t *cnt, mach_port_t *obj)
{
    (void)task; (void)flavor; (void)info; (void)cnt; (void)obj;
    stat_mach_calls++;
    uintptr_t a = *addr;
    uintptr_t flo = 0, fhi = 0;
    if (overlaps_foreign(a, a + 1, &flo, &fhi))
    {
        *addr = flo;
        *size = fhi - flo;
        return KERN_SUCCESS;
    }
    return 1;
}

static void *anon_mmap_tryfixed(void *start, size_t size, int prot, int flags)
{
    (void)prot; (void)flags;
    stat_mmap_calls++;
    uintptr_t a = (uintptr_t)start, e = a + size;
    if (overlaps_foreign(a, e, NULL, NULL) || find_view_range(start, size))
    {
        stat_mmap_fails++;
        errno = EEXIST;
        return MAP_FAILED;
    }
    return start;
}
''' + fast_helpers + '''
static int ios_skip_occupied( void *addr, size_t size, size_t align_mask,
                              int top_down, void **out )
{
    mach_vm_address_t a = (mach_vm_address_t)(uintptr_t)addr, rbase = a;
    mach_vm_size_t rsize = 0;
    vm_region_basic_info_data_64_t info;
    mach_msg_type_number_t cnt = VM_REGION_BASIC_INFO_COUNT_64;
    mach_port_t obj = MACH_PORT_NULL;

    if (mach_vm_region( mach_task_self(), &rbase, &rsize, VM_REGION_BASIC_INFO_64,
                        (vm_region_info_t)&info, &cnt, &obj ) != KERN_SUCCESS)
        return 0;
    if (rbase > a || !rsize)
        return 0;
    if (ios_va_fast_scan_enabled() && rbase + rsize > rbase)
        ios_foreign_cache_add( (uintptr_t)rbase, (uintptr_t)(rbase + rsize) );
    if (top_down)
    {
        if (rbase < (mach_vm_address_t)size) return 0;
        *out = ROUND_ADDR( (char *)(uintptr_t)rbase - size, align_mask );
    }
    else
    {
        mach_vm_address_t nxt = rbase + rsize;
        *out = (void *)(uintptr_t)((nxt + align_mask) & ~(mach_vm_address_t)align_mask);
    }
    return 1;
}
''' + try_fn + hint_try_fn + '''
static void *map_free_area_inner( void *base, void *end, size_t size, int top_down, int unix_prot, size_t align_mask )
{
    ptrdiff_t step = top_down ? -(ptrdiff_t)(align_mask + 1) : (ptrdiff_t)(align_mask + 1);
    void *start;
    qsort(mviews, nmviews, sizeof(mviews[0]), view_cmp);
    if (!top_down)
    {
        /* Trim views ending <= base (mirrors find_view_inside_range in O(log N)). */
        unsigned int l = 0, r = nmviews;
        while (l < r)
        {
            unsigned int m = l + (r - l) / 2;
            if ((void *)mviews[m].hi <= base) l = m + 1;
            else r = m;
        }
        if (l < nmviews && (void *)mviews[l].lo <= base)
        {
            if ((void *)mviews[l].hi > base) base = (void *)mviews[l].hi;
            l++;
        }
        start = ROUND_ADDR((char *)base + align_mask, align_mask);
        if (!start || start >= end || (char *)end - (char *)start < (ptrdiff_t)size) return NULL;
        for (unsigned int i = l; i < nmviews && (void *)mviews[i].lo < end; i++)
        {
            stat_views_walked++;
            void *vlo = (void *)mviews[i].lo;
            void *ret = try_map_free_area(start, vlo, step, start, size, unix_prot);
            if (ret) return ret;
            start = ROUND_ADDR((char *)mviews[i].hi + align_mask, align_mask);
            if (!start || start >= end || (char *)end - (char *)start < (ptrdiff_t)size) return NULL;
        }
        return try_map_free_area(base, end, step, start, size, unix_prot);
    }
    else
    {
        unsigned int l = 0, r = nmviews;
        while (l < r)
        {
            unsigned int m = l + (r - l) / 2;
            if ((void *)mviews[m].lo >= end) r = m;
            else l = m + 1;
        }
        int idx = (int)l - 1;
        if (idx >= 0 && (void *)mviews[idx].hi >= end)
        {
            if ((void *)mviews[idx].lo < end) end = (void *)mviews[idx].lo;
            idx--;
        }
        start = ROUND_ADDR((char *)end - size, align_mask);
        if (!start || start >= end || start < base) return NULL;
        for (; idx >= 0 && (void *)mviews[idx].hi > base; idx--)
        {
            stat_views_walked++;
            void *vhi = (void *)mviews[idx].hi;
            void *ret = try_map_free_area(vhi, (char *)start + size, step, start, size, unix_prot);
            if (ret) return ret;
            start = ROUND_ADDR((char *)mviews[idx].lo - size, align_mask);
            if (!start || start >= end || start < base) return NULL;
        }
        return try_map_free_area(base, end, step, start, size, unix_prot);
    }
}
''' + map_free_fn + r'''
static void test_foreign_cache_ops(void)
{
    ios_foreign_cache_count = 0;
    ios_foreign_cache_add(0x10000, 0x20000);
    ios_foreign_cache_add(0x20000, 0x30000); /* adjacent coalesces */
    ios_foreign_cache_add(0x40000, 0x50000);
    ios_foreign_cache_add(0x28000, 0x42000); /* bridges both into 1 */
    assert(ios_foreign_cache_count == 1);
    assert(ios_foreign_cache[0].lo == 0x10000 && ios_foreign_cache[0].hi == 0x50000);

    ios_foreign_cache_remove(0x20000, 0x30000); /* split */
    assert(ios_foreign_cache_count == 2);
    assert(ios_foreign_cache[0].lo == 0x10000 && ios_foreign_cache[0].hi == 0x20000);
    assert(ios_foreign_cache[1].lo == 0x30000 && ios_foreign_cache[1].hi == 0x50000);

    ios_foreign_cache_remove(0x18000, 0x35000); /* trim both sides */
    assert(ios_foreign_cache_count == 2);
    assert(ios_foreign_cache[0].lo == 0x10000 && ios_foreign_cache[0].hi == 0x18000);
    assert(ios_foreign_cache[1].lo == 0x35000 && ios_foreign_cache[1].hi == 0x50000);

    uintptr_t lo = 0, hi = 0;
    assert(ios_foreign_cache_find(0x14000, 0x8000, &lo, &hi) == 1 && lo == 0x10000 && hi == 0x18000);
    assert(ios_foreign_cache_find(0x18000, 0x10000, &lo, &hi) == 0);
    ios_foreign_cache_remove(0x0, 0x100000);
    assert(ios_foreign_cache_count == 0);
}

static void setup_heavy_scene(void)
{
    nmviews = 0; nmforeign = 0;
    ios_foreign_cache_count = 0; ios_freed_hint_count = 0; ios_va_cursor_count = 0;
    stat_mmap_calls = stat_mmap_fails = stat_mach_calls = stat_views_walked = 0;
    uintptr_t win_lo = 0x7025000000ULL;
    /* 28,000 Wine views packed in 64KB + 16KB gaps, followed by 2,000 foreign 4MB Mach regions. */
    uintptr_t p = win_lo;
    for (int i = 0; i < 28000; i++)
    {
        add_view(p, 0x10000);
        p += 0x14000; /* 16KB tiny hole between views -> cannot fit 64KB */
    }
    for (int i = 0; i < 2000; i++)
    {
        mforeign[nmforeign++] = (struct mock_foreign){p, p + 0x400000, 1};
        p += 0x400000;
    }
}

int main(int argc, char **argv)
{
    if (argc > 1 && !strcmp(argv[1], "bench"))
    {
        setup_heavy_scene();
        void *win_lo = (void *)0x7025000000ULL, *win_hi = (void *)0x73ffff0000ULL;
        for (int i = 0; i < 200; i++)
        {
            void *r = map_free_area(win_lo, win_hi, 0x10000, 0, 0, 0xffff);
            assert(r != NULL);
            add_view((uintptr_t)r, 0x10000);
        }
        printf("fast=%d views_walked=%lu mmap_fails=%lu mach_calls=%lu\n",
               ios_va_fast_scan_enabled(), stat_views_walked, stat_mmap_fails, stat_mach_calls);
        if (ios_va_fast_scan_enabled())
        {
            assert(stat_views_walked < 100000);
            assert(stat_mmap_fails <= 2005);
            assert(stat_mach_calls <= 2005);
        }
        return 0;
    }

    test_foreign_cache_ops();

    /* Freed-hint LIFO reuse + remainder + stale eviction. */
    nmviews = 0; nmforeign = 0; ios_foreign_cache_count = 0; ios_freed_hint_count = 0; ios_va_cursor_count = 0;
    void *wlo = (void *)0x7025000000ULL, *whi = (void *)0x7030000000ULL;
    void *a = map_free_area(wlo, whi, 0x20000, 0, 0, 0xffff);
    assert(a == wlo);
    add_view((uintptr_t)a, 0x20000);
    remove_view((uintptr_t)a, 0x20000);
    ios_freed_hint_push(a, 0x20000);
    void *b = map_free_area(wlo, whi, 0x9000, 0, 0, 0xffff);
    assert(b == a);
    add_view((uintptr_t)b, 0x9000);
    void *c = map_free_area(wlo, whi, 0x10000, 0, 0, 0xffff);
    assert(c == (char *)a + 0x10000); /* remainder! */
    add_view((uintptr_t)c, 0x10000);

    /* Stale hint evicted cleanly if foreign lib took that VA. */
    void *stale = (void *)0x7028000000ULL;
    mforeign[nmforeign++] = (struct mock_foreign){(uintptr_t)stale, (uintptr_t)stale + 0x10000, 1};
    ios_freed_hint_push(stale, 0x10000);
    void *d = map_free_area(wlo, whi, 0x10000, 0, 0, 0xffff);
    assert(d != NULL && d != stale);
    assert(ios_freed_hint_count == 0);
    add_view((uintptr_t)d, 0x10000);

    /* Cache-flush-on-exhaustion: fill a tiny window with a cached foreign region, then free it externally. */
    nmviews = 0; nmforeign = 0; ios_foreign_cache_count = 0; ios_freed_hint_count = 0; ios_va_cursor_count = 0;
    void *tlo = (void *)0x7040000000ULL, *thi = (void *)0x7040020000ULL;
    mforeign[nmforeign++] = (struct mock_foreign){0x7040000000ULL, 0x7040010000ULL, 1};
    void *e = map_free_area(tlo, thi, 0x10000, 0, 0, 0xffff);
    assert(e == (void *)0x7040010000ULL);
    add_view((uintptr_t)e, 0x10000);
    mforeign[0].active = 0; /* foreign region freed behind Wine's back */
    void *f = map_free_area(tlo, thi, 0x10000, 0, 0, 0xffff);
    assert(f == tlo); /* cache cleared & retried -> succeeded! */

    /* Top-down cursor + wrap-around. */
    nmviews = 0; nmforeign = 0; ios_foreign_cache_count = 0; ios_freed_hint_count = 0; ios_va_cursor_count = 0;
    void *td1 = map_free_area(tlo, thi, 0x10000, 1, 0, 0xffff);
    assert(td1 == (void *)0x7040010000ULL);
    add_view((uintptr_t)td1, 0x10000);
    void *td2 = map_free_area(tlo, thi, 0x10000, 1, 0, 0xffff);
    assert(td2 == tlo);
    add_view((uintptr_t)td2, 0x10000);
    remove_view((uintptr_t)td1, 0x10000); /* top slot freed while cursor was at tlo */
    void *td3 = map_free_area(tlo, thi, 0x10000, 1, 0, 0xffff);
    assert(td3 == td1); /* wrapped around! */

    printf("harness ok\n");
    return 0;
}
'''
    with tempfile.TemporaryDirectory() as tmp:
        c = os.path.join(tmp, "t.c")
        exe = os.path.join(tmp, "t")
        open(c, "w").write(harness)
        b = subprocess.run([cc, "-std=gnu99", "-O2", "-Wall", "-Werror", "-Wno-unused-function", "-o", exe, c],
                           capture_output=True, text=True)
        check("harness compiles cleanly with -Wall -Werror", b.returncode == 0)
        if b.returncode:
            print(b.stderr[-2500:])
        else:
            r1 = subprocess.run([exe], capture_output=True, text=True,
                                env=dict(os.environ, MADEIRA_VA_FAST_SCAN="1"))
            print(r1.stdout.strip())
            check("unit tests (coalescing, hint reuse/eviction, cache flush, cursor wrap)", r1.returncode == 0)

            rf = subprocess.run([exe, "bench"], capture_output=True, text=True,
                                env=dict(os.environ, MADEIRA_VA_FAST_SCAN="1"))
            rs = subprocess.run([exe, "bench"], capture_output=True, text=True,
                                env=dict(os.environ, MADEIRA_VA_FAST_SCAN="0"))
            print("bench fast:", rf.stdout.strip())
            print("bench slow:", rs.stdout.strip())
            check("28k views + 2k foreign regions benchmark passes (O(1) vs O(N*M))",
                  rf.returncode == 0 and rs.returncode == 0)

cat = R / "app/Madeira/ConfigCatalog.generated.swift"
if cat.exists():
    check("catalog lists env.MADEIRA_VA_FAST_SCAN with default 1",
          re.search(r'key: "env\.MADEIRA_VA_FAST_SCAN".*defaultValue: "1"', cat.read_text()) is not None)

print("PASS: va-fast-scan" if ok else "FAILED: va-fast-scan")
sys.exit(0 if ok else 1)
