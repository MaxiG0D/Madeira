#!/usr/bin/env python3
"""Host verification for DXMT native-BC diagnostics gating
(build/dxmt-patches/0011-dxmt-bc-diag-native-gate.patch).
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
PATCH = R / "build/dxmt-patches/0011-dxmt-bc-diag-native-gate.patch"
BUILTIN_D3D11 = R / "app/Madeira/arm64ec-windows/d3d11.dll"

ok = True


def check(what: str, cond: bool) -> None:
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


def main() -> int:
    assert PATCH.is_file(), f"missing {PATCH}"
    patch_text = PATCH.read_text(encoding="utf-8")
    diff_files = sorted(
        line.split(" b/")[-1]
        for line in patch_text.splitlines()
        if line.startswith("diff --git")
    )
    check(
        "0011 touches d3d11_context_impl.cpp and d3d11_device.cpp",
        diff_files == [
            "src/d3d11/d3d11_context_impl.cpp",
            "src/d3d11/d3d11_device.cpp",
        ],
    )

    with tempfile.TemporaryDirectory(prefix="dxmt-bc-diag-gate-") as tmp:
        td = Path(tmp)
        dev_cpp = td / "d3d11_device.cpp"
        ctx_cpp = td / "d3d11_context_impl.cpp"

        orig_dev = subprocess.run(
            ["git", "-C", str(R / "dxmt"), "show", "HEAD:src/d3d11/d3d11_device.cpp"],
            capture_output=True,
        )
        orig_ctx = subprocess.run(
            ["git", "-C", str(R / "dxmt"), "show", "HEAD:src/d3d11/d3d11_context_impl.cpp"],
            capture_output=True,
        )
        if orig_dev.returncode == 0 and orig_ctx.returncode == 0:
            (td / "src/d3d11").mkdir(parents=True)
            (td / "src/d3d11/d3d11_device.cpp").write_bytes(orig_dev.stdout)
            (td / "src/d3d11/d3d11_context_impl.cpp").write_bytes(orig_ctx.stdout)
            ap = subprocess.run(
                ["git", "apply", str(PATCH)],
                cwd=td,
                capture_output=True,
                text=True,
            )
            check("0011 applies cleanly to baseline dxmt files", ap.returncode == 0)
            if ap.returncode != 0:
                print(ap.stderr)
                return 1
            dev_text = (td / "src/d3d11/d3d11_device.cpp").read_text(encoding="utf-8")
            ctx_text = (td / "src/d3d11/d3d11_context_impl.cpp").read_text(encoding="utf-8")
        else:
            dev_text = patch_text
            ctx_text = patch_text

        check(
            "d3d11_device.cpp defines DXMTBCDiagEnabled reading DXMT_BC_DIAG",
            'extern "C" bool DXMTBCDiagEnabled(bool supports_bc)' in dev_text
            and 'env::getEnvVar("DXMT_BC_DIAG")' in dev_text,
        )
        check(
            "CreateTexture2D1 and CreateShaderResourceView1 gate BCCensusRecord* on DXMTBCDiagEnabled",
            re.search(
                r"if \(DXMTBCDiagEnabled\(GetMTLDevice\(\)\.supportsBCTextureCompression\(\)\)\)\s+BCCensusRecord\(pDesc, pInitialData\);",
                dev_text,
            )
            is not None
            and re.search(
                r"if \(pDesc && DXMTBCDiagEnabled\(GetMTLDevice\(\)\.supportsBCTextureCompression\(\)\)\)\s+BCCensusRecordSRV\(\(unsigned int\)pDesc->Format\);",
                dev_text,
            )
            is not None,
        )
        check(
            "d3d11_context_impl.cpp caches bc_diag_active_ and gates CopyResource/CopySubresourceRegion1/UpdateSubresource1",
            "bc_diag_active_ = DXMTBCDiagEnabled(pDevice->GetMTLDevice().supportsBCTextureCompression());" in ctx_text
            and "if (bc_diag_active_) BCCensusRecordOp(BCCensusFormatOf(pDstResource), 1);" in ctx_text
            and "if (bc_diag_active_) BCCensusRecordOp(BCCensusFormatOf(pDstResource), 2);" in ctx_text
            and re.search(
                r"if \(bc_diag_active_\) \{\s+BCCensusRecordOp\(BCCensusFormatOf\(pDstResource\), 0\);\s+/\* ml653 \*/\s+BCStreamReport\(\);\s+/\* ml744 \*/\s+\}",
                ctx_text,
            )
            is not None,
        )

        # Extract and compile the real DXMTBCDiagEnabled function from patched d3d11_device.cpp
        m_fn = re.search(
            r'extern "C" bool DXMTBCDiagEnabled\(bool supports_bc\) \{.*?\n\}',
            dev_text,
            re.S,
        )
        check("extracted DXMTBCDiagEnabled definition", m_fn is not None)
        assert m_fn is not None

        harness = td / "test_bc_diag.cpp"
        harness.write_text(
            f"""
#include <cassert>
#include <cstdlib>
#include <cstring>
#include <string>

namespace env {{
static std::string getEnvVar(const char *name) {{
  const char *v = std::getenv(name);
  return v ? std::string(v) : std::string();
}}
}}

{m_fn.group(0)}

int main(int argc, char **argv) {{
  assert(argc == 3);
  bool expected_native = std::strcmp(argv[1], "1") == 0;
  bool expected_fallback = std::strcmp(argv[2], "1") == 0;
  assert(DXMTBCDiagEnabled(false) == expected_fallback);
  assert(DXMTBCDiagEnabled(true) == expected_native);
  return 0;
}}
""",
            encoding="utf-8",
        )
        exe = td / "test_bc_diag"
        subprocess.run(["c++", "-std=c++20", "-Wall", "-Werror", str(harness), "-o", str(exe)], check=True)
        for env_val, exp_native, exp_fallback in [
            (None, "0", "1"),
            ("", "0", "1"),
            ("0", "0", "1"),
            ("1", "1", "1"),
        ]:
            import os
            env = {k: v for k, v in os.environ.items() if k != "DXMT_BC_DIAG"}
            if env_val is not None:
                env["DXMT_BC_DIAG"] = env_val
            subprocess.run([str(exe), exp_native, exp_fallback], env=env, check=True)
        check("extracted DXMTBCDiagEnabled runtime matrix passes", True)

    if BUILTIN_D3D11.is_file():
        if BUILTIN_D3D11.stat().st_mtime >= PATCH.stat().st_mtime:
            raw = BUILTIN_D3D11.read_bytes()
            check("rebuilt d3d11.dll contains DXMT_BC_DIAG marker", b"DXMT_BC_DIAG" in raw)
        else:
            print("note app/Madeira/arm64ec-windows/d3d11.dll predates 0011 patch (awaiting rebuild)")

    print("check-dxmt-bc-diag-gate: " + ("OK" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
