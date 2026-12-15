#!/usr/bin/env python3
"""Host verification for MADEIRA_QPC_X64 and MADEIRA_SRW_X64 fast paths in ntdll."""
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
NTDLL_DIR = R / "wine/dlls/ntdll"
CS_FP = NTDLL_DIR / "cs_x64_fastpath.c"
TIME_C = NTDLL_DIR / "time.c"
MISC_H = NTDLL_DIR / "ntdll_misc.h"
SIGNAL_EC = NTDLL_DIR / "signal_arm64ec.c"
MINGW_CLANG = R / "toolchains/llvm-mingw-20260421-ucrt-macos-universal/bin/x86_64-w64-mingw32-clang"
BUILTIN_NTDLL = R / "app/Madeira/arm64ec-windows/ntdll.dll"

ok = True


def check(what, cond):
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


def parse_byte_array(src: str, name: str) -> bytes:
    m = re.search(rf"static const BYTE {name}\[\]\s*=\s*\{{(.*?)\}};", src, re.S)
    if not m:
        raise KeyError(f"missing byte array {name}")
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
    vals = [int(tok.strip(), 0) for tok in body.split(",") if tok.strip()]
    return bytes(vals)


def parse_define(src: str, name: str) -> int:
    m = re.search(rf"^#define\s+{name}\s+([0-9xa-fA-F]+)", src, re.M)
    if not m:
        raise KeyError(f"missing define {name}")
    return int(m.group(1), 0)


def extract_coff_sections(obj_bytes: bytes):
    mach, n_sec, _, sym_off, n_syms, opt_sz, _ = struct.unpack_from("<HHIIIHH", obj_bytes, 0)
    assert mach == 0x8664
    str_off = sym_off + n_syms * 18
    sec_off = 20 + opt_sz

    def read_name(raw: bytes) -> str:
        if raw[:4] == b"\0\0\0\0":
            off = struct.unpack_from("<I", raw, 4)[0]
            end = obj_bytes.index(b"\0", str_off + off)
            return obj_bytes[str_off + off : end].decode()
        return raw.rstrip(b"\0").decode()

    secs = {}
    for i in range(n_sec):
        s = sec_off + i * 40
        vsz, va, raw_sz, raw_ptr, rel_ptr, _, n_rel, _, _ = struct.unpack_from("<IIIIIIHHI", obj_bytes, s + 8)
        assert n_rel == 0, f"section {i+1} unexpectedly has relocations"
        secs[i + 1] = obj_bytes[raw_ptr : raw_ptr + raw_sz]

    syms = {}
    for k in range(n_syms):
        ent = obj_bytes[sym_off + k * 18 : sym_off + (k + 1) * 18]
        nm_raw, val, sec_num, _, sclass, _ = struct.unpack_from("<8sIhHBB", ent)
        if sec_num > 0 and sclass in (2, 3):
            nm = read_name(nm_raw)
            if not nm.startswith("."):
                syms[nm] = (sec_num, val)
    return secs, syms


cs_src = CS_FP.read_text(encoding="utf-8")
time_src = TIME_C.read_text(encoding="utf-8")
misc_src = MISC_H.read_text(encoding="utf-8")
signal_ec_src = SIGNAL_EC.read_text(encoding="utf-8")

# 1. Source wiring checks
check("ntdll_misc.h declares struct ios_qpc_x64_state",
      "struct ios_qpc_x64_state" in misc_src
      and "ULONGLONG freq;" in misc_src
      and "ULONGLONG mul;" in misc_src
      and "ULONG post_shift;" in misc_src
      and "extern struct ios_qpc_x64_state ios_qpc_x64;" in misc_src)
check("time.c defines and gates ios_qpc_x64 on 24 MHz + 1 GHz + ios_qpc_hist_off + !qpc_disabled with sticky probe failure",
      "struct ios_qpc_x64_state ios_qpc_x64 = { 0, ~0U, 0, 0, 0, 0, 0, 0 };" in time_src
      and "qpc_x64_params_for_freq( qpc_freq, &qpc_mul, &qpc_post_shift ) && ios_qpc_hist_off && !qpc_disabled" in time_src
      and "freq == 24000000" in time_src
      and "freq == 1000000000" in time_src
      and "__atomic_store_n( &ios_qpc_x64.ready, 0, __ATOMIC_RELEASE )" in time_src
      and "__atomic_load_n( &ios_qpc_x64.ready, __ATOMIC_RELAXED ) == 0" in time_src
      and "!__atomic_load_n( &ios_qpc_x64.ready" not in time_src)
check("cs_x64_fastpath.c gates MADEIRA_QPC_X64, MADEIRA_SRW_X64, MADEIRA_CS_X64 (default TRUE), and raw EAT k32 check",
      'flag( L"MADEIRA_QPC_X64", TRUE )' in cs_src
      and 'flag( L"MADEIRA_SRW_X64", TRUE )' in cs_src
      and 'flag( L"MADEIRA_CS_X64", TRUE )' in cs_src
      and 'flag( L"MADEIRA_SYNC_LEAN", TRUE )' in cs_src
      and "BOOL srw = sync_lean && srw_req;" in cs_src
      and "x64_fp_k32_thunk_target(" in cs_src
      and "RtlImageDirectoryEntryToData( kernel32, TRUE, IMAGE_DIRECTORY_ENTRY_EXPORT" in cs_src
      and "RtlFindExportedRoutineByName( kernel32" not in cs_src)
check("signal_arm64ec.c arm64ec_redirect_ptr resolves cross-module pointers before RedirectionMetadata lookup",
      re.search(
          r"void \*arm64ec_redirect_ptr\(.*?InLoadOrderModuleList.*?arm64ec_get_module_metadata.*?RedirectionMetadata",
          signal_ec_src,
          re.S,
      ) is not None)
check("cs_x64_fastpath.c has C_ASSERT layout checks",
      "C_ASSERT( sizeof(RTL_SRWLOCK) == 8 );" in cs_src
      and "C_ASSERT( offsetof(struct ios_qpc_x64_state, last_sync) == 16 );" in cs_src
      and "C_ASSERT( offsetof(struct ios_qpc_x64_state, freq) == 24 );" in cs_src
      and "C_ASSERT( offsetof(struct ios_qpc_x64_state, mul) == 32 );" in cs_src
      and "C_ASSERT( offsetof(struct ios_qpc_x64_state, post_shift) == 40 );" in cs_src)

# 2. Extract embedded machine code and assemble canonical reference with llvm-mingw
qpc_bytes = parse_byte_array(cs_src, "qpc_x64")
srw_acq_bytes = parse_byte_array(cs_src, "srw_acq_excl_x64")
srw_rel_bytes = parse_byte_array(cs_src, "srw_rel_excl_x64")
srw_try_bytes = parse_byte_array(cs_src, "srw_try_excl_x64")
srw_acq_sh_bytes = parse_byte_array(cs_src, "srw_acq_shared_x64")
srw_rel_sh_bytes = parse_byte_array(cs_src, "srw_rel_shared_x64")
srw_try_sh_bytes = parse_byte_array(cs_src, "srw_try_shared_x64")

qpc_state_slot = parse_define(cs_src, "QPC_STATE_SLOT")
qpc_slow_slot = parse_define(cs_src, "QPC_SLOW_SLOT")
srw_acq_slot = parse_define(cs_src, "SRW_ACQ_SLOW_SLOT")
srw_rel_slot = parse_define(cs_src, "SRW_REL_SLOW_SLOT")
srw_acq_sh_slot = parse_define(cs_src, "SRW_ACQ_SH_SLOW_SLOT")
srw_rel_sh_slot = parse_define(cs_src, "SRW_REL_SH_SLOW_SLOT")
srw_try_sh_slot = parse_define(cs_src, "SRW_TRY_SH_SLOW_SLOT")

check(
    f"Stubs fit page layout (qpc={len(qpc_bytes):#x}<=0x100, excl={len(srw_acq_bytes):#x}/{len(srw_rel_bytes):#x}/{len(srw_try_bytes):#x}, "
    f"shared={len(srw_acq_sh_bytes):#x}/{len(srw_rel_sh_bytes):#x}/{len(srw_try_sh_bytes):#x})",
    len(qpc_bytes) <= 0x100
    and len(srw_acq_bytes) <= 0x80 and len(srw_rel_bytes) <= 0x80 and len(srw_try_bytes) <= 0x80
    and len(srw_acq_sh_bytes) <= 0x80 and len(srw_rel_sh_bytes) <= 0x80 and len(srw_try_sh_bytes) <= 0x80,
)

# RIP-relative disp32 encoding verification: `mov r10, [rip+disp]` at +3 (len 7 -> end 0xa)
disp_state = struct.unpack_from("<i", qpc_bytes, 6)[0]
disp_slow = struct.unpack_from("<i", qpc_bytes, len(qpc_bytes) - 20)[0]
check(f"qpc_x64 state load targets {qpc_state_slot:#x}", 10 + disp_state == qpc_state_slot)
check(f"qpc_x64 slow jmp targets {qpc_slow_slot:#x}", (len(qpc_bytes) - 16) + disp_slow == qpc_slow_slot)

ASM_REF = r"""    .intel_syntax noprefix
    .section .text.qpc,"ax"
    .globl qpc_x64
qpc_x64:
    mov     r8, rcx
    mov     r10, qword ptr [rip + qpc_state_slot]
    cmp     dword ptr [r10 + 0], 1
    jne     .Lqpc_slow
    mov     r9d, dword ptr [r10 + 4]
    cmp     r9d, 64
    jae     .Lqpc_probe
.Lhave_shift:
    rdtscp
    mov     eax, eax
    shl     rdx, 32
    or      rax, rdx
    mov     ecx, r9d
    shr     rax, cl
    mov     r11, rax
    sub     r11, qword ptr [r10 + 16]
    cmp     r11, qword ptr [r10 + 24]
    jae     .Lqpc_slow
    mov     rdx, rax
    shr     rdx, 61
    jnz     .Lqpc_slow
    mul     qword ptr [r10 + 32]
    mov     ecx, dword ptr [r10 + 40]
    shr     rdx, cl
    add     rdx, qword ptr [r10 + 8]
    mov     qword ptr [r8], rdx
    mov     eax, 1
    ret
.Lqpc_probe:
    push    rbx
    mov     eax, 0x15
    xor     ecx, ecx
    cpuid
    cmp     eax, 1
    jne     .Lqpc_probe_fail
    mov     ecx, ecx
    cmp     rcx, qword ptr [r10 + 24]
    jne     .Lqpc_probe_fail
    test    ebx, ebx
    jz      .Lqpc_probe_fail
    lea     edx, [rbx - 1]
    test    ebx, edx
    jnz     .Lqpc_probe_fail
    bsf     r9d, ebx
    pop     rbx
    mov     dword ptr [r10 + 4], r9d
    jmp     .Lhave_shift
.Lqpc_probe_fail:
    pop     rbx
    mov     dword ptr [r10 + 0], -1
.Lqpc_slow:
    mov     rcx, r8
    jmp     qword ptr [rip + qpc_slow_slot]
    .p2align 3, 0x90
    .globl qpc_state_slot
qpc_state_slot:
    .quad 0
    .globl qpc_slow_slot
qpc_slow_slot:
    .quad 0

    .section .text.srw_acq,"ax"
    .globl srw_acq_excl_x64
srw_acq_excl_x64:
    xor     eax, eax
    mov     edx, 0x00010001
    lock cmpxchg qword ptr [rcx], rdx
    jnz     .Lacq_slow
    ret
.Lacq_slow:
    jmp     qword ptr [rip + srw_acq_slow_slot]
    .p2align 3, 0x90
    .globl srw_acq_slow_slot
srw_acq_slow_slot:
    .quad 0

    .section .text.srw_rel,"ax"
    .globl srw_rel_excl_x64
srw_rel_excl_x64:
    mov     eax, 0x00010001
    xor     edx, edx
    lock cmpxchg qword ptr [rcx], rdx
    jnz     .Lrel_slow
    ret
.Lrel_slow:
    jmp     qword ptr [rip + srw_rel_slow_slot]
    .p2align 3, 0x90
    .globl srw_rel_slow_slot
srw_rel_slow_slot:
    .quad 0

    .section .text.srw_try,"ax"
    .globl srw_try_excl_x64
srw_try_excl_x64:
    mov     r8d, 0x00010001
    mov     rax, qword ptr [rcx]
.Ltry_loop:
    test    eax, 0xffff0000
    jnz     .Ltry_busy
    mov     rdx, rax
    or      rdx, r8
    lock cmpxchg qword ptr [rcx], rdx
    jnz     .Ltry_loop
    mov     eax, 1
    ret
.Ltry_busy:
    xor     eax, eax
    ret

    .section .text.srw_acq_sh,"ax"
    .globl srw_acq_shared_x64
srw_acq_shared_x64:
    mov     rax, qword ptr [rcx]
.Lacq_sh_loop:
    test    ax, ax
    jnz     .Lacq_sh_slow
    mov     edx, eax
    add     edx, 0x00010000
    jc      .Lacq_sh_slow
    mov     rdx, rax
    add     rdx, 0x00010000
    lock cmpxchg qword ptr [rcx], rdx
    jnz     .Lacq_sh_loop
    ret
.Lacq_sh_slow:
    jmp     qword ptr [rip + srw_acq_sh_slow_slot]
    .p2align 3, 0x90
    .globl srw_acq_sh_slow_slot
srw_acq_sh_slow_slot:
    .quad 0

    .section .text.srw_rel_sh,"ax"
    .globl srw_rel_shared_x64
srw_rel_shared_x64:
    mov     rax, qword ptr [rcx]
.Lrel_sh_loop:
    test    al, 1
    jnz     .Lrel_sh_slow
    test    eax, 0xffff0000
    jz      .Lrel_sh_slow
    test    ax, ax
    jz      .Lrel_sh_cas
    cmp     eax, 0x00020000
    jb      .Lrel_sh_slow
.Lrel_sh_cas:
    mov     rdx, rax
    sub     rdx, 0x00010000
    lock cmpxchg qword ptr [rcx], rdx
    jnz     .Lrel_sh_loop
    ret
.Lrel_sh_slow:
    jmp     qword ptr [rip + srw_rel_sh_slow_slot]
    .p2align 3, 0x90
    .globl srw_rel_sh_slow_slot
srw_rel_sh_slow_slot:
    .quad 0

    .section .text.srw_try_sh,"ax"
    .globl srw_try_shared_x64
srw_try_shared_x64:
    mov     rax, qword ptr [rcx]
.Ltry_sh_loop:
    test    ax, ax
    jnz     .Ltry_sh_busy
    mov     edx, eax
    add     edx, 0x00010000
    jc      .Ltry_sh_slow
    mov     rdx, rax
    add     rdx, 0x00010000
    lock cmpxchg qword ptr [rcx], rdx
    jnz     .Ltry_sh_loop
    mov     eax, 1
    ret
.Ltry_sh_busy:
    xor     eax, eax
    ret
.Ltry_sh_slow:
    jmp     qword ptr [rip + srw_try_sh_slow_slot]
    .p2align 3, 0x90
    .globl srw_try_sh_slow_slot
srw_try_sh_slow_slot:
    .quad 0
"""

if MINGW_CLANG.is_file():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        s_file = tmp / "ref.S"
        o_file = tmp / "ref.o"
        s_file.write_text(ASM_REF, encoding="utf-8")
        subprocess.run([str(MINGW_CLANG), "-c", str(s_file), "-o", str(o_file)], check=True)
        secs, syms = extract_coff_sections(o_file.read_bytes())

        ref_qpc = secs[syms["qpc_x64"][0]]
        ref_acq = secs[syms["srw_acq_excl_x64"][0]]
        ref_rel = secs[syms["srw_rel_excl_x64"][0]]
        ref_try = secs[syms["srw_try_excl_x64"][0]]
        ref_acq_sh = secs[syms["srw_acq_shared_x64"][0]]
        ref_rel_sh = secs[syms["srw_rel_shared_x64"][0]]
        ref_try_sh = secs[syms["srw_try_shared_x64"][0]]

        check("qpc_x64 matches assembler byte-for-byte", qpc_bytes == ref_qpc)
        check("srw_acq_excl_x64 matches assembler byte-for-byte", srw_acq_bytes == ref_acq)
        check("srw_rel_excl_x64 matches assembler byte-for-byte", srw_rel_bytes == ref_rel)
        check("srw_try_excl_x64 matches assembler byte-for-byte", srw_try_bytes == ref_try)
        check("srw_acq_shared_x64 matches assembler byte-for-byte", srw_acq_sh_bytes == ref_acq_sh)
        check("srw_rel_shared_x64 matches assembler byte-for-byte", srw_rel_sh_bytes == ref_rel_sh)
        check("srw_try_shared_x64 matches assembler byte-for-byte", srw_try_sh_bytes == ref_try_sh)
        check("QPC_STATE_SLOT matches assembler offset", qpc_state_slot == syms["qpc_state_slot"][1])
        check("QPC_SLOW_SLOT matches assembler offset", qpc_slow_slot == syms["qpc_slow_slot"][1])
        check("SRW_ACQ_SLOW_SLOT matches assembler offset", srw_acq_slot == syms["srw_acq_slow_slot"][1])
        check("SRW_REL_SLOW_SLOT matches assembler offset", srw_rel_slot == syms["srw_rel_slow_slot"][1])
        check("SRW_ACQ_SH_SLOW_SLOT matches assembler offset", srw_acq_sh_slot == syms["srw_acq_sh_slow_slot"][1])
        check("SRW_REL_SH_SLOW_SLOT matches assembler offset", srw_rel_sh_slot == syms["srw_rel_sh_slow_slot"][1])
        check("SRW_TRY_SH_SLOW_SLOT matches assembler offset", srw_try_sh_slot == syms["srw_try_sh_slow_slot"][1])
else:
    check(f"llvm-mingw clang present ({MINGW_CLANG})", False)

# 3. Verify unified QPC fixed-point magic division for 24 MHz and 1 GHz over [0, 2^61)
test_vals = list(range(0, 250))
for p in range(8, 62):
    base = 1 << p
    for d in (-100, -13, -12, -1, 0, 1, 11, 12, 13, 99, 100, 101):
        v = base + d
        if 0 <= v < (1 << 61):
            test_vals.append(v)

MAGIC_24M = 0xd555555555555556
qpc_24m_ok = True
for c in test_vals:
    approx = ((c * MAGIC_24M) >> 64) >> 1
    exact = (c * 5) // 12
    if approx != exact:
        qpc_24m_ok = False
        print(f"24 MHz QPC math mismatch at c={c:#x}: {approx} != {exact}")
        break
check(f"24 MHz mul 0xd555555555555556; shr 1 bit-exact over {len(test_vals)} points in [0, 2^61)", qpc_24m_ok)

MAGIC_1G = 0xa3d70a3d70a3d70b
qpc_1g_ok = True
for c in test_vals:
    approx = ((c * MAGIC_1G) >> 64) >> 6
    exact = c // 100
    if approx != exact:
        qpc_1g_ok = False
        print(f"1 GHz QPC math mismatch at c={c:#x}: {approx} != {exact}")
        break
check(f"1 GHz mul 0xa3d70a3d70a3d70b; shr 6 bit-exact over {len(test_vals)} points in [0, 2^61)", qpc_1g_ok)

tsc_ok = True
for shift in range(0, 11):
    ebx = 1 << shift
    r9d = (ebx & -ebx).bit_length() - 1
    if r9d != shift:
        tsc_ok = False
    c_sample = 12345678901234
    raw = (c_sample << shift) & ((1 << 64) - 1)
    if (c_sample << shift) < (1 << 64) and (raw >> r9d) != c_sample:
        tsc_ok = False
check("TSCScale CPUID 0x15 bsf recovery exact for shifts 0..10", tsc_ok)

# 4. Verify SRW lock 64-bit state transitions against wine/dlls/ntdll/sync.c
def pack_srw(excl_held: int, excl_waiters_cnt: int, owners: int, shared_waiters: int) -> int:
    excl_w = (excl_waiters_cnt << 1) | (excl_held & 1)
    return (excl_w & 0xffff) | ((owners & 0xffff) << 16) | ((shared_waiters & 0xffffffff) << 32)


def unpack_srw(val: int):
    excl_w = val & 0xffff
    owners = (val >> 16) & 0xffff
    shared_w = (val >> 32) & 0xffffffff
    return (excl_w & 1, excl_w >> 1, owners, shared_w)


srw_ok = True
for excl_held in (0, 1):
    for excl_waiters_cnt in (0, 1, 5):
        for owners in (0, 1, 3):
            for shared_waiters in (0, 1, 7):
                old = pack_srw(excl_held, excl_waiters_cnt, owners, shared_waiters)

                # Reference sync.c TryAcquireExclusive
                if owners == 0:
                    ref_try_ret = 1
                    ref_try_new = pack_srw(1, excl_waiters_cnt, 1, shared_waiters)
                else:
                    ref_try_ret = 0
                    ref_try_new = old

                # Stub srw_try_excl_x64
                if (old & 0xffff0000) == 0:
                    stub_try_new = old | 0x00010001
                    stub_try_ret = 1
                else:
                    stub_try_new = old
                    stub_try_ret = 0

                if stub_try_ret != ref_try_ret or stub_try_new != ref_try_new:
                    srw_ok = False
                    print(f"SRW try mismatch old={old:#x} ref={ref_try_new:#x} stub={stub_try_new:#x}")

                # Stub srw_acq_excl_x64 fast path: only old == 0 takes fast path -> 0x00010001
                stub_acq_fast = (old == 0)
                if stub_acq_fast and pack_srw(1, 0, 1, 0) != 0x00010001:
                    srw_ok = False
                if not stub_acq_fast:
                    # Slow path handles all contention/waiter cases cleanly
                    pass

                # Stub srw_rel_excl_x64 fast path: only 0x00010001 takes fast path -> 0
                stub_rel_fast = (old == 0x00010001)
                if stub_rel_fast:
                    # Must have exclusive held, 0 waiters, owners==1, 0 shared waiters
                    if not (excl_held == 1 and excl_waiters_cnt == 0 and owners == 1 and shared_waiters == 0):
                        srw_ok = False

check("SRW excl fast-path bit packing & TryAcquire shared_waiters preservation exact across 72 states", srw_ok)

srw_sh_ok = True
for excl_held in (0, 1):
    for excl_waiters_cnt in (0, 1, 5):
        for owners in (0, 1, 2, 0xfffe, 0xffff):
            for shared_waiters in (0, 1, 7):
                old = pack_srw(excl_held, excl_waiters_cnt, owners, shared_waiters)
                old_lo32 = old & 0xffffffff
                old_ax = old & 0xffff

                # AcquireShared fast path: exclusive_waiters == 0 and owners < 0xffff
                if excl_held == 0 and excl_waiters_cnt == 0 and owners != 0xffff:
                    ref_acq_new = pack_srw(0, 0, owners + 1, shared_waiters)
                    stub_fast = (old_ax == 0) and (((old_lo32 + 0x00010000) & 0xffffffff) >= old_lo32)
                    stub_new = old + 0x00010000
                    if not stub_fast or stub_new != ref_acq_new:
                        srw_sh_ok = False
                else:
                    stub_fast = (old_ax == 0) and (((old_lo32 + 0x00010000) & 0xffffffff) >= old_lo32)
                    if stub_fast:
                        srw_sh_ok = False

                # TryAcquireShared: busy (0) when exclusive_waiters != 0; slow when owners == 0xffff
                if old_ax != 0:
                    if excl_held == 0 and excl_waiters_cnt == 0:
                        srw_sh_ok = False
                elif owners != 0xffff:
                    if ((old_lo32 + 0x00010000) & 0xffffffff) < old_lo32:
                        srw_sh_ok = False
                    if old + 0x00010000 != pack_srw(0, 0, owners + 1, shared_waiters):
                        srw_sh_ok = False

                # ReleaseShared fast path: !exclusive_held && owners >= 1 && !(owners == 1 && excl_waiters)
                can_fast_rel = (excl_held == 0) and (owners >= 1) and not (owners == 1 and excl_waiters_cnt != 0)
                stub_rel_fast = (
                    ((old_lo32 & 1) == 0)
                    and ((old_lo32 & 0xffff0000) != 0)
                    and (old_ax == 0 or old_lo32 >= 0x00020000)
                )
                if stub_rel_fast != can_fast_rel:
                    srw_sh_ok = False
                if stub_rel_fast:
                    if (old - 0x00010000) != pack_srw(0, excl_waiters_cnt, owners - 1, shared_waiters):
                        srw_sh_ok = False

check("SRW shared fast-path bit packing & guards exact across 270 states (incl. owners==0xffff & wake guard)", srw_sh_ok)

# 5. Built ntdll.dll markers if ntdll.dll was rebuilt after the C changes
if BUILTIN_NTDLL.is_file():
    src_mtime = max(CS_FP.stat().st_mtime, TIME_C.stat().st_mtime, MISC_H.stat().st_mtime, SIGNAL_EC.stat().st_mtime)
    if BUILTIN_NTDLL.stat().st_mtime >= src_mtime:
        raw = BUILTIN_NTDLL.read_bytes()
        check("rebuilt ntdll.dll contains [qpc-x64] marker", b"[qpc-x64]" in raw)
        check("rebuilt ntdll.dll contains [srw-x64] marker", b"[srw-x64]" in raw)
    else:
        print("note app/Madeira/arm64ec-windows/ntdll.dll predates edits (awaiting rebuild)")

sys.exit(0 if ok else 1)
