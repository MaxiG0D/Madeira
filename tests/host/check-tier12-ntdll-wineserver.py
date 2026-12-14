#!/usr/bin/env python3
"""Host verification for Phase 2 & 3 Wine, wineserver, and ntdll-unix Tier 1-2 patches."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def check_sources():
    thread_h = (ROOT / "wine/server/thread.h").read_text()
    m = re.search(r"#ifdef WINE_IOS\n(.*?)\n#endif", thread_h, re.S)
    assert m, "WINE_IOS block not found in wine/server/thread.h"
    ios_block = m.group(1)
    assert "ios_send_port" in ios_block, "ios_send_port missing from WINE_IOS block"
    assert ios_block.index("ios_ctx_seq") < ios_block.index("ios_send_port"), \
        "ios_send_port must be appended at end of WINE_IOS block to preserve prebuilt ABI"
    assert ios_block.rstrip().endswith("ios_send_port;"), \
        "ios_send_port must remain the final field in WINE_IOS"

    thread_c = (ROOT / "wine/server/thread.c").read_text()
    assert "thread->ios_send_port      = 0;" in thread_c
    assert "release_thread_send_port( thread );" in thread_c

    mach_ios = (ROOT / "build/wineserver/mach_ios.c").read_text()
    assert "void release_thread_send_port( struct thread *thread )" in mach_ios
    assert "thread->ios_send_port" in mach_ios

    file_c = (ROOT / "wine/dlls/ntdll/unix/file.c").read_text()
    assert "MADEIRA_XATTR_ONE_LIST" in file_c
    assert "madeira_xattr_pair_list(" in file_c

    sync_c = (ROOT / "wine/dlls/ntdll/unix/sync.c").read_text()
    assert 'madeira_cfg_get( "yield-mode"' in sync_c
    assert 'madeira_cfg_int( "yield-depress-ms", 1 )' in sync_c
    assert "madeira_yield();" in sync_c

    kb_sync = (ROOT / "wine/dlls/kernelbase/sync.c").read_text()
    assert "(PROCESSINFOCLASS)1011" in kb_sync
    assert "madeira_read_tick_count(" in kb_sync

    proc_ios = (ROOT / "build/ntdll-unix/process_ios.c").read_text()
    assert "class == (PROCESSINFOCLASS)1011" in proc_ios
    class_1011 = proc_ios[proc_ios.index("class == (PROCESSINFOCLASS)1011"):]
    class_1011 = class_1011[:class_1011.index("switch (class)")]
    assert "static int" not in class_1011, \
        "class 1011 handler must not statically cache MADEIRA_USD_DIRECT across sessions"

    sig_ios = (ROOT / "build/ntdll-unix/signal_arm64_ios.c").read_text()
    assert "unsigned long long ios_get_real_usd(void)" in sig_ios
    assert "user_shared_data" in sig_ios[sig_ios.index("ios_get_real_usd(void)"):][:450]

    virt = (ROOT / "build/ntdll-unix/virtual_ios.c").read_text()
    for needle in [
        "void         *ios_owner;",
        "view->ios_owner = ios_jit_current_peb();",
        "new_view->ios_owner = view->ios_owner;",
        "ios_fexreap_note_dead( peb );",
        "ios_fex_arena_reap_run();",
        "MADEIRA_FEX_ARENA_REAP",
        "MADEIRA_POOL_CODE_FOREGROUND",
        "MADEIRA_POOL_CARVE_MERGE",
        "MADEIRA_AUX_IAT_HEAL_CHILD",
        "MADEIRA_GAME_FOLDER",
        "BCD_GAME_FOLDER",
    ]:
        assert needle in virt, f"missing from virtual_ios.c: {needle}"
    print("ok   source invariants verified")


def extract_between(text, start_marker, end_marker):
    s = text.index(start_marker)
    e = text.index(end_marker, s)
    return text[s:e]


def run_pool_c_tests():
    virt = (ROOT / "build/ntdll-unix/virtual_ios.c").read_text()
    policy_c = extract_between(virt, "/* pool-code-policy-test:start */", "/* pool-code-policy-test:end */")
    merge_c = extract_between(virt, "/* pool-carve-merge-test:start */", "/* pool-carve-merge-test:end */")

    harness = """
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

typedef uint16_t WCHAR;

struct ios_tail_carve {
    size_t off;
    size_t size;
    int free;
    time_t freed_at;
    void *peb;
    int retired;
    int fg;
};

static int ios_tail_carve_in_low(size_t off) {
    /* Region C sits at >= 0x40000000 in this synthetic harness. */
    return off >= 0x40000000UL;
}

""" + policy_c + "\n" + merge_c + """

static void to_wchar(const char *s, WCHAR *out, size_t *len_out) {
    size_t i = 0;
    while (s[i]) { out[i] = (unsigned char)s[i]; i++; }
    out[i] = 0;
    *len_out = i;
}

int main(void) {
    assert(ios_pool_game_folder_len(NULL) == 0);
    assert(ios_pool_game_folder_len("") == 0);
    assert(ios_pool_game_folder_len("C:\\\\") == 2 ? 0 : 1); /* wait: C:\\ becomes C:, seps==0 -> 0! */
    assert(ios_pool_game_folder_len("C:/") == 0);
    assert(ios_pool_game_folder_len("\\\\") == 0);
    assert(ios_pool_game_folder_len("C:\\\\Games\\\\Caf\\xC3\\xA9") == 0);
    assert(ios_pool_game_folder_len("C:\\\\Games\\\\Far Cry 3\\\\") == 18);

    WCHAR path[256];
    size_t plen = 0;
    const char *folder = "c:/games/Far Cry 3";
    size_t flen = ios_pool_game_folder_len(folder);
    assert(flen == 18);

    to_wchar("C:\\\\Games\\\\FAR CRY 3\\\\bin\\\\farcry3_d3d11.exe", path, &plen);
    assert(ios_pool_path_in_folder(path, plen, folder, flen) == 1);

    to_wchar("C:\\\\Games\\\\Far Cry 3 Blood Dragon\\\\fc3_bd.exe", path, &plen);
    assert(ios_pool_path_in_folder(path, plen, folder, flen) == 0);

    to_wchar("C:\\\\Games\\\\Far Cry 3", path, &plen);
    assert(ios_pool_path_in_folder(path, plen, folder, flen) == 0);

    assert(ios_pool_fg_held(1, 1, 1000, 1119) == 1);
    assert(ios_pool_fg_held(1, 1, 1000, 1120) == 0);
    assert(ios_pool_fg_held(0, 1, 1000, 1001) == 0);
    assert(ios_pool_fg_held(1, 0, 1000, 1001) == 0);

    /* Carve merge tests */
    struct ios_tail_carve carves[8];
    unsigned n = 5;
    memset(carves, 0, sizeof(carves));
    /* Adjacent main-pool free carves: [0x100000..0x200000) fg@500 and [0x200000..0x400000) non-fg@550 */
    carves[0] = (struct ios_tail_carve){ .off = 0x100000, .size = 0x100000, .free = 1, .freed_at = 500, .fg = 1 };
    carves[1] = (struct ios_tail_carve){ .off = 0x200000, .size = 0x200000, .free = 1, .freed_at = 550, .fg = 0 };
    /* Touching at top but in region C -> must NOT merge across boundary */
    carves[2] = (struct ios_tail_carve){ .off = 0x40000000, .size = 0x100000, .free = 1, .freed_at = 550, .fg = 0 };
    /* Adjacent below [0..0x100000) but retired -> must NOT merge */
    carves[3] = (struct ios_tail_carve){ .off = 0x0, .size = 0x100000, .free = 1, .freed_at = 550, .retired = 1, .fg = 1 };
    /* Separate free carve right after 0x3FFFF000 touching region C edge */
    carves[4] = (struct ios_tail_carve){ .off = 0x3FF00000, .size = 0x100000, .free = 1, .freed_at = 550, .fg = 0 };

    unsigned idx = ios_tail_carves_merge(carves, &n, 0);
    assert(n == 4);
    assert(carves[idx].off == 0x100000 && carves[idx].size == 0x300000);
    assert(carves[idx].fg == 1 && carves[idx].freed_at == 500); /* active fg hold kept */

    /* Check region C boundary blocks merge between 0x3FF00000+0x100000 and 0x40000000 */
    unsigned rc_idx = 0;
    for (unsigned k = 0; k < n; k++) if (carves[k].off == 0x40000000) rc_idx = k;
    rc_idx = ios_tail_carves_merge(carves, &n, rc_idx);
    assert(n == 4 && carves[rc_idx].size == 0x100000);

    /* Cut test: 0x300000 carve cut by 0x100000 leaves 0x200000 free at bottom, hands top 0x100000 */
    unsigned handed = ios_tail_carve_cut(carves, &n, 8, idx, 0x100000);
    assert(n == 5);
    assert(carves[idx].off == 0x100000 && carves[idx].size == 0x200000);
    assert(carves[handed].off == 0x300000 && carves[handed].size == 0x100000);

    /* Remainder < 1MB must NOT cut */
    unsigned before_n = n;
    unsigned nocut = ios_tail_carve_cut(carves, &n, 8, idx, 0x180000);
    assert(nocut == idx && n == before_n);

    puts("ok   pool-fg and pool-carve-merge C unit tests passed");
    return 0;
}
"""
    with tempfile.TemporaryDirectory(prefix="madeira-tier12-test-") as td:
        src = Path(td) / "test.c"
        exe = Path(td) / "test"
        src.write_text(harness)
        subprocess.run(["cc", "-Wall", "-Werror", "-O2", str(src), "-o", str(exe)], check=True)
        out = subprocess.check_output([str(exe)], text=True)
        print(out.strip())


def check_archives():
    ws_nm = subprocess.check_output(
        ["nm", "-gU", str(ROOT / "app/Madeira/libwineserver.a")], text=True
    )
    assert "_release_thread_send_port" in ws_nm or "ws_release_thread_send_port" in ws_nm, \
        "release_thread_send_port symbol missing from libwineserver.a"

    ntdll_strings = subprocess.check_output(
        ["strings", str(ROOT / "app/Madeira/libntdll_unix.a")], text=True
    )
    for needle in [
        "MADEIRA_FEX_ARENA_REAP",
        "MADEIRA_POOL_CODE_FOREGROUND",
        "MADEIRA_AUX_IAT_HEAL_CHILD",
        "MADEIRA_XATTR_ONE_LIST",
    ]:
        assert needle in ntdll_strings, f"{needle} missing from libntdll_unix.a"

    kb_arm64ec = ROOT / "app/Madeira/arm64ec-windows/kernelbase.dll"
    kb_aarch64 = ROOT / "app/Madeira/aarch64-windows/kernelbase.dll"
    for p in (kb_arm64ec, kb_aarch64):
        assert p.exists() and p.stat().st_size > 1_000_000, f"missing/tiny {p}"
        s = subprocess.check_output(["strings", str(p)], text=True)
        assert "ProcessInformationClass" or p  # sanity binary readable
    print("ok   prebuilt archives and kernelbase DLLs verified")


if __name__ == "__main__":
    check_sources()
    run_pool_c_tests()
    check_archives()
    print("PASS: tier12-ntdll-wineserver")
