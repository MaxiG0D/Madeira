// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md

import Foundation
import NetworkExtension

/// Controls Madeira's embedded `MadeiraVPNTunnel.appex` loopback packet tunnel.
/// Requires `com.apple.developer.networking.networkextension` =
/// `packet-tunnel-provider` on both the app and extension; on copies signed
/// without that capability (for example a free Apple ID), `isSupported` is
/// false and Madeira keeps using LocalDevVPN / the Madeira JIT shortcut.
@MainActor final class JITBuiltInVPN: ObservableObject {
    static let shared = JITBuiltInVPN()
    static let tunnelFile = "MadeiraVPNTunnel.appex"

    /// The tunnel extension's bundle ID in this installation (`<app>.VPNTunnel`),
    /// read from its Info.plist so renamed installs resolve cleanly.
    static var tunnelBundleIdentifier: String? {
        guard let url = Bundle.main.builtInPlugInsURL?.appendingPathComponent(tunnelFile) else { return nil }
        return Bundle(url: url)?.bundleIdentifier
    }

    /// True only on device when the extension is embedded and the app itself is
    /// signed with the `packet-tunnel-provider` Network Extension entitlement.
    static var isSupported: Bool {
#if targetEnvironment(simulator)
        return false
#else
        return tunnelBundleIdentifier != nil
            && checkArrayEntitlement("com.apple.developer.networking.networkextension",
                                     contains: "packet-tunnel-provider")
#endif
    }

    @Published var enabled: Bool = MadeiraConfig.flag("MADEIRA_BUILTIN_VPN", fallback: true) {
        didSet {
            guard enabled != oldValue else { return }
            MadeiraConfig.set("env.MADEIRA_BUILTIN_VPN", enabled ? nil : "0")
            LogStore.shared.log("[jit-vpn] built-in VPN setting=\(enabled ? 1 : 0)")
        }
    }

    @Published var autoEnableOnLaunch: Bool = MadeiraConfig.flag("MADEIRA_AUTO_JIT", fallback: true) {
        didSet {
            guard autoEnableOnLaunch != oldValue else { return }
            MadeiraConfig.set("env.MADEIRA_AUTO_JIT", autoEnableOnLaunch ? nil : "0")
            LogStore.shared.log("[jit-auto] launch auto-JIT setting=\(autoEnableOnLaunch ? 1 : 0)")
        }
    }

    var availableAndEnabled: Bool { Self.isSupported && enabled }
    var shouldAutoEnableOnLaunch: Bool { availableAndEnabled && autoEnableOnLaunch }

    private var startedByUs = false
    private var activeManager: NETunnelProviderManager?

    private init() {}

    func start(completion: @escaping (Result<Void, Error>) -> Void) {
        guard Self.isSupported, let tunnelID = Self.tunnelBundleIdentifier else {
            completion(.failure(NSError(
                domain: "MadeiraBuiltInVPN", code: 1,
                userInfo: [NSLocalizedDescriptionKey: "Built-in JIT VPN is not available in this build."])))
            return
        }

        NETunnelProviderManager.loadAllFromPreferences { [weak self] managers, loadError in
            DispatchQueue.main.async { MainActor.assumeIsolated {
                guard let self else { return }
                if let loadError {
                    completion(.failure(loadError))
                    return
                }

                let existing = (managers ?? []).first { mgr in
                    (mgr.protocolConfiguration as? NETunnelProviderProtocol)?.providerBundleIdentifier == tunnelID
                }
                let manager = existing ?? NETunnelProviderManager()
                let existingProto = manager.protocolConfiguration as? NETunnelProviderProtocol
                let needsSave = existing == nil
                    || !manager.isEnabled
                    || manager.localizedDescription != "Playbox JIT"
                    || existingProto?.providerBundleIdentifier != tunnelID
                    || existingProto?.serverAddress != LoopbackProbe.address

                let proto = existingProto ?? NETunnelProviderProtocol()
                proto.providerBundleIdentifier = tunnelID
                proto.serverAddress = LoopbackProbe.address
                manager.protocolConfiguration = proto
                manager.localizedDescription = "Playbox JIT"
                manager.isEnabled = true

                let beginTunnel = {
                    self.activeManager = manager
                    let state = manager.connection.status
                    if state == .connected || state == .connecting {
                        LogStore.shared.log("[jit-vpn] tunnel already active (status=\(state.rawValue))")
                        completion(.success(()))
                        return
                    }
                    do {
                        try manager.connection.startVPNTunnel()
                        self.startedByUs = true
                        LogStore.shared.log("[jit-vpn] started built-in loopback tunnel (\(tunnelID))")
                        completion(.success(()))
                    } catch {
                        completion(.failure(error))
                    }
                }

                guard needsSave else {
                    beginTunnel()
                    return
                }

                manager.saveToPreferences { saveError in
                    DispatchQueue.main.async { MainActor.assumeIsolated {
                        if let saveError {
                            completion(.failure(saveError))
                            return
                        }
                        // NetworkExtension requires reloading from preferences before
                        // the first startVPNTunnel() after saving a configuration.
                        manager.loadFromPreferences { reloadError in
                            DispatchQueue.main.async { MainActor.assumeIsolated {
                                if let reloadError {
                                    completion(.failure(reloadError))
                                    return
                                }
                                beginTunnel()
                            } }
                        }
                    } }
                }
            } }
        }
    }

    func stopIfStartedByUs() {
        guard startedByUs else { return }
        startedByUs = false
        activeManager?.connection.stopVPNTunnel()
        LogStore.shared.log("[jit-vpn] stopped built-in loopback tunnel")
    }

    nonisolated static func stopBlockingIfNeeded() {
        DispatchQueue.main.async { MainActor.assumeIsolated { shared.stopIfStartedByUs() } }
    }
}
