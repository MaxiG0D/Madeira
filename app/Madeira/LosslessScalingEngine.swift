// SPDX-License-Identifier: GPL-3.0-only
// Copyright 2026 thebcd69 (BCD)
// Portions copyright 2026 The Porthole authors: code taken from https://github.com/tylerkaska112/Porthole (commit 99ec315:
// app/Sources/Core/LosslessLicence.swift, LosslessShaders.swift and parts of LosslessScaling.swift)
// under GPL-3.0-or-later and modified for BCD in November 2026. Adapted for Madeira engine wiring. See THIRD-PARTY-NOTICES.md.
//
// The list of shader ids below (LosslessShaders.required) matches lsfg-vk 1.0.0 for frame generation
// (https://github.com/PancakeTAS/lsfg-vk, tag v1.0.0, MIT licence: Copyright (c) 2025 lsfg-vk;
// see LICENSES/MIT-lsfg-vk.txt). Nothing of lsfg-vk later than 1.0.0 is used.

import Foundation
import CryptoKit
import Security
import os

// MARK: - Steam Licence Receipt & Sealed Vault

/// Enforces that Lossless Scaling shaders come from an account-verified Steam installation on this device.
enum LosslessLicence {
    static let appID = 993090
    static let graceDays = 7

    struct Receipt: Codable, Equatable {
        var appID: Int
        var account: String
        var verifiedAt: Date
        var lastSeen: Date
        var mac: String
    }

    enum Status: Equatable {
        case valid(daysLeft: Int)
        case expired
        case tampered
        case otherAccount
    }

    static func account(name: String) -> String { sha256(Data(name.lowercased().utf8)) }

    private static func message(_ r: Receipt) -> Data {
        Data("\(r.appID)|\(r.account)|\(Int64(r.verifiedAt.timeIntervalSince1970))|\(Int64(r.lastSeen.timeIntervalSince1970))".utf8)
    }

    static func mac(_ r: Receipt, key: SymmetricKey) -> String {
        Data(HMAC<SHA256>.authenticationCode(for: message(r), using: key)).map { String(format: "%02x", $0) }.joined()
    }

    static func issue(account: String, now: Date, key: SymmetricKey) -> Receipt {
        var r = Receipt(appID: appID, account: account, verifiedAt: now, lastSeen: now, mac: "")
        r.mac = mac(r, key: key)
        return r
    }

    static func status(of r: Receipt, now: Date, signedInAccount: String?, key: SymmetricKey) -> Status {
        guard r.appID == appID, mac(r, key: key) == r.mac else { return .tampered }
        guard let signedInAccount, signedInAccount == r.account else { return .otherAccount }
        if now < r.lastSeen.addingTimeInterval(-86_400) || r.verifiedAt > now.addingTimeInterval(86_400) { return .tampered }
        let age = now.timeIntervalSince(r.verifiedAt)
        if age > Double(graceDays) * 86_400 { return .expired }
        return .valid(daysLeft: max(0, graceDays - Int(age / 86_400)))
    }

    static func seen(_ r: Receipt, now: Date, key: SymmetricKey) -> Receipt {
        var out = r
        out.lastSeen = max(r.lastSeen, now)
        out.mac = mac(out, key: key)
        return out
    }

    enum VaultError: Error { case sealFailed, opened(String) }

    static func vaultKey(deviceSecret: SymmetricKey, account: String) -> SymmetricKey {
        HKDF<SHA256>.deriveKey(inputKeyMaterial: deviceSecret, salt: Data(account.utf8), info: Data("madeira-lossless-scaling-file".utf8), outputByteCount: 32)
    }

    static func receiptKey(deviceSecret: SymmetricKey) -> SymmetricKey {
        HKDF<SHA256>.deriveKey(inputKeyMaterial: deviceSecret, salt: Data(), info: Data("madeira-lossless-scaling-receipt".utf8), outputByteCount: 32)
    }

    static func seal(_ file: Data, deviceSecret: SymmetricKey, account: String) throws -> Data {
        let box = try AES.GCM.seal(file, using: vaultKey(deviceSecret: deviceSecret, account: account), authenticating: Data("\(appID)".utf8))
        guard let combined = box.combined else { throw VaultError.sealFailed }
        return combined
    }

    static func open(_ sealed: Data, deviceSecret: SymmetricKey, account: String) throws -> Data {
        do {
            let box = try AES.GCM.SealedBox(combined: sealed)
            return try AES.GCM.open(box, using: vaultKey(deviceSecret: deviceSecret, account: account), authenticating: Data("\(appID)".utf8))
        } catch { throw VaultError.opened("\(error)") }
    }

    static func sha256(_ data: Data) -> String { SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined() }
}

// MARK: - PE Resource Reader ("LSFG" Shader Container)

/// Extracts the compiled LSFG 3.1 compute shader DXBC blobs from a sealed `Lossless.dll` in memory.
enum LosslessShaders {
    static let resourceType: UInt32 = 10

    /// The 48 frame-generation shader resource IDs (quality + lighter performance sets).
    static let required: [Int] = [255, 256, 267, 268, 269, 270, 275, 276, 277, 278, 279, 257, 259, 260, 261, 262, 263, 264, 265, 266, 258, 271, 272, 273, 274,
                                  290, 291, 292, 293, 298, 299, 300, 301, 302, 280, 282, 283, 284, 285, 286, 287, 288, 289, 281, 294, 295, 296, 297]

    static func extract(from dll: Data, wanted: Set<Int> = Set(required)) -> [Int: Data] {
        func u16(_ o: Int) -> Int? { o >= 0 && o + 2 <= dll.count ? Int(dll[dll.startIndex + o]) | Int(dll[dll.startIndex + o + 1]) << 8 : nil }
        func u32(_ o: Int) -> Int? { o >= 0 && o + 4 <= dll.count ? (0..<4).reduce(0) { $0 | Int(dll[dll.startIndex + o + $1]) << (8 * $1) } : nil }
        guard dll.count > 0x40, u16(0) == 0x5a4d, let pe = u32(0x3c), u32(pe) == 0x4550, let nsec = u16(pe + 6), let opt = u16(pe + 20) else { return [:] }
        var secs: [(name: String, va: Int, size: Int, raw: Int)] = []
        for i in 0..<min(nsec, 96) {
            let o = pe + 24 + opt + i * 40
            guard let vs = u32(o + 8), let va = u32(o + 12), let rs = u32(o + 16), let rp = u32(o + 20), o + 8 <= dll.count else { return [:] }
            let name = String(decoding: dll.subdata(in: (dll.startIndex + o)..<(dll.startIndex + o + 8)).prefix { $0 != 0 }, as: UTF8.self)
            secs.append((name, va, max(vs, rs), rp))
        }
        func fileOffset(_ rva: Int) -> Int? { secs.first { $0.va <= rva && rva < $0.va + $0.size }.map { $0.raw + (rva - $0.va) } }
        guard let rsrc = secs.first(where: { $0.name == ".rsrc" }) else { return [:] }
        let base = rsrc.raw
        func entries(_ dir: Int) -> [(id: Int, offset: Int)] {
            guard let named = u16(dir + 12), let ids = u16(dir + 14), named + ids < 4096 else { return [] }
            return (0..<(named + ids)).compactMap { i in
                guard let n = u32(dir + 16 + i * 8), let o = u32(dir + 20 + i * 8) else { return nil }
                return (n & 0x8000_0000 != 0 ? -1 : n, o)
            }
        }
        var out: [Int: Data] = [:]
        for type in entries(base) where type.id == Int(resourceType) && type.offset & 0x8000_0000 != 0 {
            for item in entries(base + (type.offset & 0x7fff_ffff)) where item.id >= 0 && wanted.contains(item.id) && item.offset & 0x8000_0000 != 0 {
                guard let lang = entries(base + (item.offset & 0x7fff_ffff)).first, lang.offset & 0x8000_0000 == 0,
                      let rva = u32(base + lang.offset), let size = u32(base + lang.offset + 4), size > 32, size < 16 << 20,
                      let off = fileOffset(rva), off >= 0, off + size <= dll.count else { continue }
                let blob = dll.subdata(in: (dll.startIndex + off)..<(dll.startIndex + off + size))
                if blob.prefix(4) == Data("DXBC".utf8) { out[item.id] = blob }
            }
        }
        return out
    }

    static func container(from dll: Data) -> Data? {
        let shaders = extract(from: dll)
        guard required.allSatisfy({ shaders[$0] != nil }) else { return nil }
        var out = Data("LSFG".utf8)
        func put(_ v: Int) { var le = UInt32(v).littleEndian; withUnsafeBytes(of: &le) { out.append(contentsOf: $0) } }
        put(1); put(shaders.count)
        for (id, blob) in shaders.sorted(by: { $0.key < $1.key }) { put(id); put(blob.count); out.append(blob) }
        return out
    }
}

// MARK: - Control Configuration & Status Parsing

enum LosslessControl {
    static let key = "lossless-scaling"
    static let flowKey = "lossless-flow"
    static let qualityKey = "lossless-quality"

    static let windowsFolder = #"C:\ProgramData\Madeira"#
    static let folder = "ProgramData/Madeira"
    static let shaderFile = "lsfg.bin", controlFile = "lsfg.ctl", statusFile = "lsfg.ctl.status"
    static var windowsControlPath: String { windowsFolder + "\\" + controlFile }
    static var windowsShaderPath: String { windowsFolder + "\\" + shaderFile }

    static func generated(_ value: String?) -> Int? {
        guard let value, let n = Int(value.trimmingCharacters(in: .whitespaces)), (1...3).contains(n) else { return nil }
        return n
    }

    static func flow(_ value: String?) -> Double {
        guard let value, let f = Double(value.trimmingCharacters(in: .whitespaces)), f.isFinite else { return 1 }
        return min(4, max(1, f))
    }

    struct Control: Equatable {
        var enabled = false
        var generated = 1
        var flow = 1.0
        var force = false
        var measure = false
        var performance = true

        func text(hz: Int) -> String {
            "enabled=\(enabled ? 1 : 0)\ngenerated=\(min(3, max(1, generated)))\nflow=\(min(4, max(1, flow)))\nforce=\(force ? 1 : 0)\n"
                + "performance=\(performance ? 1 : 0)\nmeasure=\(measure ? 1 : 0)\nhz=\(hz)\n"
        }
    }

    static func parse(status text: String) -> [String: String] {
        var out: [String: String] = [:]
        for line in text.split(whereSeparator: \.isNewline) {
            guard let eq = line.firstIndex(of: "=") else { continue }
            out[String(line[..<eq])] = String(line[line.index(after: eq)...])
        }
        return out
    }

    struct Setup: Equatable {
        var signedIn = false
        var owned: Bool? = nil
        var installed = false
        var status: LosslessLicence.Status? = nil
        var busy: String? = nil
        var progress: Double? = nil
        var message: String? = nil

        var usable: Bool { if installed, case .valid? = status { return true } else { return false } }

        var words: String {
            if let busy { return busy }
            if !signedIn { return "Sign in to Steam first." }
            guard installed else {
                if owned == false { return "This Steam account does not own Lossless Scaling." }
                return "Not set up. Playbox checks your Steam purchase and downloads Lossless Scaling with your account."
            }
            switch status {
            case .valid(let days)?: return "Ready. Steam purchase checked again within \(days) day\(days == 1 ? "" : "s")."
            case .expired?: return "Steam purchase check is more than a week old; verify again."
            case .otherAccount?: return "Set up with another Steam account."
            case .tampered?, nil: return "Stored Lossless Scaling record cannot be read; set it up again."
            }
        }
    }
}

// MARK: - Keychain & Prefix File Storage

enum LosslessFiles {
    private static var fm: FileManager { FileManager.default }
    static var root: URL {
        let dir = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("LosslessScaling", isDirectory: true)
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }
    static var sealedURL: URL { root.appendingPathComponent("Lossless.dll.sealed") }
    static var receiptURL: URL { root.appendingPathComponent("license.json") }
    static var prefixFolder: URL { MadeiraDock.drive.appendingPathComponent(LosslessControl.folder, isDirectory: true) }
    static var shaderFileURL: URL { prefixFolder.appendingPathComponent(LosslessControl.shaderFile) }
    static var controlFileURL: URL { prefixFolder.appendingPathComponent(LosslessControl.controlFile) }
    static var statusFileURL: URL { prefixFolder.appendingPathComponent(LosslessControl.statusFile) }

    static func deviceSecret() -> SymmetricKey {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "com.maxgariepy.madeira.lossless-scaling",
                                    kSecAttrAccount as String: "device"]
        var read = query; read[kSecReturnData as String] = true; read[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        if SecItemCopyMatching(read as CFDictionary, &out) == errSecSuccess, let data = out as? Data, data.count == 32 { return SymmetricKey(data: data) }
        let fresh = SymmetricKey(size: .bits256)
        var add = query
        add[kSecValueData as String] = fresh.withUnsafeBytes { Data($0) }
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemDelete(query as CFDictionary)
        SecItemAdd(add as CFDictionary, nil)
        return fresh
    }

    static func receiptKey() -> SymmetricKey { LosslessLicence.receiptKey(deviceSecret: deviceSecret()) }
    static var account: String? { SteamSignIn.accountName.map(LosslessLicence.account(name:)) }

    static func receipt() -> LosslessLicence.Receipt? {
        (try? Data(contentsOf: receiptURL)).flatMap { try? JSONDecoder().decode(LosslessLicence.Receipt.self, from: $0) }
    }

    static func save(_ r: LosslessLicence.Receipt) {
        if let data = try? JSONEncoder().encode(r) { try? data.write(to: receiptURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication]) }
    }

    static var fileBytes: Int? { (try? fm.attributesOfItem(atPath: sealedURL.path)[.size] as? Int) ?? nil }

    static func status(_ receipt: LosslessLicence.Receipt?) -> LosslessLicence.Status? {
        guard let receipt else { return nil }
        return LosslessLicence.status(of: receipt, now: Date(), signedInAccount: account, key: receiptKey())
    }

    static func dllData() -> Data? {
        guard fileBytes != nil, var r = receipt(), case .valid? = status(r), let account,
              let sealed = try? Data(contentsOf: sealedURL), let file = try? LosslessLicence.open(sealed, deviceSecret: deviceSecret(), account: account) else { return nil }
        r = LosslessLicence.seen(r, now: Date(), key: receiptKey())
        save(r)
        return file
    }

    static func removeSessionFiles() {
        try? fm.removeItem(at: shaderFileURL)
        try? fm.removeItem(at: controlFileURL)
        try? fm.removeItem(at: statusFileURL)
    }

    static func prepareForGame() -> Bool {
        guard let dll = dllData(), let box = LosslessShaders.container(from: dll) else { return false }
        try? fm.createDirectory(at: prefixFolder, withIntermediateDirectories: true)
        do { try box.write(to: shaderFileURL, options: [.atomic]) } catch { return false }
        return true
    }

    static func write(_ control: LosslessControl.Control, hz: Int) {
        try? fm.createDirectory(at: prefixFolder, withIntermediateDirectories: true)
        try? control.text(hz: hz).write(to: controlFileURL, atomically: true, encoding: .utf8)
    }
}

// MARK: - Live Engine Bridge

nonisolated(unsafe) private var losslessGenerating = false

/// Manages Lossless Scaling Steam verification, sealed shader storage, and DXMT LSFG session lifecycle.
@MainActor
final class LosslessScalingEngine: ObservableObject {
    static let shared = LosslessScalingEngine()

    @Published private(set) var busy: String?
    @Published private(set) var progress: Double?
    @Published private(set) var message: String?
    @Published private(set) var owned: Bool?
    @Published private(set) var receipt: LosslessLicence.Receipt?
    @Published private(set) var fileBytes: Int?
    @Published private(set) var control = LosslessControl.Control()
    private(set) var live = false

    private let fm = FileManager.default

    private init() { reload() }

    var signedIn: Bool { SteamSignIn.isSignedIn }
    var installed: Bool { fileBytes != nil }
    var status: LosslessLicence.Status? { LosslessFiles.status(receipt) }
    var usable: Bool { if installed, case .valid? = status { return true } else { return false } }

    var setup: LosslessControl.Setup {
        LosslessControl.Setup(signedIn: signedIn, owned: owned, installed: installed, status: status, busy: busy, progress: progress, message: message)
    }

    func reload() {
        receipt = LosslessFiles.receipt()
        fileBytes = LosslessFiles.fileBytes
    }

    @discardableResult
    func verify() async -> Bool {
        guard signedIn, let account = LosslessFiles.account else { message = "Sign in to Steam first."; return false }
        guard busy == nil else { return false }
        busy = "Checking your Steam purchase\u{2026}"; message = nil
        defer { busy = nil }
        do {
            if try await SteamOwnedLibrary.shared.licenceNow(appID: UInt32(LosslessLicence.appID)) {
                owned = true
                LosslessFiles.save(LosslessLicence.issue(account: account, now: Date(), key: LosslessFiles.receiptKey()))
                reload()
                LogStore.shared.log("[lossless] Steam lists Lossless Scaling on this account: receipt renewed")
                return true
            }
            owned = false
            if installed || receipt != nil {
                remove()
                message = "This Steam account has no license for Lossless Scaling anymore, so the stored file was removed."
            } else {
                message = "This Steam account does not own Lossless Scaling."
            }
            LogStore.shared.log("[lossless] Steam does not list Lossless Scaling on this account")
            return false
        } catch {
            message = "Checking your Steam purchase did not work: " + SteamSignIn.message(error)
            return false
        }
    }

    func download() async {
        guard busy == nil else { return }
        guard await verify(), let account = LosslessFiles.account else { return }
        busy = "Downloading from Steam\u{2026}"; progress = 0; message = nil
        defer { busy = nil; progress = nil }
        let work = LosslessFiles.root.appendingPathComponent("download", isDirectory: true)
        try? fm.removeItem(at: work)
        defer { try? fm.removeItem(at: work) }
        do {
            try fm.createDirectory(at: work, withIntermediateDirectories: true)
            let folder = try await SteamOwnedLibrary.shared.downloadForApp(appID: UInt32(LosslessLicence.appID), steamApps: work) { [weak self] p in
                self?.progress = p.totalBytes > 0 ? min(1, Double(p.doneBytes) / Double(p.totalBytes)) : nil
                self?.busy = p.phase == .finishing ? "Finishing\u{2026}" : "Downloading from Steam\u{2026}"
            }
            guard let dll = fm.enumerator(at: folder, includingPropertiesForKeys: nil)?.compactMap({ $0 as? URL }).first(where: { $0.lastPathComponent.lowercased() == "lossless.dll" }),
                  let data = try? Data(contentsOf: dll), data.count > 1024 else {
                message = "The download finished but Lossless.dll was not in it."
                return
            }
            guard LosslessShaders.container(from: data) != nil else {
                message = "This version of Lossless Scaling does not contain the LSFG 3.1 frame generation shaders."
                return
            }
            busy = "Sealing the file on this device\u{2026}"
            let sealed = try LosslessLicence.seal(data, deviceSecret: LosslessFiles.deviceSecret(), account: account)
            try sealed.write(to: LosslessFiles.sealedURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            LogStore.shared.log("[lossless] Lossless.dll sealed on this device: \(data.count) bytes, sha256 \(LosslessLicence.sha256(data).prefix(16))")
            reload()
        } catch is CancellationError {
            message = "Cancelled."
        } catch {
            message = "Downloading Lossless Scaling did not work: " + SteamSignIn.message(error)
        }
    }

    func remove() {
        try? fm.removeItem(at: LosslessFiles.sealedURL)
        try? fm.removeItem(at: LosslessFiles.receiptURL)
        try? fm.removeItem(at: LosslessFiles.root.appendingPathComponent("download", isDirectory: true))
        LosslessFiles.removeSessionFiles()
        reload()
    }

    /// Writes `lsfg.bin` and `lsfg.ctl` into the prefix when `lossless-scaling` is enabled, exporting `MADEIRA_LSFG_CTL` and `MADEIRA_LSFG_SHADERS`.
    nonisolated static func launch() -> String? {
        LosslessFiles.removeSessionFiles()
        unsetenv("MADEIRA_LSFG_CTL")
        unsetenv("MADEIRA_LSFG_SHADERS")
        guard let generated = LosslessControl.generated(MadeiraConfig.gameValue(LosslessControl.key) ?? MadeiraConfig.get(LosslessControl.key)) else { return nil }
        guard LosslessFiles.prepareForGame() else {
            let setup = LosslessControl.Setup(signedIn: SteamSignIn.isSignedIn, installed: LosslessFiles.fileBytes != nil, status: LosslessFiles.status(LosslessFiles.receipt()))
            return "[lossless] this game asks for Lossless Scaling frame generation, but it is not ready (\(setup.words)): off for this session"
        }
        let quality = (MadeiraConfig.gameValue(LosslessControl.qualityKey) ?? MadeiraConfig.get(LosslessControl.qualityKey)) == "1"
        let flow = LosslessControl.flow(MadeiraConfig.gameValue(LosslessControl.flowKey) ?? MadeiraConfig.get(LosslessControl.flowKey))
        let start = LosslessControl.Control(enabled: true, generated: generated, flow: flow, force: false, measure: false, performance: !quality)
        let hz = ProMotionIntent.panelMaxFPS
        LosslessFiles.write(start, hz: hz)
        setenv("MADEIRA_LSFG_CTL", LosslessControl.windowsControlPath, 1)
        setenv("MADEIRA_LSFG_SHADERS", LosslessControl.windowsShaderPath, 1)
        _ = madeira_fgl_set(0)
        madeira_lsfg_set_shown(Int32(generated + 1))
        DispatchQueue.main.async { MainActor.assumeIsolated { shared.sessionStarted(start) } }
        return "[lossless] Lossless Scaling frame generation on for this session: \(generated) added per frame, flow 1/\(flow), \(quality ? "quality" : "lighter") passes; "
            + "control file \(LosslessControl.windowsControlPath); MetalFX frame generation off; frame-rate limit counts every frame shown"
    }

    private func sessionStarted(_ start: LosslessControl.Control) {
        live = true
        control = start
        losslessGenerating = start.enabled
        ProMotionIntent.apply(mode: madeira_get_vsync_locked())
    }

    nonisolated static var needsTopRate: Bool { losslessGenerating }

    func apply(_ new: LosslessControl.Control) {
        guard live else { return }
        var next = new
        if next.enabled, !fm.fileExists(atPath: LosslessFiles.shaderFileURL.path), !LosslessFiles.prepareForGame() { next.enabled = false }
        control = next
        LosslessFiles.write(next, hz: ProMotionIntent.panelMaxFPS)
        losslessGenerating = next.enabled
        madeira_lsfg_set_shown(next.enabled && !next.measure ? Int32(next.generated + 1) : 1)
        ProMotionIntent.apply(mode: madeira_get_vsync_locked())
        LogStore.shared.log("[lossless] live: \(next.enabled ? "on, \(next.generated) added" : "off"), flow 1/\(next.flow), \(next.performance ? "lighter" : "quality") passes"
                            + (next.force ? ", always" : "") + (next.measure ? ", measure only" : ""))
    }

    func engineStatus() -> [String: String] {
        guard live, let text = try? String(contentsOf: LosslessFiles.statusFileURL, encoding: .utf8) else { return [:] }
        return LosslessControl.parse(status: text)
    }

    func sessionEnded() {
        LosslessFiles.removeSessionFiles()
        guard live else { return }
        live = false
        control = LosslessControl.Control()
        losslessGenerating = false
        madeira_lsfg_set_shown(1)
        _ = madeira_fgl_set(-1)
    }
}
