// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md

import Foundation
import NetworkExtension
import os.log

/// Reflects IPv4 packets addressed through Madeira's local loopback tunnel
/// (`10.7.1.1 -> 10.7.0.1`) back into the local stack by swapping the 4-byte
/// source and destination addresses at bytes 12..<16 and 16..<20. Both the
/// IPv4 header checksum and TCP/UDP pseudo-header checksum are 16-bit one's
/// complement sums over those words, so swapping them leaves checksums valid.
func reflectIPv4Loopback(_ packet: Data) -> Data {
    guard packet.count >= 20, (packet[0] >> 4) == 4 else { return packet }
    var reflected = packet
    reflected.withUnsafeMutableBytes { buf in
        guard let p = buf.baseAddress?.assumingMemoryBound(to: UInt8.self) else { return }
        for offset in 0..<4 {
            let tmp = p[12 + offset]
            p[12 + offset] = p[16 + offset]
            p[16 + offset] = tmp
        }
    }
    return reflected
}

/// On-device loopback packet tunnel used while attaching Madeira's JIT helper
/// (requires `com.apple.developer.networking.networkextension` =
/// `packet-tunnel-provider`). Routes only `10.7.0.1/32` (`lockdownd`) through
/// `utun` and excludes the default route so normal network traffic is untouched.
final class PacketTunnelProvider: NEPacketTunnelProvider {
    static let interfaceIP = "10.7.1.1"
    static let peerIP = "10.7.0.1"

    private let log = OSLog(subsystem: "madeira.vpn-tunnel", category: "tunnel")
    private var stopping = false

    override func startTunnel(options: [String: NSObject]?,
                             completionHandler: @escaping (Error?) -> Void) {
        stopping = false
        let ipv4 = NEIPv4Settings(addresses: [Self.interfaceIP], subnetMasks: ["255.255.255.255"])
        ipv4.includedRoutes = [NEIPv4Route(destinationAddress: Self.peerIP, subnetMask: "255.255.255.255")]
        ipv4.excludedRoutes = [.default()]

        let settings = NEPacketTunnelNetworkSettings(tunnelRemoteAddress: Self.peerIP)
        settings.ipv4Settings = ipv4
        settings.mtu = 1500

        setTunnelNetworkSettings(settings) { [weak self] error in
            if let error {
                os_log("[MadeiraVPN] setTunnelNetworkSettings failed: %{public}@",
                       log: self?.log ?? .default, type: .error, error.localizedDescription)
                completionHandler(error)
                return
            }
            self?.reflectPackets()
            completionHandler(nil)
        }
    }

    private func reflectPackets() {
        packetFlow.readPackets { [weak self] packets, protocols in
            guard let self, !self.stopping else { return }
            var outPackets: [Data] = []
            var outProtocols: [NSNumber] = []
            outPackets.reserveCapacity(packets.count)
            outProtocols.reserveCapacity(packets.count)

            for idx in packets.indices {
                let proto = protocols[idx]
                if proto.int32Value == AF_INET {
                    outPackets.append(reflectIPv4Loopback(packets[idx]))
                } else {
                    outPackets.append(packets[idx])
                }
                outProtocols.append(proto)
            }

            if !outPackets.isEmpty {
                self.packetFlow.writePackets(outPackets, withProtocols: outProtocols)
            }
            self.reflectPackets()
        }
    }

    override func stopTunnel(with reason: NEProviderStopReason, completionHandler: @escaping () -> Void) {
        stopping = true
        completionHandler()
    }
}
