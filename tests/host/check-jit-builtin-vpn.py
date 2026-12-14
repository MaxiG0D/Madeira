#!/usr/bin/env python3
"""Static and host-execution checks for Madeira's embedded loopback VPN and launch auto-JIT."""
from pathlib import Path
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[2]
app = root / "app/Madeira"
vpn_dir = root / "app/MadeiraVPNTunnel"
failures = 0


def require(cond, label):
    global failures
    print(("PASS: " if cond else "FAIL: ") + label)
    if not cond:
        failures += 1


pbx = (root / "app/Madeira.xcodeproj/project.pbxproj").read_text(encoding="utf-8")
vpn_swift = (vpn_dir / "PacketTunnelProvider.swift").read_text(encoding="utf-8")
vpn_ent = (vpn_dir / "VPNTunnel.entitlements").read_text(encoding="utf-8")
app_ent = (app / "Madeira.entitlements").read_text(encoding="utf-8")
vpn_mgr = (app / "JITBuiltInVPN.swift").read_text(encoding="utf-8")
setup = (app / "JITSetup.swift").read_text(encoding="utf-8")
content = (app / "ContentView.swift").read_text(encoding="utf-8")
catalog = (app / "ConfigCatalog.generated.swift").read_text(encoding="utf-8")

with (vpn_dir / "Info.plist").open("rb") as f:
    vpn_plist = plistlib.load(f)

require(
    vpn_plist.get("NSExtension", {}).get("NSExtensionPointIdentifier")
    == "com.apple.networkextension.packet-tunnel"
    and vpn_plist.get("NSExtension", {}).get("NSExtensionPrincipalClass")
    == "$(PRODUCT_MODULE_NAME).PacketTunnelProvider",
    "MadeiraVPNTunnel Info.plist configures com.apple.networkextension.packet-tunnel",
)
require("packet-tunnel-provider" in vpn_ent and "packet-tunnel-provider" in app_ent,
        "app and extension entitlements declare packet-tunnel-provider")
require(
    "MadeiraVPNTunnel.appex in Embed Foundation Extensions" in pbx
    and 'PRODUCT_BUNDLE_IDENTIFIER = "$(MADEIRA_BUNDLE_IDENTIFIER).VPNTunnel";' in pbx
    and "JITBuiltInVPN.swift in Sources" in pbx,
    "Xcode project builds and embeds MadeiraVPNTunnel.appex with JITBuiltInVPN.swift",
)
require(
    "JITBuiltInVPN.shared.start" in setup
    and "JITBuiltInVPN.shared.stopIfStartedByUs()" in setup
    and setup.index("JITBuiltInVPN.shared.availableAndEnabled") < setup.index("JITNetworkShortcut.shared.enabled"),
    "JITSetup prefers built-in VPN before Shortcuts fallback and stops it on failure",
)
require(
    content.index("StikJITHelper.detachDebugger()") < content.index("JITBuiltInVPN.stopBlockingIfNeeded()")
    and "autoEnableJITIfReady()" in content,
    "ContentView tears down built-in VPN after debugger detach and triggers auto-JIT on launch",
)
require(
    "NETunnelProviderManager.loadAllFromPreferences" in vpn_mgr
    and "saveToPreferences" in vpn_mgr
    and "loadFromPreferences" in vpn_mgr,
    "JITBuiltInVPN reloads NETunnelProviderManager after saving before startVPNTunnel",
)
require(
    'key: "env.MADEIRA_BUILTIN_VPN"' in catalog
    and 'key: "env.MADEIRA_AUTO_JIT"' in catalog,
    "ConfigCatalog.generated.swift documents env.MADEIRA_BUILTIN_VPN and env.MADEIRA_AUTO_JIT",
)

# Extract reflectIPv4Loopback(_:) and test IPv4 src/dst reflection & edge cases on macOS.
start = vpn_swift.index("func reflectIPv4Loopback(")
brace = vpn_swift.index("{", start)
depth, end = 1, brace + 1
while depth:
    depth += (vpn_swift[end] == "{") - (vpn_swift[end] == "}")
    end += 1
reflect_fn = vpn_swift[start:end]

harness = r'''
import Foundation

''' + reflect_fn + r'''

func ipv4Checksum(_ hdr: [UInt8]) -> UInt16 {
    var sum: UInt32 = 0
    for i in stride(from: 0, to: 20, by: 2) {
        sum += (UInt32(hdr[i]) << 8) | UInt32(hdr[i + 1])
    }
    while (sum >> 16) != 0 {
        sum = (sum & 0xFFFF) + (sum >> 16)
    }
    return ~UInt16(sum & 0xFFFF)
}

func makePacket(src: [UInt8], dst: [UInt8], srcPort: UInt16, dstPort: UInt16) -> Data {
    var bytes: [UInt8] = [
        0x45, 0x00, 0x00, 0x28, 0x12, 0x34, 0x40, 0x00,
        0x40, 0x06, 0x00, 0x00,
        src[0], src[1], src[2], src[3],
        dst[0], dst[1], dst[2], dst[3],
        UInt8(srcPort >> 8), UInt8(srcPort & 0xFF),
        UInt8(dstPort >> 8), UInt8(dstPort & 0xFF),
        0, 0, 0, 1, 0, 0, 0, 0, 0x50, 0x02, 0xff, 0xff, 0xaa, 0xbb, 0, 0
    ]
    let csum = ipv4Checksum(Array(bytes[0..<20]))
    bytes[10] = UInt8(csum >> 8)
    bytes[11] = UInt8(csum & 0xFF)
    return Data(bytes)
}

let syn = makePacket(src: [10, 7, 1, 1], dst: [10, 7, 0, 1], srcPort: 54321, dstPort: 62078)
assert(ipv4Checksum(Array(syn.prefix(20))) == 0)
let synRef = reflectIPv4Loopback(syn)
assert(Array(synRef[12..<16]) == [10, 7, 0, 1])
assert(Array(synRef[16..<20]) == [10, 7, 1, 1])
assert(Array(synRef[20..<24]) == Array(syn[20..<24]))
assert(ipv4Checksum(Array(synRef.prefix(20))) == 0)
assert(synRef[36] == syn[36] && synRef[37] == syn[37])

let ack = makePacket(src: [10, 7, 1, 1], dst: [10, 7, 0, 1], srcPort: 62078, dstPort: 54321)
let ackRef = reflectIPv4Loopback(ack)
assert(Array(ackRef[12..<16]) == [10, 7, 0, 1])
assert(Array(ackRef[16..<20]) == [10, 7, 1, 1])
assert(ipv4Checksum(Array(ackRef.prefix(20))) == 0)

let short = Data([0x45, 0x00, 0x01])
assert(reflectIPv4Loopback(short) == short)

let ipv6 = Data([0x60] + [UInt8](repeating: 0x11, count: 39))
assert(reflectIPv4Loopback(ipv6) == ipv6)

print("PASS: reflectIPv4Loopback host tests")
'''

swiftc = os.environ.get("SWIFTC") or shutil.which("swiftc")
if swiftc:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "test_vpn.swift"
        exe = Path(tmp) / "test_vpn"
        src.write_text(harness, encoding="utf-8")
        subprocess.run([swiftc, "-O", str(src), "-o", str(exe)], check=True)
        out = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
        print(out.stdout.strip())
else:
    print("FAIL: swiftc unavailable on macOS host")
    failures += 1

print("ALL PASS" if failures == 0 else f"{failures} FAILURE(S)")
sys.exit(0 if failures == 0 else 1)
