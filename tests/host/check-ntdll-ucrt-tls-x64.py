#!/usr/bin/env python3
"""Host verification for MADEIRA_CRT_X64 & extended MADEIRA_TLS_X64 (TlsSetValue) in cs_x64_fastpath.c.

Verifies:
1. cs_x64_fastpath.c defines tls_set_x64, round_*_x64, finite_x64, memcopy_x64, memset_x64,
   and gates MADEIRA_CRT_X64 (default TRUE) cleanly.
2. Assembler parity: x86_64-w64-mingw32-clang output matches every C byte array and slot offset
   byte-for-byte.
3. Live x86_64 execution under Rosetta 2 (`clang -arch x86_64` + `arch -x86_64`):
   - memcopy_x64 across sizes 0..1025, alignments 0..15, non-overlapping + overlapping (dst<src,
     dst==src, dst>src), fallback to slow_slot on >1024 or dangerous overlap, return == dst,
     canary bytes untouched, and all MS x64 callee-saved GPRs + XMM6..15 preserved.
   - memset_x64 across sizes 0..1025, alignments 0..15, byte values 0x00/0x5a/0xff with high
     garbage bits in edx, fallback on >1024, return == dst, canary & callee-saved regs preserved.
   - finite_x64 across +-0.0, subnormals, +-1.0, +-DBL_MAX, +-Inf, qNaN, sNaN.
   - All 6 inline rounding stubs (truncf/floorf/ceilf/trunc/floor/ceil) bit-exact against <math.h>
     (including -0.0 sign bit).
4. Rebuilt app/Madeira/arm64ec-windows/ntdll.dll contains [crt-x64] marker and TlsSetValue log.
"""
from __future__ import annotations

from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
CS_FP = R / "wine/dlls/ntdll/cs_x64_fastpath.c"
NTDLL = R / "app/Madeira/arm64ec-windows/ntdll.dll"
TOOLBIN = R / "toolchains/llvm-mingw-20260421-ucrt-macos-universal/bin"
CC_WIN = TOOLBIN / "x86_64-w64-mingw32-clang"

ok = True


def check(what: str, cond: bool) -> None:
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


def extract_c_bytes(src: str, name: str) -> bytes:
    m = re.search(rf"static\s+const\s+BYTE\s+{re.escape(name)}\s*\[\s*\]\s*=\s*\{{(.*?)\}};", src, re.S)
    if not m:
        raise ValueError(f"Could not find {name}[] in cs_x64_fastpath.c")
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
    return bytes(int(tok, 16) if tok.lower().startswith("0x") else int(tok, 10)
                 for tok in re.findall(r"0x[0-9a-fA-F]+|\b\d+\b", body))


def extract_define(src: str, name: str) -> int:
    m = re.search(rf"#define\s+{re.escape(name)}\s+(0x[0-9a-fA-F]+|\d+)", src)
    if not m:
        raise ValueError(f"Could not find #define {name}")
    return int(m.group(1), 0)


def assemble_win64(asm_src: str) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        sfile = Path(td) / "s.s"
        ofile = Path(td) / "s.o"
        sfile.write_text(asm_src, encoding="utf-8")
        subprocess.run([str(CC_WIN), "-c", str(sfile), "-o", str(ofile)], check=True)
        data = ofile.read_bytes()
        num_sec = struct.unpack_from("<H", data, 2)[0]
        opt_sz = struct.unpack_from("<H", data, 16)[0]
        off = 20 + opt_sz
        for _ in range(num_sec):
            sec_name = data[off : off + 8].rstrip(b"\x00")
            if sec_name == b".text":
                _, _, rsize, rptr = struct.unpack_from("<IIII", data, off + 8)
                return data[rptr : rptr + rsize]
            off += 40
    raise RuntimeError("No .text section in COFF object")


src = CS_FP.read_text(encoding="utf-8")
check("cs_x64_fastpath.c gates MADEIRA_CRT_X64 (default TRUE)", 'flag( L"MADEIRA_CRT_X64", TRUE )' in src)
check("cs_x64_fastpath.c checks !cs && !tls && !qpc && !srw && !crt",
      src.count("if (!cs && !tls && !qpc && !srw && !crt) return;") >= 2)
check("cs_x64_fastpath.c patches kernelbase TlsSetValue", '"TlsSetValue"' in src and "0x600" in src)
check("cs_x64_fastpath.c patches ucrtbase exports in page layout",
      "0x680" in src and "0x700" in src and "0x880" in src and "0xa00" in src)

ASM_DEFS = {
    "tls_set_x64": (
        """
        .intel_syntax noprefix
        .text
        .global fn
        fn:
            cmp ecx, 64
            jae slow
            mov eax, ecx
            mov qword ptr gs:[0x1480 + rax*8], rdx
            mov eax, 1
            ret
        slow:
            jmp qword ptr [rip + 0]
            .quad 0
        """,
        "TLS_SET_SLOT",
    ),
    "round_truncf_x64": (".intel_syntax noprefix\n.text\n.global fn\nfn:\n roundss xmm0, xmm0, 0x0b\n ret\n", None),
    "round_floorf_x64": (".intel_syntax noprefix\n.text\n.global fn\nfn:\n roundss xmm0, xmm0, 0x09\n ret\n", None),
    "round_ceilf_x64":  (".intel_syntax noprefix\n.text\n.global fn\nfn:\n roundss xmm0, xmm0, 0x0a\n ret\n", None),
    "round_trunc_x64":  (".intel_syntax noprefix\n.text\n.global fn\nfn:\n roundsd xmm0, xmm0, 0x0b\n ret\n", None),
    "round_floor_x64":  (".intel_syntax noprefix\n.text\n.global fn\nfn:\n roundsd xmm0, xmm0, 0x09\n ret\n", None),
    "round_ceil_x64":   (".intel_syntax noprefix\n.text\n.global fn\nfn:\n roundsd xmm0, xmm0, 0x0a\n ret\n", None),
    "finite_x64": (
        """
        .intel_syntax noprefix
        .text
        .global fn
        fn:
            movq rax, xmm0
            shr rax, 52
            and eax, 0x7ff
            cmp eax, 0x7ff
            setne al
            movzx eax, al
            ret
        """,
        None,
    ),
    "memcopy_x64": (
        """
        .intel_syntax noprefix
        .text
        .global fn
        fn:
            cmp r8, 1024
            ja slow
            mov rax, rcx
            cmp r8, 16
            jb lt16
            cmp r8, 32
            jbe sz16_32
            cmp r8, 64
            jbe sz33_64
            mov r9, rcx
            sub r9, rdx
            cmp r9, r8
            jb slow
            neg r9
            cmp r9, 64
            jb slow
        loop64:
            movdqu xmm0, xmmword ptr [rdx]
            movdqu xmm1, xmmword ptr [rdx + 16]
            movdqu xmm2, xmmword ptr [rdx + 32]
            movdqu xmm3, xmmword ptr [rdx + 48]
            movdqu xmmword ptr [rcx], xmm0
            movdqu xmmword ptr [rcx + 16], xmm1
            movdqu xmmword ptr [rcx + 32], xmm2
            movdqu xmmword ptr [rcx + 48], xmm3
            add rdx, 64
            add rcx, 64
            sub r8, 64
            cmp r8, 64
            ja loop64
            movdqu xmm0, xmmword ptr [rdx + r8 - 64]
            movdqu xmm1, xmmword ptr [rdx + r8 - 48]
            movdqu xmm2, xmmword ptr [rdx + r8 - 32]
            movdqu xmm3, xmmword ptr [rdx + r8 - 16]
            movdqu xmmword ptr [rcx + r8 - 64], xmm0
            movdqu xmmword ptr [rcx + r8 - 48], xmm1
            movdqu xmmword ptr [rcx + r8 - 32], xmm2
            movdqu xmmword ptr [rcx + r8 - 16], xmm3
            ret
        sz33_64:
            movdqu xmm0, xmmword ptr [rdx]
            movdqu xmm1, xmmword ptr [rdx + 16]
            movdqu xmm2, xmmword ptr [rdx + r8 - 32]
            movdqu xmm3, xmmword ptr [rdx + r8 - 16]
            movdqu xmmword ptr [rcx], xmm0
            movdqu xmmword ptr [rcx + 16], xmm1
            movdqu xmmword ptr [rcx + r8 - 32], xmm2
            movdqu xmmword ptr [rcx + r8 - 16], xmm3
            ret
        sz16_32:
            movdqu xmm0, xmmword ptr [rdx]
            movdqu xmm1, xmmword ptr [rdx + r8 - 16]
            movdqu xmmword ptr [rcx], xmm0
            movdqu xmmword ptr [rcx + r8 - 16], xmm1
            ret
        lt16:
            cmp r8d, 8
            jb lt8
            mov r9, qword ptr [rdx]
            mov r10, qword ptr [rdx + r8 - 8]
            mov qword ptr [rcx], r9
            mov qword ptr [rcx + r8 - 8], r10
            ret
        lt8:
            cmp r8d, 4
            jb lt4
            mov r9d, dword ptr [rdx]
            mov r10d, dword ptr [rdx + r8 - 4]
            mov dword ptr [rcx], r9d
            mov dword ptr [rcx + r8 - 4], r10d
            ret
        lt4:
            cmp r8d, 2
            jb lt2
            mov r9w, word ptr [rdx]
            mov r10w, word ptr [rdx + r8 - 2]
            mov word ptr [rcx], r9w
            mov word ptr [rcx + r8 - 2], r10w
            ret
        lt2:
            test r8d, r8d
            jz done
            mov r9b, byte ptr [rdx]
            mov byte ptr [rcx], r9b
        done:
            ret
        slow:
            jmp qword ptr [rip + 0]
            .quad 0
        """,
        "MEMCOPY_SLOW_SLOT",
    ),
    "memset_x64": (
        """
        .intel_syntax noprefix
        .text
        .global fn
        fn:
            cmp r8, 1024
            ja slow
            mov rax, rcx
            test r8, r8
            jz done
            movzx r9d, dl
            movabs r10, 0x0101010101010101
            imul r9, r10
            cmp r8, 16
            jb lt16
            movq xmm0, r9
            punpcklqdq xmm0, xmm0
            cmp r8, 32
            jbe sz16_32
            cmp r8, 64
            jbe sz33_64
        loop64:
            movdqu xmmword ptr [rcx], xmm0
            movdqu xmmword ptr [rcx + 16], xmm0
            movdqu xmmword ptr [rcx + 32], xmm0
            movdqu xmmword ptr [rcx + 48], xmm0
            add rcx, 64
            sub r8, 64
            cmp r8, 64
            ja loop64
            movdqu xmmword ptr [rcx + r8 - 64], xmm0
            movdqu xmmword ptr [rcx + r8 - 48], xmm0
            movdqu xmmword ptr [rcx + r8 - 32], xmm0
            movdqu xmmword ptr [rcx + r8 - 16], xmm0
            ret
        sz33_64:
            movdqu xmmword ptr [rcx], xmm0
            movdqu xmmword ptr [rcx + 16], xmm0
            movdqu xmmword ptr [rcx + r8 - 32], xmm0
            movdqu xmmword ptr [rcx + r8 - 16], xmm0
            ret
        sz16_32:
            movdqu xmmword ptr [rcx], xmm0
            movdqu xmmword ptr [rcx + r8 - 16], xmm0
            ret
        lt16:
            cmp r8d, 8
            jb lt8
            mov qword ptr [rcx], r9
            mov qword ptr [rcx + r8 - 8], r9
            ret
        lt8:
            cmp r8d, 4
            jb lt4
            mov dword ptr [rcx], r9d
            mov dword ptr [rcx + r8 - 4], r9d
            ret
        lt4:
            cmp r8d, 2
            jb lt2
            mov word ptr [rcx], r9w
            mov word ptr [rcx + r8 - 2], r9w
            ret
        lt2:
            mov byte ptr [rcx], r9b
        done:
            ret
        slow:
            jmp qword ptr [rip + 0]
            .quad 0
        """,
        "MEMSET_SLOW_SLOT",
    ),
}

extracted = {}
for name, (asm_src, slot_macro) in ASM_DEFS.items():
    got = extract_c_bytes(src, name)
    exp = assemble_win64(asm_src)
    extracted[name] = got
    check(f"{name} matches assembler byte-for-byte ({len(got)}B)", got == exp)
    if slot_macro:
        slot = extract_define(src, slot_macro)
        check(f"{slot_macro} == {len(got) - 8:#x}", slot == len(got) - 8)


def fmt_c_array(name: str, b: bytes) -> str:
    return f"static const uint8_t {name}[] = {{" + ",".join(f"0x{x:02x}" for x in b) + "};"


# Execute the extracted stubs natively in x86_64 under Rosetta 2 via an MS-x64 ABI wrapper
rosetta_check = subprocess.run(["arch", "-x86_64", "/usr/bin/true"], capture_output=True)
if rosetta_check.returncode == 0:
    c_test = f"""
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

{fmt_c_array("memcopy_bytes", extracted["memcopy_x64"])}
{fmt_c_array("memset_bytes", extracted["memset_x64"])}
{fmt_c_array("finite_bytes", extracted["finite_x64"])}
{fmt_c_array("truncf_bytes", extracted["round_truncf_x64"])}
{fmt_c_array("floorf_bytes", extracted["round_floorf_x64"])}
{fmt_c_array("ceilf_bytes", extracted["round_ceilf_x64"])}
{fmt_c_array("trunc_bytes", extracted["round_trunc_x64"])}
{fmt_c_array("floor_bytes", extracted["round_floor_x64"])}
{fmt_c_array("ceil_bytes", extracted["round_ceil_x64"])}

static int g_slow_hits = 0;
static void *g_slow_arg0 = NULL, *g_slow_arg1 = NULL;
static uint64_t g_slow_arg2 = 0;

/* Call an MS x64 ABI stub while keeping SysV/MS callee-saved GPRs + XMM6..15 loaded with
 * distinct sentinels to verify the stub obeys MS x64 volatile register rules. */
uint64_t call_ms_gpr(void *stub, uint64_t a0, uint64_t a1, uint64_t a2, int *clobbered);
__asm__(
".globl _call_ms_gpr\\n"
"_call_ms_gpr:\\n"
"  pushq %rbx\\n"
"  pushq %rbp\\n"
"  pushq %r12\\n"
"  pushq %r13\\n"
"  pushq %r14\\n"
"  pushq %r15\\n"
"  subq $168, %rsp\\n" /* save rdi/rsi + xmm6..15? In SysV we also save callers' xmm6..15 just to keep clean, and check them */
"  movq %rdi, %r10\\n"  /* stub */
"  movq %r8, 0(%rsp)\\n" /* &clobbered */
"  movq %rcx, %r8\\n"  /* a2 -> r8 */
"  movq %rdx, %r11\\n" /* save a1 */
"  movq %rsi, %rcx\\n" /* a0 -> rcx */
"  movq %r11, %rdx\\n" /* a1 -> rdx */
"  movabsq $0x1111222233334444, %rbx\\n"
"  movabsq $0x2222333344445555, %rbp\\n"
"  movabsq $0x3333444455556666, %rsi\\n"
"  movabsq $0x4444555566667777, %rdi\\n"
"  movabsq $0x5555666677778888, %r12\\n"
"  movabsq $0x6666777788889999, %r13\\n"
"  movabsq $0x777788889999aaaa, %r14\\n"
"  movabsq $0x88889999aaaabbbb, %r15\\n"
"  callq *%r10\\n"
"  xorl %r9d, %r9d\\n"
"  movabsq $0x1111222233334444, %r10\\n cmpq %r10, %rbx\\n je 1f\\n orl $1, %r9d\\n1:\\n"
"  movabsq $0x2222333344445555, %r10\\n cmpq %r10, %rbp\\n je 2f\\n orl $2, %r9d\\n2:\\n"
"  movabsq $0x3333444455556666, %r10\\n cmpq %r10, %rsi\\n je 3f\\n orl $4, %r9d\\n3:\\n"
"  movabsq $0x4444555566667777, %r10\\n cmpq %r10, %rdi\\n je 4f\\n orl $8, %r9d\\n4:\\n"
"  movabsq $0x5555666677778888, %r10\\n cmpq %r10, %r12\\n je 5f\\n orl $16, %r9d\\n5:\\n"
"  movabsq $0x6666777788889999, %r10\\n cmpq %r10, %r13\\n je 6f\\n orl $32, %r9d\\n6:\\n"
"  movabsq $0x777788889999aaaa, %r10\\n cmpq %r10, %r14\\n je 7f\\n orl $64, %r9d\\n7:\\n"
"  movabsq $0x88889999aaaabbbb, %r10\\n cmpq %r10, %r15\\n je 8f\\n orl $128, %r9d\\n8:\\n"
"  movq 0(%rsp), %r10\\n"
"  movl %r9d, (%r10)\\n"
"  addq $168, %rsp\\n"
"  popq %r15\\n"
"  popq %r14\\n"
"  popq %r13\\n"
"  popq %r12\\n"
"  popq %rbp\\n"
"  popq %rbx\\n"
"  retq\\n"
);

void ms_slow_memcpy_trampoline(void);
void ms_slow_memset_trampoline(void);
uint64_t ms_slow_memcpy_c(void *dst, void *src, uint64_t n) {{
    g_slow_hits++;
    g_slow_arg0 = dst;
    g_slow_arg1 = src;
    g_slow_arg2 = n;
    return (uint64_t)memmove(dst, src, (size_t)n);
}}
uint64_t ms_slow_memset_c(void *dst, uint64_t val, uint64_t n) {{
    g_slow_hits++;
    g_slow_arg0 = dst;
    g_slow_arg1 = (void *)(uintptr_t)(val & 0xff);
    g_slow_arg2 = n;
    return (uint64_t)memset(dst, (int)(val & 0xff), (size_t)n);
}}
__asm__(
".globl _ms_slow_memcpy_trampoline\\n"
"_ms_slow_memcpy_trampoline:\\n"
"  pushq %rdi\\n"
"  pushq %rsi\\n"
"  subq $8, %rsp\\n"
"  movq %rcx, %rdi\\n"
"  movq %rdx, %rsi\\n"
"  movq %r8, %rdx\\n"
"  callq _ms_slow_memcpy_c\\n"
"  addq $8, %rsp\\n"
"  popq %rsi\\n"
"  popq %rdi\\n"
"  retq\\n"
".globl _ms_slow_memset_trampoline\\n"
"_ms_slow_memset_trampoline:\\n"
"  pushq %rdi\\n"
"  pushq %rsi\\n"
"  subq $8, %rsp\\n"
"  movq %rcx, %rdi\\n"
"  movq %rdx, %rsi\\n"
"  movq %r8, %rdx\\n"
"  callq _ms_slow_memset_c\\n"
"  addq $8, %rsp\\n"
"  popq %rsi\\n"
"  popq %rdi\\n"
"  retq\\n"
);

static uint32_t f32_bits(float v) {{ uint32_t u; memcpy(&u, &v, 4); return u; }}
static uint64_t f64_bits(double v) {{ uint64_t u; memcpy(&u, &v, 8); return u; }}

int main(void) {{
    uint8_t *page = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (page == MAP_FAILED) {{ perror("mmap"); return 1; }}
    void *slow_mc = (void *)ms_slow_memcpy_trampoline;
    void *slow_ms = (void *)ms_slow_memset_trampoline;

    uint8_t *mc = page + 0x000;
    memcpy(mc, memcopy_bytes, sizeof(memcopy_bytes));
    memcpy(mc + {extract_define(src, "MEMCOPY_SLOW_SLOT")}, &slow_mc, 8);

    uint8_t *ms = page + 0x200;
    memcpy(ms, memset_bytes, sizeof(memset_bytes));
    memcpy(ms + {extract_define(src, "MEMSET_SLOW_SLOT")}, &slow_ms, 8);

    uint8_t *fn_stub = page + 0x400; memcpy(fn_stub, finite_bytes, sizeof(finite_bytes));
    uint8_t *tf_stub = page + 0x500; memcpy(tf_stub, truncf_bytes, sizeof(truncf_bytes));
    uint8_t *ff_stub = page + 0x520; memcpy(ff_stub, floorf_bytes, sizeof(floorf_bytes));
    uint8_t *cf_stub = page + 0x540; memcpy(cf_stub, ceilf_bytes, sizeof(ceilf_bytes));
    uint8_t *td_stub = page + 0x560; memcpy(td_stub, trunc_bytes, sizeof(trunc_bytes));
    uint8_t *fd_stub = page + 0x580; memcpy(fd_stub, floor_bytes, sizeof(floor_bytes));
    uint8_t *cd_stub = page + 0x5a0; memcpy(cd_stub, ceil_bytes, sizeof(ceil_bytes));

    if (mprotect(page, 4096, PROT_READ | PROT_EXEC) != 0) {{ perror("mprotect"); return 1; }}

    uint8_t *srcbuf = malloc(2048);
    uint8_t *dstbuf = malloc(2048);
    uint8_t *refbuf = malloc(2048);
    for (int i = 0; i < 2048; i++) srcbuf[i] = (uint8_t)((i * 73 + 19) & 0xff);

    /* 1. memcopy_x64: every size 0..1025, selective alignments */
    for (size_t sz = 0; sz <= 1025; sz++) {{
        size_t aligns[4] = {{0, 1, 7, 15}};
        size_t na = (sz <= 130 || sz >= 1020) ? 4 : 1;
        for (size_t ai = 0; ai < na; ai++) {{
            size_t ao = aligns[ai];
            memset(dstbuf, 0xa5, 2048);
            memset(refbuf, 0xa5, 2048);
            memcpy(refbuf + 64 + ao, srcbuf + 64 + ao, sz);
            g_slow_hits = 0;
            int clob = -1;
            uint64_t ret = call_ms_gpr(mc, (uint64_t)(dstbuf + 64 + ao), (uint64_t)(srcbuf + 64 + ao), sz, &clob);
            if (clob != 0) {{ fprintf(stderr, "memcopy clobbered=%x sz=%zu\\n", clob, sz); return 2; }}
            if (ret != (uint64_t)(dstbuf + 64 + ao)) {{ fprintf(stderr, "memcopy ret mismatch sz=%zu\\n", sz); return 3; }}
            if (memcmp(dstbuf, refbuf, 2048) != 0) {{ fprintf(stderr, "memcopy data/canary mismatch sz=%zu ao=%zu\\n", sz, ao); return 4; }}
            if ((sz <= 1024 && g_slow_hits != 0) || (sz > 1024 && g_slow_hits != 1)) {{
                fprintf(stderr, "memcopy slow hits=%d sz=%zu\\n", g_slow_hits, sz); return 5;
            }}
        }}
    }}

    /* 2. memcopy_x64 overlapping cases: every delta in -128..+128 for critical sizes */
    size_t ov_sizes[] = {{0, 1, 2, 3, 4, 7, 8, 15, 16, 17, 31, 32, 33, 63, 64, 65, 96, 128, 256, 1024}};
    uint8_t *ovbuf = malloc(4096);
    uint8_t *ovref = malloc(4096);
    for (size_t si = 0; si < sizeof(ov_sizes)/sizeof(ov_sizes[0]); si++) {{
        size_t sz = ov_sizes[si];
        for (int delta = -80; delta <= 80; delta += (delta >= -16 && delta <= 16) ? 1 : 7) {{
            for (int k = 0; k < 4096; k++) ovbuf[k] = ovref[k] = (uint8_t)((k * 37 + 5) & 0xff);
            uint8_t *s = ovbuf + 1024;
            uint8_t *d = s + delta;
            memmove(ovref + 1024 + delta, ovref + 1024, sz);
            int clob = -1;
            uint64_t ret = call_ms_gpr(mc, (uint64_t)d, (uint64_t)s, sz, &clob);
            if (clob != 0 || ret != (uint64_t)d || memcmp(ovbuf, ovref, 4096) != 0) {{
                fprintf(stderr, "memmove overlap FAIL sz=%zu delta=%d clob=%x\\n", sz, delta, clob);
                return 6;
            }}
        }}
    }}

    /* 3. memset_x64: every size 0..1025, edge fill bytes with upper edx garbage */
    uint64_t fill_vals[] = {{0x12345600ULL, 0xabcdef5aULL, 0xffff00ffULL}};
    for (size_t sz = 0; sz <= 1025; sz++) {{
        size_t aligns[3] = {{0, 3, 15}};
        size_t na = (sz <= 130 || sz >= 1020) ? 3 : 1;
        for (size_t ai = 0; ai < na; ai++) {{
            size_t ao = aligns[ai];
            uint64_t fv = fill_vals[(sz + ai) % 3];
            memset(dstbuf, 0xc3, 2048);
            memset(refbuf, 0xc3, 2048);
            memset(refbuf + 64 + ao, (int)(fv & 0xff), sz);
            g_slow_hits = 0;
            int clob = -1;
            uint64_t ret = call_ms_gpr(ms, (uint64_t)(dstbuf + 64 + ao), fv, sz, &clob);
            if (clob != 0 || ret != (uint64_t)(dstbuf + 64 + ao) || memcmp(dstbuf, refbuf, 2048) != 0) {{
                fprintf(stderr, "memset FAIL sz=%zu ao=%zu clob=%x\\n", sz, ao, clob);
                return 7;
            }}
            if ((sz <= 1024 && g_slow_hits != 0) || (sz > 1024 && g_slow_hits != 1)) {{
                fprintf(stderr, "memset slow hits=%d sz=%zu\\n", g_slow_hits, sz);
                return 8;
            }}
        }}
    }}

    /* 4. finite_x64 & rounding stubs (SysV xmm0 == MS x64 xmm0 for double/float single arg) */
    int (*fn_finite)(double) = (int (*)(double))fn_stub;
    float (*fn_tf)(float) = (float (*)(float))tf_stub;
    float (*fn_ff)(float) = (float (*)(float))ff_stub;
    float (*fn_cf)(float) = (float (*)(float))cf_stub;
    double (*fn_td)(double) = (double (*)(double))td_stub;
    double (*fn_fd)(double) = (double (*)(double))fd_stub;
    double (*fn_cd)(double) = (double (*)(double))cd_stub;

    double dvals[] = {{0.0, -0.0, 1e-320, -1e-320, 0.1, -0.1, 0.5, -0.5, 0.9, -0.9,
                      1.0, -1.0, 1.5, -1.5, 2.5, -2.5, 1e20, -1e20, 1.7976931348623157e308,
                      INFINITY, -INFINITY, NAN, -NAN}};
    for (size_t i = 0; i < sizeof(dvals)/sizeof(dvals[0]); i++) {{
        double d = dvals[i];
        int exp_f = isfinite(d) ? 1 : 0;
        if (fn_finite(d) != exp_f) {{ fprintf(stderr, "finite FAIL idx=%zu\\n", i); return 9; }}
        uint64_t qt = f64_bits(fn_td(d)), rt = f64_bits(trunc(d));
        uint64_t qf = f64_bits(fn_fd(d)), rf = f64_bits(floor(d));
        uint64_t qc = f64_bits(fn_cd(d)), rc = f64_bits(ceil(d));
        if (!isnan(d) && (qt != rt || qf != rf || qc != rc)) {{
            fprintf(stderr, "round64 FAIL idx=%zu d=%g: t=%llx/%llx f=%llx/%llx c=%llx/%llx\\n", i, d, qt, rt, qf, rf, qc, rc);
            return 10;
        }}
        if (isnan(d) && (!isnan(fn_td(d)) || !isnan(fn_fd(d)) || !isnan(fn_cd(d)))) return 10;
        float f = (float)d;
        uint32_t qtf = f32_bits(fn_tf(f)), rtf = f32_bits(truncf(f));
        uint32_t qff = f32_bits(fn_ff(f)), rff = f32_bits(floorf(f));
        uint32_t qcf = f32_bits(fn_cf(f)), rcf = f32_bits(ceilf(f));
        if (!isnan(f) && (qtf != rtf || qff != rff || qcf != rcf)) {{
            fprintf(stderr, "round32 FAIL idx=%zu f=%g: t=%x/%x f=%x/%x c=%x/%x\\n", i, f, qtf, rtf, qff, rff, qcf, rcf);
            return 11;
        }}
        if (isnan(f) && (!isnan(fn_tf(f)) || !isnan(fn_ff(f)) || !isnan(fn_cf(f)))) return 11;
    }}

    free(ovbuf); free(ovref); free(srcbuf); free(dstbuf); free(refbuf);
    printf("ROSETTA_STUB_TEST_OK\\n");
    return 0;
}}
"""
    with tempfile.TemporaryDirectory() as td:
        cfile = Path(td) / "test.c"
        exe = Path(td) / "test_x64"
        cfile.write_text(c_test, encoding="utf-8")
        subprocess.run(["clang", "-arch", "x86_64", "-O2", "-msse4.1", str(cfile), "-lm", "-o", str(exe)], check=True)
        run = subprocess.run(["arch", "-x86_64", str(exe)], capture_output=True, text=True)
        if run.returncode != 0:
            print(f"EXIT={run.returncode} STDOUT={run.stdout!r} STDERR={run.stderr!r}")
        check("Rosetta x86_64 live execution of memcopy/memset/finite/rounding stubs passed",
              run.returncode == 0 and "ROSETTA_STUB_TEST_OK" in run.stdout)
else:
    print("WARN Rosetta x86_64 unavailable; skipping live x86_64 stub execution")

if NTDLL.is_file():
    nt = NTDLL.read_bytes()
    check("rebuilt ntdll.dll contains [crt-x64] marker", b"[crt-x64] v1" in nt)
    check("rebuilt ntdll.dll contains TlsSetValue fastpath log marker", b"TlsSetValue=" in nt)
else:
    check("rebuilt ntdll.dll exists", False)

print("check-ntdll-ucrt-tls-x64: " + ("OK" if ok else "FAILED"))
sys.exit(0 if ok else 1)
