// SPDX-License-Identifier: GPL-3.0-only
// Copyright 2026 thebcd69 (BCD)
// Portions copyright 2026 The Porthole authors: code taken from https://github.com/tylerkaska112/Porthole (commit 99ec315, patch 0196)
// under GPL-3.0-or-later and modified for BCD in November 2026. Adapted for Madeira engine wiring. See THIRD-PARTY-NOTICES.md.

import Foundation
import CoreGraphics
import os

// MARK: - Present-FX MetalFX / Fit Upscaling

/// MetalFX upscaling value helpers and route resolution (`metalfx-upscale` and `env.MADEIRA_PRESENT_FX`).
enum UpscaleModel {
    static let key = "metalfx-upscale"
    /// Enables winemetal's live presenter upscaling and pre-upscale frame generation.
    static let presentFXKey = "env.MADEIRA_PRESENT_FX"
    /// The value of "To the screen".
    static let fit = "fit"
    /// Named indirectly so config catalog scanners do not mistake this reader for its home.
    static let argumentsVariable = "MADEIRA_ARGS"

    /// What a session start does about upscaling.
    enum Route: Equatable {
        /// No scaler anywhere.
        case off
        /// Engine path: DXMT's MetalFX swapchain at this factor for D3D11; D3D12 reads the key itself.
        case engine(factor: Double)
        /// Presenter path: MADEIRA_PFX_UPSCALE value ("off", "fit", or a factor).
        case presenter(String)
    }

    /// "To the screen" factor for a picture of `width x height`, or nil if under 1.1x or size invalid.
    static func fitFactor(width: Int, height: Int, screenLong: Int, screenShort: Int) -> Double? {
        guard width > 0, height > 0, screenLong > 0, screenShort > 0 else { return nil }
        let sw = Double(width >= height ? screenLong : screenShort)
        let sh = Double(width >= height ? screenShort : screenLong)
        let factor = min(2, min(sw / Double(width), sh / Double(height)))
        return factor >= 1.1 ? (factor * 1000).rounded() / 1000 : nil
    }

    /// Parses a numeric factor (clamped to [1.1, 2.0]).
    static func factor(_ value: String?) -> Double? {
        guard let value, let f = Double(value), f >= 1.1 else { return nil }
        return min(f, 2)
    }

    /// Resolves whether a session uses the presenter, a precomputed engine factor, or passes through unchanged (nil).
    static func route(value: String?, presentFX: Bool, desktop: (width: Int, height: Int)?, screenLong: Int, screenShort: Int) -> Route? {
        let value = (value ?? "").trimmingCharacters(in: .whitespaces)
        if presentFX {
            if value == fit { return .presenter(fit) }
            if let f = factor(value) { return .presenter(String(format: "%g", f)) }
            return .presenter("off")
        }
        guard value == fit else { return nil }
        guard let desktop, let f = fitFactor(width: desktop.width, height: desktop.height, screenLong: screenLong, screenShort: screenShort) else { return .off }
        return .engine(factor: f)
    }

    /// Parses the desktop size out of launch arguments ("/desktop=shell,1408x648 ...").
    static func desktopSize(arguments: String?) -> (width: Int, height: Int)? {
        guard let arguments, let start = arguments.range(of: "/desktop=") else { return nil }
        let token = arguments[start.upperBound...].prefix { !$0.isWhitespace }
        guard let comma = token.firstIndex(of: ",") else { return nil }
        let size = token[token.index(after: comma)...].lowercased().split(separator: "x").compactMap { Int($0) }
        guard size.count == 2, size[0] >= 320, size[1] >= 200, size[0] <= 8192, size[1] <= 8192 else { return nil }
        return (size[0], size[1])
    }

    /// Presenter upscaling status reported by `madeira_pfx_status`.
    struct Status: Equatable {
        var mode = 0
        var gameWidth = 0, gameHeight = 0, shownWidth = 0, shownHeight = 0
        var kind = 0

        var words: String {
            guard gameWidth > 0, gameHeight > 0 else { return "The game has not drawn a frame yet." }
            let game = "\(gameWidth) × \(gameHeight)"
            if shownWidth == gameWidth && shownHeight == gameHeight {
                return mode == 2
                    ? "The game draws \(game), about as large as this screen already: nothing to enlarge. Choose a smaller resolution on the game's page to gain frames."
                    : "The game draws \(game) and it is shown as it is."
            }
            let how = kind == 2 ? "a plain enlargement: MetalFX cannot do this pair of sizes" : "MetalFX"
            return "The game draws \(game); the screen gets \(shownWidth) × \(shownHeight) (\(how))."
        }
    }
}

/// Engine bridge for winemetal's live presenter upscaling (`madeira_pfx_*`).
@MainActor enum PresentFXEngine {
    /// True while the current session started with `env.MADEIRA_PRESENT_FX = 1`.
    nonisolated static var live: Bool {
        guard let v = getenv("MADEIRA_PRESENT_FX") else { return false }
        return String(cString: v) == "1"
    }

    nonisolated private static func setting(_ key: String) -> String? {
        MadeiraConfig.gameValue(key) ?? MadeiraConfig.get(key)
    }

    /// Configures `MADEIRA_PFX_UPSCALE` / `DXMT_METALFX_SPATIAL_SWAPCHAIN` before Wine env setup when `MADEIRA_PRESENT_FX=1` or `"fit"` is active.
    nonisolated static func launch() -> (option: String?, log: String)? {
        let value = setting(UpscaleModel.key)
        let on = setting(UpscaleModel.presentFXKey) == "1"
        let screen = ResolutionChoices.screen.pixels
        let long = Int(max(screen.width, screen.height)), short = Int(min(screen.width, screen.height))
        let desktop = UpscaleModel.desktopSize(arguments: getenv(UpscaleModel.argumentsVariable).map { String(cString: $0) })
            ?? { let d = ResolutionChoices.defaultSize(); return (width: d.0, height: d.1) }()
        guard let route = UpscaleModel.route(value: value, presentFX: on, desktop: desktop, screenLong: long, screenShort: short) else { return nil }
        madeira_pfx_set_screen(Int32(long), Int32(short))
        switch route {
        case .presenter(let choice):
            unsetenv("DXMT_METALFX_SPATIAL_SWAPCHAIN")
            setenv("MADEIRA_PFX_UPSCALE", choice, 1)
            return (nil, "present-fx: the presenter enlarges the picture (upscaling \(choice), screen \(long)x\(short))")
        case .engine(let factor):
            unsetenv("MADEIRA_PFX_UPSCALE")
            setenv("DXMT_METALFX_SPATIAL_SWAPCHAIN", "1", 1)
            return ("d3d11.metalSpatialUpscaleFactor=\(factor)",
                    "MetalFX upscaling: to the screen is \(factor)x for a \(desktop.width)x\(desktop.height) desktop on a \(long)x\(short) screen (D3D11; D3D12 computes per swapchain)")
        case .off:
            unsetenv("MADEIRA_PFX_UPSCALE")
            unsetenv("DXMT_METALFX_SPATIAL_SWAPCHAIN")
            return (nil, "MetalFX upscaling: to the screen needs no scaler for a \(desktop.width)x\(desktop.height) desktop on a \(long)x\(short) screen")
        }
    }

    static var status: UpscaleModel.Status {
        var gw: Int32 = 0, gh: Int32 = 0, sw: Int32 = 0, sh: Int32 = 0, kind: Int32 = 0
        let mode = madeira_pfx_status(&gw, &gh, &sw, &sh, &kind)
        return UpscaleModel.Status(mode: Int(max(0, mode)), gameWidth: Int(gw), gameHeight: Int(gh), shownWidth: Int(sw), shownHeight: Int(sh), kind: Int(kind))
    }

    static func sessionEnded() {
        madeira_pfx_session_reset()
    }

    static func chosen(_ value: String) {
        guard live else { return }
        if value == UpscaleModel.fit {
            madeira_pfx_set_upscale(2, 0)
        } else if let f = UpscaleModel.factor(value) {
            madeira_pfx_set_upscale(1, Int32((f * 1000).rounded()))
        } else {
            madeira_pfx_set_upscale(0, 0)
        }
        LogStore.shared.log("[feel] MetalFX upscaling \(value.isEmpty ? "off" : value) now, while the game runs")
    }
}

// MARK: - Live MetalFX Frame Generation

/// Live status reported by `madeira_fgl_status`.
struct FrameGenLiveStatus: Equatable {
    enum State: Int32 { case off = 0, waiting = 1, generating = 2, paused = 3, unsupported = 4, measuring = 5 }
    var state: State = .off
    var width = 0, height = 0
    var gameFPS = 0.0, generatedFPS = 0.0
    var gpuBusy: Double? = nil

    init(state: State = .off, width: Int = 0, height: Int = 0, gameFPS: Double = 0, generatedFPS: Double = 0, gpuBusy: Double? = nil) {
        self.state = state; self.width = width; self.height = height
        self.gameFPS = gameFPS; self.generatedFPS = generatedFPS; self.gpuBusy = gpuBusy
    }

    init(raw: Int32, width: Int32, height: Int32, gameFPS: Double, generatedFPS: Double, gpuBusy: Double) {
        self.init(state: State(rawValue: raw) ?? .waiting, width: Int(width), height: Int(height),
                  gameFPS: gameFPS.isFinite ? max(0, gameFPS) : 0, generatedFPS: generatedFPS.isFinite ? max(0, generatedFPS) : 0,
                  gpuBusy: gpuBusy >= 0 && gpuBusy.isFinite ? min(1, gpuBusy) : nil)
    }

    private var busyWords: String? { gpuBusy.map { "\(Int(($0 * 100).rounded()))%" } }
    private var sizeWords: String? { width > 0 && height > 0 ? "\(width) × \(height)" : nil }

    var words: String {
        switch state {
        case .off:
            return "Off."
        case .waiting:
            return "On. Waiting for frame pairs or headroom under the display refresh ceiling."
        case .generating:
            var out = "Making \(Int(generatedFPS.rounded())) extra frames/s for \(Int(gameFPS.rounded())) FPS"
            if let size = sizeWords { out += " on \(size)" }
            out += "."
            if let busy = busyWords { out += " GPU busy \(busy)." }
            return out
        case .paused:
            return "Paused: GPU busy" + (busyWords.map { " (\($0))" } ?? "") + "; resumes when headroom returns."
        case .unsupported:
            return "Unsupported on this device or pixel format."
        case .measuring:
            return "Measuring frame generation cost without presenting generated frames."
        }
    }
}

/// Engine bridge for winemetal's live MetalFX frame generation (`madeira_fgl_*`).
@MainActor enum FrameGenLiveEngine {
    static let guardKey = "env.MADEIRA_FRAMEGEN_GPU_GUARD"

    /// This session can switch frame generation live (`env.MADEIRA_PRESENT_FX = 1` on iOS 26+).
    nonisolated static var live: Bool {
        guard #available(iOS 26.0, *), let v = getenv("MADEIRA_PRESENT_FX") else { return false }
        return String(cString: v) == "1"
    }

    /// Frame generation is currently active inside winemetal.
    nonisolated static var on: Bool { live && madeira_fgl_get() != 0 }

    /// Requires full panel refresh headroom while live frame generation is running.
    nonisolated static var needsTopRate: Bool { on }

    static var status: FrameGenLiveStatus {
        var w: Int32 = 0, h: Int32 = 0, game = 0.0, generated = 0.0, busy = -1.0
        let raw = madeira_fgl_status(&w, &h, &game, &generated, &busy)
        return FrameGenLiveStatus(raw: raw, width: w, height: h, gameFPS: game, generatedFPS: generated, gpuBusy: busy)
    }

    private(set) static var measuring = false
    private static var guardSet: Bool?

    static func guardOn(_ profile: GameProfile? = nil) -> Bool {
        if let set = guardSet { return set }
        return (profile?.values[guardKey] ?? MadeiraConfig.get(guardKey)) != "0"
    }

    static func switched(on: Bool) {
        guard live else { return }
        let now = madeira_fgl_set(on ? 1 : 0) != 0
        if !on, measuring { measuring = false; madeira_fgl_set_measure(0) }
        ProMotionIntent.apply(mode: madeira_get_vsync_locked())
        LogStore.shared.log("[feel] frame generation \(on ? "on" : "off") live (engine=\(now ? "on" : "off"))")
    }

    static func setGuard(_ on: Bool, limit: Int32? = nil) {
        guard live else { return }
        guardSet = on
        let effective = limit.flatMap { $0 >= 50 ? $0 : nil }
        madeira_fgl_set_guard(on ? (effective ?? 1) : 0)
        LogStore.shared.log("[feel] frame generation GPU guard: \(on ? "on" : "off")")
    }

    static func setMeasuring(_ on: Bool) {
        guard live else { return }
        measuring = on
        madeira_fgl_set_measure(on ? 1 : 0)
    }

    static func sessionEnded() {
        guardSet = nil
        measuring = false
        madeira_fgl_session_reset()
    }
}

// MARK: - VideoToolbox Optical-Flow Frame Interpolation

/// VideoToolbox low-latency frame interpolation settings and status model (`vt-interpolation`).
enum VTInterpModel {
    static let key = "vt-interpolation"
    static let variable = "MADEIRA_VT_INTERP"
    static let presentKey = "env.MADEIRA_PRESENT_FX"
    /// Set when Lossless Scaling owns frame generation in the current session.
    static let losslessVariable = "MADEIRA_LSFG_CTL"

    static func frames(_ value: String?) -> Int {
        switch value?.trimmingCharacters(in: .whitespaces) {
        case "1": return 1
        case "3": return 3
        default: return 0
        }
    }

    enum Start: Equatable {
        case off
        case on(Int)
        case refused(String)

        var log: String? {
            switch self {
            case .off: return nil
            case .on(let n):
                return "[vt-interp] Apple frame interpolation on for this session: up to \(n) picture\(n == 1 ? "" : "s") between two frames (\(VTInterpModel.variable)=\(n)); MetalFX frame generation off"
            case .refused(let why):
                return "[vt-interp] this game asks for Apple frame interpolation, but \(why): off for this session"
            }
        }
    }

    static func start(line: String?, ios26: Bool, lossless: Bool, presentFX: Bool) -> Start {
        let n = frames(line)
        guard n > 0 else { return .off }
        guard ios26 else { return .refused("it needs iOS 26") }
        guard !lossless else { return .refused("Lossless Scaling frame generation runs in this session") }
        guard presentFX else { return .refused("Live upscaling and frame generation (\(presentKey) = 1) is off for it") }
        return .on(n)
    }

    struct Status: Equatable {
        enum State: Int32 { case off = 0, loading = 1, ready = 2, making = 3, impossible = 4 }
        var state: State = .off
        var width = 0, height = 0
        var gameFPS = 0.0, generatedFPS = 0.0
        var pairMs = 0.0
        var why = ""

        init(state: State = .off, width: Int = 0, height: Int = 0, gameFPS: Double = 0, generatedFPS: Double = 0, pairMs: Double = 0, why: String = "") {
            self.state = state; self.width = width; self.height = height
            self.gameFPS = gameFPS; self.generatedFPS = generatedFPS; self.pairMs = pairMs; self.why = why
        }

        init(raw: Int32, width: Int32, height: Int32, gameFPS: Double, generatedFPS: Double, pairMs: Double, why: String) {
            self.init(state: State(rawValue: raw) ?? .loading, width: Int(width), height: Int(height),
                      gameFPS: gameFPS.isFinite ? max(0, gameFPS) : 0, generatedFPS: generatedFPS.isFinite ? max(0, generatedFPS) : 0,
                      pairMs: pairMs.isFinite ? max(0, pairMs) : 0, why: why)
        }
    }
}

nonisolated(unsafe) private var vtInterpHolds = false

/// Engine bridge for VideoToolbox low-latency frame interpolation (`madeira_vti_*`).
@MainActor enum VTInterpEngine {
    nonisolated static var live: Bool { getenv(VTInterpModel.variable) != nil }
    private(set) static var on = true
    nonisolated static var needsTopRate: Bool { vtInterpHolds }

    nonisolated static func launch() -> String? {
        unsetenv(VTInterpModel.variable)
        var ios26 = false
        if #available(iOS 26.0, *) { ios26 = true }
        let presentFX = (MadeiraConfig.gameValue(VTInterpModel.presentKey) ?? MadeiraConfig.get(VTInterpModel.presentKey)) == "1"
        let lossless = getenv(VTInterpModel.losslessVariable) != nil
        let line = MadeiraConfig.gameValue(VTInterpModel.key) ?? MadeiraConfig.get(VTInterpModel.key)
        let start = VTInterpModel.start(line: line, ios26: ios26, lossless: lossless, presentFX: presentFX)
        if case .on(let frames) = start {
            setenv(VTInterpModel.variable, String(frames), 1)
            _ = madeira_fgl_set(0)
            DispatchQueue.main.async { MainActor.assumeIsolated { sessionStarted() } }
        }
        return start.log
    }

    private static func sessionStarted() {
        on = true
        vtInterpHolds = true
        ProMotionIntent.apply(mode: madeira_get_vsync_locked())
    }

    static var status: VTInterpModel.Status {
        var w: Int32 = 0, h: Int32 = 0, game = 0.0, generated = 0.0, pair = 0.0
        let raw = madeira_vti_status(&w, &h, &game, &generated, &pair)
        var why = ""
        if raw == VTInterpModel.Status.State.impossible.rawValue {
            var text = [CChar](repeating: 0, count: 240)
            if madeira_vti_why(&text, Int32(text.count)) > 0 { why = String(cString: text) }
        }
        return VTInterpModel.Status(raw: raw, width: w, height: h, gameFPS: game, generatedFPS: generated, pairMs: pair, why: why)
    }

    static func switched(on new: Bool) {
        guard live else { return }
        on = madeira_vti_set(new ? 1 : 0) != 0
        vtInterpHolds = on
        ProMotionIntent.apply(mode: madeira_get_vsync_locked())
        LogStore.shared.log("[feel] Apple frame interpolation \(new ? "on" : "off") live (engine=\(on ? "on" : "off"))")
    }

    static func sessionEnded() {
        madeira_vti_session_ended()
        vtInterpHolds = false
        on = true
    }

    nonisolated static func probe(done: @escaping @MainActor (String) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            var text = [CChar](repeating: 0, count: 16384)
            _ = madeira_vti_probe(&text, Int32(text.count))
            let lines = String(cString: text)
            DispatchQueue.main.async { MainActor.assumeIsolated { done(lines) } }
        }
    }
}
