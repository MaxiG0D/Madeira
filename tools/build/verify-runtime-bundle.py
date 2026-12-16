#!/usr/bin/env python3
"""Verify that a built Madeira .app bundle or .ipa contains non-stale runtime DLLs,
expected native fork features, clean archive hygiene, and valid PE headers.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
import struct
import sys
import zipfile

WINDOWS_FARM_PREFIXES = (
    "arm64ec-windows/",
    "aarch64-windows/",
    "i386-windows/",
    "vulkan/arm64ec-windows/",
)

REBUILT_ARM64EC_DLLS = (
    "ntdll.dll",
    "xtajit64.dll",
    "kernelbase.dll",
    "d3d9.dll",
    "d3d10core.dll",
    "d3d11.dll",
    "dxgi.dll",
    "nvapi64.dll",
    "winemetal.dll",
    "madeira_d3d12.dll",
    "d3d12.dll",
    "d3d12core.dll",
)

WINE_BUILTIN_MARKER = b"Wine builtin DLL"

APP_MARKERS = (
    b"env.MADEIRA_VA_FAST_SCAN",
    b"env.MADEIRA_BUILTIN_VPN",
    b"env.MADEIRA_AUTO_JIT",
    b"Default 2048",
    b"env.MADEIRA_QPC_X64",
    b"env.MADEIRA_SRW_X64",
    b"env.MADEIRA_CRT_X64",
    b"env.MADEIRA_FEX_ALIGNED_SKIP",
    b"env.DXMT_ASYNC_PSO",
    b"env.DXMT_EVENT_QUERY_BACKOFF",
    b"env.DXMT_IOS_HDR",
    b"[ios-hdr]",
    b"env.MADEIRA_STACK_TIMER",
)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_apple_double(rel: str) -> bool:
    return "/._" in rel or PurePosixPath(rel).name.startswith("._")


def load_ipa_entries(path: Path, errors: list[str]) -> dict[str, bytes]:
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            errors.append(f"corrupt zip entry detected by testzip(): {bad_member}")

        seen: set[str] = set()
        for info in zf.infolist():
            name = info.filename
            if name in seen:
                errors.append(f"duplicate zip entry: {name}")
            seen.add(name)

            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                errors.append(f"symlink entry not permitted in IPA: {name}")
                continue
            if is_apple_double(name):
                errors.append(f"AppleDouble metadata entry not permitted in IPA: {name}")
                continue
            if info.is_dir():
                continue

            prefix = "Payload/Madeira.app/"
            if name.startswith(prefix):
                rel = name[len(prefix) :]
                if rel:
                    entries[rel] = zf.read(name)

        if not entries:
            errors.append("IPA contains no files under Payload/Madeira.app/")
    return entries


def load_app_entries(app_dir: Path, errors: list[str]) -> dict[str, bytes]:
    entries: dict[str, bytes] = {}
    for root, dirnames, filenames in os.walk(app_dir, followlinks=False):
        root_path = Path(root)
        rel_dir = root_path.relative_to(app_dir).as_posix()
        rel_dir_prefix = "" if rel_dir == "." else rel_dir + "/"

        for dname in list(dirnames):
            dpath = root_path / dname
            drel = rel_dir_prefix + dname
            if is_apple_double(drel):
                errors.append(f"AppleDouble directory not permitted in .app: {drel}")
            if dpath.is_symlink() and (drel + "/").startswith(WINDOWS_FARM_PREFIXES):
                errors.append(f"symlink directory not permitted in Windows farm: {drel}")

        for fname in filenames:
            fpath = root_path / fname
            rel = rel_dir_prefix + fname
            if is_apple_double(rel):
                errors.append(f"AppleDouble file not permitted in .app: {rel}")
                continue
            if fpath.is_symlink():
                if rel.startswith(WINDOWS_FARM_PREFIXES):
                    errors.append(f"symlink not permitted in Windows farm: {rel}")
                continue
            entries[rel] = fpath.read_bytes()
    return entries


def check_pe(
    entries: dict[str, bytes],
    rel: str,
    expected_machines: set[int],
    errors: list[str],
    *,
    min_size: int = 0,
    must_contain: tuple[bytes, ...] = (),
    must_not_contain: tuple[bytes, ...] = (),
) -> None:
    data = entries.get(rel)
    if data is None:
        errors.append(f"missing required PE binary: {rel}")
        return
    if len(data) < max(64, min_size):
        errors.append(f"{rel}: size {len(data)} bytes is below minimum {max(64, min_size)}")
        return
    if data[:2] != b"MZ":
        errors.append(f"{rel}: missing MZ header")
        return
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset + 6 > len(data) or data[pe_offset : pe_offset + 4] != b"PE\0\0":
        errors.append(f"{rel}: invalid PE header at offset {pe_offset}")
        return
    machine = struct.unpack_from("<H", data, pe_offset + 4)[0]
    if machine not in expected_machines:
        expected_str = ", ".join(f"0x{m:x}" for m in sorted(expected_machines))
        errors.append(f"{rel}: unexpected PE machine 0x{machine:x} (expected {expected_str})")
    for needle in must_contain:
        if needle not in data:
            errors.append(f"{rel}: missing expected marker {needle!r} (likely stale DLL)")
    for needle in must_not_contain:
        if needle in data:
            errors.append(f"{rel}: contains forbidden marker {needle!r} (likely stale git DLL)")


def verify_bundle(
    target: Path,
    *,
    require_vpn_tunnel: bool = False,
    no_personal_profile: bool = False,
    skip_app_markers: bool = False,
    check_rebuilt_dir: Path | None = None,
) -> list[str]:
    errors: list[str] = []
    if not target.exists():
        return [f"target does not exist: {target}"]

    if target.is_dir():
        entries = load_app_entries(target, errors)
    elif target.is_file():
        entries = load_ipa_entries(target, errors)
    else:
        return [f"unsupported target path type: {target}"]

    if no_personal_profile:
        for rel in sorted(entries):
            if PurePosixPath(rel).name.lower() == "embedded.mobileprovision":
                errors.append(f"personal provisioning profile not permitted: {rel}")

    # Fail if any Wine builtin DLL inside *-windows/ has uppercase letters in its filename.
    for rel, data in sorted(entries.items()):
        if not rel.startswith(WINDOWS_FARM_PREFIXES):
            continue
        fname = PurePosixPath(rel).name
        if fname != fname.lower() and len(data) >= 0x50 and data[0x40:0x50] == WINE_BUILTIN_MARKER:
            errors.append(f"uppercase Wine builtin DLL name not permitted on case-sensitive iPadOS: {rel}")

    x64_machines = {0x8664, 0xA641}
    check_pe(
        entries,
        "arm64ec-windows/ntdll.dll",
        x64_machines,
        errors,
        must_contain=(b"tls-jit-sync", b"[tid-x64]", b"[qpc-x64]", b"[srw-x64]", b"[crt-x64]"),
    )
    check_pe(entries, "arm64ec-windows/wineios.drv", x64_machines, errors, must_not_contain=(WINE_BUILTIN_MARKER,))
    check_pe(entries, "arm64ec-windows/dcomp.dll", x64_machines, errors, must_contain=(WINE_BUILTIN_MARKER,))
    check_pe(entries, "arm64ec-windows/vulkan-1.dll", x64_machines, errors, must_contain=(WINE_BUILTIN_MARKER,))
    check_pe(entries, "arm64ec-windows/xinput1_4.dll", x64_machines, errors, must_contain=(b"ml2173",))
    check_pe(
        entries,
        "arm64ec-windows/dockhost.exe",
        {0x8664},
        errors,
        must_contain=(b"session-authenticated-online",),
    )

    for rel in (
        "arm64ec-windows/normaliz.dll",
        "arm64ec-windows/wldap32.dll",
        "arm64ec-windows/x3daudio1_7.dll",
        "arm64ec-windows/xapofx1_5.dll",
    ):
        check_pe(entries, rel, x64_machines, errors, min_size=65536)

    check_pe(
        entries,
        "arm64ec-windows/xtajit64.dll",
        x64_machines,
        errors,
        must_contain=(b"IosAliasDirect", b"MADEIRA_FEX_ALIGNED_SKIP", b"MADEIRA_FEX_CB_DIAG"),
    )
    check_pe(
        entries,
        "arm64ec-windows/d3d11.dll",
        x64_machines,
        errors,
        must_contain=(b"DXMT_DYN_KEEP", b"[dyn-keep]", b"[clear-store]", b"[async-pso]", b"DXMT_EVENT_QUERY_BACKOFF"),
    )
    for name in ("d3d9.dll", "d3d10core.dll", "dxgi.dll", "nvapi64.dll", "winemetal.dll"):
        check_pe(entries, f"arm64ec-windows/{name}", x64_machines, errors)

    for name in ("ntdll.dll", "wow64.dll", "wow64win.dll", "xtajit.dll"):
        check_pe(entries, f"aarch64-windows/{name}", {0xAA64}, errors)

    check_pe(entries, "i386-windows/ntdll.dll", {0x14C}, errors)

    if not skip_app_markers:
        main_bin = entries.get("Madeira")
        if not main_bin:
            errors.append("missing or empty Madeira main executable")
        debug_dylib = entries.get("Madeira.debug.dylib", b"")
        combined_app = (main_bin or b"") + debug_dylib
        for marker in APP_MARKERS:
            if marker not in combined_app:
                errors.append(f"app binary missing expected marker {marker!r}")

        for req in (
            "PlugIns/MadeiraJITHelper.appex/Info.plist",
            "PlugIns/MadeiraMemoryHost.appex/Info.plist",
        ):
            if req not in entries:
                errors.append(f"missing required extension file: {req}")

        if require_vpn_tunnel:
            for req in (
                "PlugIns/MadeiraVPNTunnel.appex/Info.plist",
                "PlugIns/MadeiraVPNTunnel.appex/MadeiraVPNTunnel",
            ):
                if req not in entries:
                    errors.append(f"missing required VPN tunnel extension file: {req}")

    if check_rebuilt_dir is not None:
        if not check_rebuilt_dir.is_dir():
            errors.append(f"--check-rebuilt-dir is not a directory: {check_rebuilt_dir}")
        else:
            for name in REBUILT_ARM64EC_DLLS:
                rel = f"arm64ec-windows/{name}"
                expected_path = check_rebuilt_dir / name
                if not expected_path.is_file():
                    errors.append(f"missing rebuilt reference DLL: {expected_path}")
                    continue
                bundled = entries.get(rel)
                if bundled is None:
                    errors.append(f"missing {rel} while checking rebuilt hashes")
                    continue
                if sha256_hex(bundled) != sha256_hex(expected_path.read_bytes()):
                    errors.append(f"{rel} SHA-256 mismatch against {expected_path}")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="Path to Madeira.app directory or Madeira*.ipa archive")
    parser.add_argument("--require-vpn-tunnel", action="store_true")
    parser.add_argument("--no-personal-profile", action="store_true")
    parser.add_argument("--skip-app-markers", action="store_true")
    parser.add_argument("--check-rebuilt-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    errors = verify_bundle(
        args.target,
        require_vpn_tunnel=args.require_vpn_tunnel,
        no_personal_profile=args.no_personal_profile,
        skip_app_markers=args.skip_app_markers,
        check_rebuilt_dir=args.check_rebuilt_dir,
    )
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1
    print(f"PASS: runtime bundle verified: {args.target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
