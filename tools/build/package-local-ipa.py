#!/usr/bin/env python3
"""Canonical local fork IPA packager for Madeira.

Builds the iOS app targets via xcodebuild, overlays verified runtime payloads
from --base-ipa over stale git-tracked PE DLLs (skipping symlinks and ._
AppleDouble files), overlays the locally rebuilt ARM64EC DLLs, ad-hoc signs
with entitlements preserved, packs an unsigned IPA, and enforces the mandatory
verify-runtime-bundle.py gate before accepting the output.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]

# Runtime payload subtrees taken from the CI-built base IPA so stale git-tracked
# PE DLLs in app/Madeira/ never survive into a local IPA.
OVERWRITE_PREFIXES = (
    "arm64ec-windows/",
    "aarch64-windows/",
    "i386-windows/",
    "vulkan/",
    "gl/",
    "d3d12/",
    "compat/",
    "x86_64-opengl/",
    "x86_64-vcruntime/",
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

REBUILT_AARCH64_DLLS = (
    "ntdll.dll",
    "xtajit.dll",
    "kernelbase.dll",
    "d3d11.dll",
    "dxgi.dll",
    "winemetal.dll",
)

MACHO_MAGICS = {
    b"\xcf\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
}


def run(cmd: list[str], *, cwd: Path | None = None) -> None:
    subprocess.run(cmd, cwd=cwd or ROOT, check=True)


def adhoc_sign(path: Path, entitlements: Path | None = None) -> None:
    cmd = ["codesign", "--force", "--sign", "-", "--timestamp=none"]
    if entitlements is not None:
        cmd.extend(["--entitlements", str(entitlements)])
    cmd.append(str(path))
    run(cmd)


def is_apple_double(name: str) -> bool:
    return "/._" in name or PurePosixPath(name).name.startswith("._")


def clean_bundle_hygiene(app: Path) -> None:
    for root, dirnames, filenames in os.walk(app, topdown=False, followlinks=False):
        root_path = Path(root)
        for fname in filenames:
            p = root_path / fname
            if fname.startswith("._") or fname.lower() == "embedded.mobileprovision":
                p.unlink()
                continue
            rel = p.relative_to(app).as_posix()
            if p.is_symlink() and rel.startswith(("arm64ec-windows/", "aarch64-windows/", "i386-windows/", "vulkan/")):
                p.unlink()
        for dname in dirnames:
            dp = root_path / dname
            if dname == "_CodeSignature" or dname.startswith("._"):
                if dp.is_symlink() or dp.is_file():
                    dp.unlink()
                elif dp.is_dir():
                    shutil.rmtree(dp)


def overlay_base_runtime(app: Path, base_ipa: Path) -> int:
    overwritten = 0
    with zipfile.ZipFile(base_ipa, "r") as zf:
        for info in zf.infolist():
            if not info.filename.startswith("Payload/Madeira.app/"):
                continue
            if info.is_dir():
                continue
            rel = info.filename[len("Payload/Madeira.app/") :]
            if not rel or is_apple_double(rel):
                continue
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                # Never write uppercase case-colliding symlinks over lowercase DLLs.
                continue

            should_overwrite = rel.startswith(OVERWRITE_PREFIXES)
            should_fill_license = rel.startswith("licenses/") and rel != "licenses/THIRD-PARTY-NOTICES.txt"
            should_fill_missing = rel == "prefix-template.tar.gz"

            dst = app / rel
            if not (should_overwrite or should_fill_license or (should_fill_missing and not dst.exists())):
                continue

            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.is_symlink():
                dst.unlink()
            dst.write_bytes(zf.read(info.filename))
            if mode & 0o111:
                dst.chmod(0o755)
            else:
                dst.chmod(0o644)
            overwritten += 1
    return overwritten


def overlay_rebuilt_dlls(app: Path) -> int:
    count = 0
    for arch, names in (
        ("arm64ec-windows", REBUILT_ARM64EC_DLLS),
        ("aarch64-windows", REBUILT_AARCH64_DLLS),
    ):
        src_dir = ROOT / "app/Madeira" / arch
        for name in names:
            src = src_dir / name
            if not src.is_file():
                raise FileNotFoundError(f"Missing locally rebuilt {arch} DLL: {src}")
            dst = app / arch / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.is_symlink():
                dst.unlink()
            shutil.copy2(src, dst)
            count += 1
    return count


def sign_bundle_adhoc(app: Path) -> None:
    extensions = sorted((app / "PlugIns").glob("*.appex"))
    frameworks = sorted(app.rglob("*.framework"), key=lambda p: len(p.parts), reverse=True)
    bundle_executables = {
        b / plistlib.loads((b / "Info.plist").read_bytes())["CFBundleExecutable"]
        for b in [app, *extensions, *frameworks]
        if (b / "Info.plist").is_file()
    }

    for path in sorted(app.rglob("*")):
        if not path.is_file() or path.is_symlink() or path in bundle_executables:
            continue
        with path.open("rb") as f:
            magic = f.read(4)
        if magic in MACHO_MAGICS:
            adhoc_sign(path)

    for fw in frameworks:
        adhoc_sign(fw)

    ext_entitlements = {
        "MadeiraVPNTunnel.appex": ROOT / "app/MadeiraVPNTunnel/VPNTunnel.entitlements",
        "MadeiraMemoryHost.appex": ROOT / "app/MadeiraMemoryHost/MemoryHost.entitlements",
    }
    for ext in extensions:
        adhoc_sign(ext, ext_entitlements.get(ext.name))

    adhoc_sign(app, ROOT / "app/Madeira/Madeira.entitlements")

    main_ent = subprocess.check_output(
        ["codesign", "-d", "--entitlements", ":-", str(app)], text=True
    )
    if "com.apple.security.cs.allow-jit" not in main_ent or "packet-tunnel-provider" not in main_ent:
        raise RuntimeError("Ad-hoc signed Madeira.app is missing required JIT/VPN entitlements")

    vpn_appex = app / "PlugIns/MadeiraVPNTunnel.appex"
    if not vpn_appex.is_dir():
        raise RuntimeError("Missing PlugIns/MadeiraVPNTunnel.appex in built bundle")
    vpn_ent = subprocess.check_output(
        ["codesign", "-d", "--entitlements", ":-", str(vpn_appex)], text=True
    )
    if "packet-tunnel-provider" not in vpn_ent:
        raise RuntimeError("Ad-hoc signed MadeiraVPNTunnel.appex is missing packet-tunnel-provider")


def pack_ipa_zip(payload_dir: Path, out_ipa: Path) -> None:
    tmp_ipa = out_ipa.with_name(out_ipa.name + ".tmp")
    if tmp_ipa.exists():
        tmp_ipa.unlink()

    with zipfile.ZipFile(tmp_ipa, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for root, dirnames, filenames in os.walk(payload_dir, followlinks=False):
            dirnames.sort()
            filenames.sort()
            root_path = Path(root)
            for fname in filenames:
                if fname.startswith("._"):
                    continue
                src = root_path / fname
                if src.is_symlink():
                    raise RuntimeError(f"Refusing to pack symlink into IPA: {src}")
                arcname = Path("Payload", *src.relative_to(payload_dir).parts).as_posix()
                st = src.stat()
                info = zipfile.ZipInfo(arcname)
                # Preserve regular-file permissions explicitly without symlink/AppleDouble bits.
                perms = 0o755 if (st.st_mode & 0o111) else 0o644
                info.external_attr = (stat.S_IFREG | perms) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                with src.open("rb") as f:
                    zf.writestr(info, f.read())

    out_ipa.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp_ipa, out_ipa)


def write_sha256(ipa_path: Path) -> Path:
    digest = hashlib.sha256(ipa_path.read_bytes()).hexdigest()
    sha_path = Path(str(ipa_path) + ".sha256")
    sha_path.write_text(f"{digest}  {ipa_path.name}\n", encoding="utf-8")
    return sha_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ipa", required=True, type=Path, help="Known-good CI IPA providing Windows/graphics runtime files")
    parser.add_argument("--output", type=Path, default=None, help="Output IPA path (default: dist/Madeira-<version>.ipa)")
    parser.add_argument("--configuration", default="Debug")
    parser.add_argument("--skip-xcodebuild", action="store_true")
    args = parser.parse_args(argv)

    base_ipa = args.base_ipa.resolve()
    if not base_ipa.is_file():
        raise SystemExit(f"ERROR: --base-ipa not found: {base_ipa}")

    derived = ROOT / "app/DerivedData"
    if not args.skip_xcodebuild:
        run([
            "xcodebuild",
            "-project", str(ROOT / "app/Madeira.xcodeproj"),
            "-scheme", "Madeira",
            "-configuration", args.configuration,
            "-sdk", "iphoneos",
            "-destination", "generic/platform=iOS",
            "-derivedDataPath", str(derived),
            "IPHONEOS_DEPLOYMENT_TARGET=18.0",
            "CODE_SIGNING_ALLOWED=NO",
            "CODE_SIGNING_REQUIRED=NO",
            "CODE_SIGN_IDENTITY=",
            "build",
        ])

    built_app = derived / f"Build/Products/{args.configuration}-iphoneos/Madeira.app"
    if not built_app.is_dir():
        raise SystemExit(f"ERROR: built app missing: {built_app}")

    version = plistlib.loads((built_app / "Info.plist").read_bytes())["CFBundleShortVersionString"]
    out_ipa = args.output.resolve() if args.output else (ROOT / "dist" / f"Madeira-{version}.ipa")

    with tempfile.TemporaryDirectory(prefix="madeira-local-ipa-") as tmp:
        payload = Path(tmp) / "Payload"
        app = payload / "Madeira.app"
        shutil.copytree(built_app, app, symlinks=True)
        clean_bundle_hygiene(app)
        overwritten = overlay_base_runtime(app, base_ipa)
        overlaid = overlay_rebuilt_dlls(app)
        clean_bundle_hygiene(app)
        sign_bundle_adhoc(app)
        pack_ipa_zip(payload, out_ipa)

    # Mandatory verification gate before accepting output.
    verify_cmd = [
        sys.executable,
        str(ROOT / "tools/build/verify-runtime-bundle.py"),
        str(out_ipa),
        "--require-vpn-tunnel",
        "--no-personal-profile",
        "--check-rebuilt-dir",
        str(ROOT / "app/Madeira/arm64ec-windows"),
    ]
    proc = subprocess.run(verify_cmd, cwd=ROOT)
    if proc.returncode != 0:
        if out_ipa.exists():
            out_ipa.unlink()
        raise SystemExit(proc.returncode)

    sha_path = write_sha256(out_ipa)
    print(
        f"Packaged verified IPA (v{version}): {out_ipa} "
        f"(base_overlay={overwritten}, rebuilt_dlls={overlaid}, sha256={sha_path})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
