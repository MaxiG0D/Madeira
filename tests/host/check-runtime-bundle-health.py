#!/usr/bin/env python3
"""Host tests for verify-runtime-bundle.py and syntax check for package-local-ipa.py."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import py_compile
import stat
import struct
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
VERIFY_PATH = ROOT / "tools/build/verify-runtime-bundle.py"
PACKAGER_PATH = ROOT / "tools/build/package-local-ipa.py"

spec = importlib.util.spec_from_file_location("verify_runtime_bundle", VERIFY_PATH)
assert spec is not None and spec.loader is not None
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


def make_pe(
    machine: int,
    *,
    size: int = 1024,
    payload: bytes = b"",
    wine_builtin: bool = False,
) -> bytes:
    buf = bytearray(max(size, 0x200 + len(payload)))
    buf[0:2] = b"MZ"
    if wine_builtin:
        buf[0x40:0x50] = b"Wine builtin DLL"
    pe_offset = 0x100
    struct.pack_into("<I", buf, 0x3C, pe_offset)
    buf[pe_offset : pe_offset + 4] = b"PE\0\0"
    struct.pack_into("<H", buf, pe_offset + 4, machine)
    if payload:
        buf[0x200 : 0x200 + len(payload)] = payload
    return bytes(buf)


def build_healthy_entries() -> dict[str, bytes]:
    x64 = 0x8664
    arm64 = 0xAA64
    x86 = 0x14C
    entries: dict[str, bytes] = {
        "arm64ec-windows/ntdll.dll": make_pe(
            x64, payload=b"tls-jit-sync [tid-x64] [qpc-x64] [srw-x64] [crt-x64]", wine_builtin=True
        ),
        "arm64ec-windows/wineios.drv": make_pe(x64, wine_builtin=False),
        "arm64ec-windows/dcomp.dll": make_pe(x64, wine_builtin=True),
        "arm64ec-windows/vulkan-1.dll": make_pe(x64, wine_builtin=True),
        "arm64ec-windows/xinput1_4.dll": make_pe(x64, payload=b"ml2173", wine_builtin=True),
        "arm64ec-windows/dockhost.exe": make_pe(x64, payload=b"session-authenticated-online"),
        "arm64ec-windows/normaliz.dll": make_pe(x64, size=65536, wine_builtin=True),
        "arm64ec-windows/wldap32.dll": make_pe(x64, size=65536, wine_builtin=True),
        "arm64ec-windows/x3daudio1_7.dll": make_pe(x64, size=65536, wine_builtin=True),
        "arm64ec-windows/xapofx1_5.dll": make_pe(x64, size=65536, wine_builtin=True),
        "arm64ec-windows/xtajit64.dll": make_pe(
            x64, payload=b"IosAliasDirect MADEIRA_FEX_ALIGNED_SKIP MADEIRA_FEX_CB_DIAG"
        ),
        "arm64ec-windows/d3d11.dll": make_pe(
            x64, payload=b"DXMT_DYN_KEEP [dyn-keep] [clear-store] [async-pso] DXMT_EVENT_QUERY_BACKOFF"
        ),
        "arm64ec-windows/d3d9.dll": make_pe(x64),
        "arm64ec-windows/d3d10core.dll": make_pe(x64),
        "arm64ec-windows/dxgi.dll": make_pe(x64),
        "arm64ec-windows/nvapi64.dll": make_pe(x64),
        "arm64ec-windows/winemetal.dll": make_pe(x64),
        "aarch64-windows/ntdll.dll": make_pe(arm64, wine_builtin=True),
        "aarch64-windows/wow64.dll": make_pe(arm64, wine_builtin=True),
        "aarch64-windows/wow64win.dll": make_pe(arm64, wine_builtin=True),
        "aarch64-windows/xtajit.dll": make_pe(arm64),
        "i386-windows/ntdll.dll": make_pe(x86, wine_builtin=True),
        "Madeira": b"macho-main",
        "Madeira.debug.dylib": (
            b"env.MADEIRA_VA_FAST_SCAN\0env.MADEIRA_BUILTIN_VPN\0"
            b"env.MADEIRA_AUTO_JIT\0Default 2048\0env.MADEIRA_QPC_X64\0env.MADEIRA_SRW_X64\0"
            b"env.MADEIRA_CRT_X64\0env.MADEIRA_FEX_ALIGNED_SKIP\0"
            b"env.DXMT_ASYNC_PSO\0env.DXMT_EVENT_QUERY_BACKOFF\0"
            b"env.DXMT_IOS_HDR\0[ios-hdr]\0env.MADEIRA_STACK_TIMER\0"
        ),
        "PlugIns/MadeiraJITHelper.appex/Info.plist": b"<plist/>",
        "PlugIns/MadeiraMemoryHost.appex/Info.plist": b"<plist/>",
        "PlugIns/MadeiraVPNTunnel.appex/Info.plist": b"<plist/>",
        "PlugIns/MadeiraVPNTunnel.appex/MadeiraVPNTunnel": b"vpn-bin",
    }
    return entries


def write_app(root: Path, entries: dict[str, bytes]) -> Path:
    app = root / "Madeira.app"
    for rel, data in entries.items():
        p = app / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return app


def write_ipa(root: Path, entries: dict[str, bytes], *, symlinks: dict[str, str] | None = None) -> Path:
    ipa = root / "Madeira.ipa"
    with zipfile.ZipFile(ipa, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, data in entries.items():
            info = zipfile.ZipInfo(f"Payload/Madeira.app/{rel}")
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, data)
        if symlinks:
            for rel, target in symlinks.items():
                info = zipfile.ZipInfo(f"Payload/Madeira.app/{rel}")
                info.external_attr = (stat.S_IFLNK | 0o755) << 16
                zf.writestr(info, target.encode())
    return ipa


class RuntimeBundleHealthTests(unittest.TestCase):
    def test_packager_compiles(self) -> None:
        py_compile.compile(str(PACKAGER_PATH), doraise=True)
        py_compile.compile(str(VERIFY_PATH), doraise=True)

    def test_healthy_app_and_ipa_pass(self) -> None:
        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            app = write_app(t, entries)
            ipa = write_ipa(t, entries)
            self.assertEqual(verifier.verify_bundle(app, require_vpn_tunnel=True, no_personal_profile=True), [])
            self.assertEqual(verifier.verify_bundle(app, require_vpn_tunnel=False, no_personal_profile=False), [])
            self.assertEqual(verifier.verify_bundle(ipa, require_vpn_tunnel=True, no_personal_profile=True), [])
            self.assertEqual(verifier.verify_bundle(ipa, require_vpn_tunnel=False, no_personal_profile=False), [])

    def test_stale_ntdll_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            entries["arm64ec-windows/ntdll.dll"] = make_pe(0x8664, wine_builtin=True)
            app = write_app(t, entries)
            errs = verifier.verify_bundle(app)
            self.assertTrue(any("ntdll.dll" in e and "tls-jit-sync" in e for e in errs), errs)

    def test_stale_wineios_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            entries["arm64ec-windows/wineios.drv"] = make_pe(0x8664, wine_builtin=True)
            ipa = write_ipa(t, entries)
            errs = verifier.verify_bundle(ipa)
            self.assertTrue(any("wineios.drv" in e for e in errs), errs)

    def test_stale_dcomp_and_vulkan_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            entries["arm64ec-windows/dcomp.dll"] = make_pe(0x8664, wine_builtin=False)
            entries["arm64ec-windows/vulkan-1.dll"] = make_pe(0x8664, wine_builtin=False)
            ipa = write_ipa(t, entries)
            errs = verifier.verify_bundle(ipa)
            self.assertTrue(any("dcomp.dll" in e for e in errs), errs)
            self.assertTrue(any("vulkan-1.dll" in e for e in errs), errs)

    def test_wldap32_truncated_or_symlink_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            entries["arm64ec-windows/wldap32.dll"] = b"wldap32.dll"
            ipa = write_ipa(t, entries)
            errs = verifier.verify_bundle(ipa)
            self.assertTrue(any("wldap32.dll" in e for e in errs), errs)

        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            app = write_app(t, entries)
            wl = app / "arm64ec-windows/wldap32.dll"
            wl.unlink()
            wl.symlink_to("normaliz.dll")
            errs = verifier.verify_bundle(app)
            self.assertTrue(any("symlink" in e and "wldap32.dll" in e for e in errs), errs)

    def test_zip_symlink_and_appledouble_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            entries["arm64ec-windows/._foo"] = b"appledouble"
            ipa = write_ipa(t, entries, symlinks={"arm64ec-windows/WLDAP32.dll": "wldap32.dll"})
            errs = verifier.verify_bundle(ipa)
            self.assertTrue(any("symlink" in e for e in errs), errs)
            self.assertTrue(any("AppleDouble" in e for e in errs), errs)

    def test_uppercase_wine_builtin_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            entries["arm64ec-windows/WLDAP32.dll"] = make_pe(0x8664, size=65536, wine_builtin=True)
            ipa = write_ipa(t, entries)
            errs = verifier.verify_bundle(ipa)
            self.assertTrue(any("uppercase Wine builtin DLL" in e and "WLDAP32.dll" in e for e in errs), errs)

    def test_no_personal_profile_rejects_mobileprovision(self) -> None:
        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            entries["embedded.mobileprovision"] = b"profile-bytes"
            ipa = write_ipa(t, entries)
            self.assertEqual(verifier.verify_bundle(ipa, no_personal_profile=False), [])
            errs = verifier.verify_bundle(ipa, no_personal_profile=True)
            self.assertTrue(any("embedded.mobileprovision" in e for e in errs), errs)

    def test_missing_app_markers_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="madeira-health-") as tmp:
            t = Path(tmp)
            entries = build_healthy_entries()
            entries["Madeira.debug.dylib"] = b"env.MADEIRA_AUTO_JIT\0Default 2048\0env.MADEIRA_QPC_X64\0env.MADEIRA_SRW_X64\0"
            app = write_app(t, entries)
            errs = verifier.verify_bundle(app)
            self.assertTrue(any("env.MADEIRA_VA_FAST_SCAN" in e for e in errs), errs)
            self.assertTrue(any("env.MADEIRA_BUILTIN_VPN" in e for e in errs), errs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
