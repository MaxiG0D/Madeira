// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md
//
// A game's page: its art and Play (or Install, or its download) on the left, its own
// settings on the right in four tabs (LB and RB). Each row changes in place with left
// and right. The settings are the ones Game details keeps (the library entry,
// LibraryPrefs, the game's config file), so both interfaces show the same values;
// everything else is one press away in the standard page (More).

import SwiftUI

// MARK: - Starting a game

private struct CouchPlayKey: EnvironmentKey { static let defaultValue: (LibraryEntry) -> Void = { _ in } }
extension EnvironmentValues {
    /// ContentView's start of a library game, for any couch screen with a Play button.
    var couchPlay: (LibraryEntry) -> Void {
        get { self[CouchPlayKey.self] }
        set { self[CouchPlayKey.self] = newValue }
    }
}

@MainActor
enum CouchLauncher {
    /// Starts an installed game as Game details' Play does, with the same checks. The
    /// starting screen fades in over the couch on its own: Game details' flood out of
    /// the Play button (LaunchCurtain) grows to grey and gathers into a cover, which
    /// reads as a zoom in and back out from a couch screen.
    static func start(_ entry: LibraryEntry, play: @escaping (LibraryEntry) -> Void) {
        let model = LibraryModel.shared
        if let blocker = LibraryLaunchGate.blocker(for: entry) { model.error = blocker; return }
        model.prepare(entry)
        LogStore.shared.log("[couch] play \(entry.title)")
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) {
            model.save(entry); play(entry)
        }
    }
}

/// Play, Install, or the running download with Pause and Resume, for one game.
struct CouchPlayButton: View {
    let title: CouchTitle
    let id: String
    /// Settings changed on the page, saved before the game starts.
    var entry: LibraryEntry? = nil
    @ObservedObject private var catalog = CouchCatalog.shared
    @ObservedObject private var model = LibraryModel.shared
    @Environment(\.couchPlay) private var play

    var body: some View {
        let transfer = catalog.transfers[title.id]
        Group {
            if let transfer {
                CouchDownloadFace(transfer: transfer)
            } else if title.installed {
                CouchButtonFace(title: model.startingJIT != nil ? "Starting" : "Play", symbol: "play.fill", primary: true)
            } else {
                CouchButtonFace(title: "Install", symbol: "arrow.down", primary: true)
            }
        }
        .couchFocusable(id, activate: activate)
    }

    private func activate() {
        if let transfer = catalog.transfers[title.id] {
            if transfer.state == .active || transfer.state == .queued { catalog.pause(title) } else { install() }
            return
        }
        if title.installed {
            guard model.startingJIT == nil, let entry = entry ?? catalog.entry(for: title) else { return }
            CouchLauncher.start(entry, play: play)
        } else {
            install()
        }
    }

    private func install() {
        catalog.install(title)
        if catalog.transfers[title.id] == nil, let problem = catalog.storeError(title) { model.error = problem }
    }
}

/// The download in Play's place: its share and Pause or Resume.
struct CouchDownloadFace: View {
    let transfer: CouchTransfer
    @Environment(\.couchFocused) private var focused

    var body: some View {
        let running = transfer.state == .active || transfer.state == .queued
        HStack(spacing: 16) {
            Image(systemName: running ? "pause.fill" : "arrow.clockwise")
                .font(.system(size: 18, weight: .bold))
            VStack(alignment: .leading, spacing: 8) {
                Text(label).font(Couch.body(18, .bold)).monospacedDigit()
                CouchProgress(transfer: transfer, height: 5).frame(width: 150)
            }
        }
        .foregroundStyle(focused ? Couch.ground : Couch.text)
        .padding(.horizontal, 26)
        .frame(height: 60)
        .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(focused ? Couch.text : Color.white.opacity(0.12)))
        .couchRing(radius: 14, lift: 1.04)
    }

    private var label: String {
        switch transfer.state {
        case .queued: return "Queued"
        case .paused: return "Paused  \(Int(transfer.fraction * 100))%"
        case .failed: return "Retry"
        case .active: return "\(Int(transfer.fraction * 100))%"
        }
    }
}

// MARK: - Page

struct CouchGamePage: View {
    let titleID: String
    let play: (LibraryEntry) -> Void
    let back: () -> Void
    let moreSettings: (LibraryEntry) -> Void

    enum Tab: String, CaseIterable { case display = "Display", performance = "Performance", controls = "Controls", compatibility = "Compatibility" }

    @ObservedObject private var catalog = CouchCatalog.shared
    @ObservedObject private var model = LibraryModel.shared
    @ObservedObject private var focus = CouchFocus.shared
    @ObservedObject private var dock = MadeiraDockModel.shared
    @State private var entry: LibraryEntry?
    @State private var prefs = BCDGameValues()
    @State private var tab = Tab.display
    @State private var loaded = false
    @State private var info: CouchInstallInfo?
    @State private var confirmUninstall = false

    private var title: CouchTitle? { catalog.title(titleID) }

    var body: some View {
        GeometryReader { geo in
            HStack(spacing: 0) {
                if let title { side(title, size: geo.size) }
                settings
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .ignoresSafeArea(edges: [.top, .bottom])
        .couchScope("game", hints: hints, handlers: handlers)
        .onAppear(perform: load)
        .onChange(of: title?.installed) { _, _ in load() }
        .task(id: "\(titleID) \(title?.installed == true) \(catalog.transfers[titleID] == nil)") {
            guard let title, !title.installed else {
                info = nil
                if case .ea(let id) = self.title?.key { await EALibrary.shared.checkForUpdate(id) }
                return
            }
            info = catalog.installInfo(title)
            await catalog.loadInstallInfo(title)
            info = catalog.installInfo(title)
        }
        .overlay {
            if confirmUninstall, let title {
                CouchConfirm(title: title.title, action: "Uninstall", symbol: "trash",
                             confirm: { confirmUninstall = false; catalog.uninstall(title) },
                             cancel: { confirmUninstall = false })
                    .transition(.opacity)
            }
        }
        .animation(Couch.fade, value: confirmUninstall)
        .onDisappear { if let entry { model.save(entry) } }
        .environment(\.couchPlay, play)
    }

    private func load() {
        guard let title, let found = catalog.entry(for: title) else { entry = nil; return }
        entry = found
        prefs = BCDGameValues(windowsPath: found.windowsPath)
        if found.steamAppID != nil { dock.refresh() }
        loaded = true
    }

    private var hints: [CouchHint] {
        var list = [CouchHint(button: .b, title: "Back")]
        if entry != nil { list.append(CouchHint(button: .x, title: "More")) }
        list.append(CouchHint(button: .y, title: title?.installed == true ? "Play" : "Install"))
        return list
    }

    private var handlers: CouchHandlers {
        CouchHandlers(
            buttons: [
                .b: back,
                .lb: { step(-1) }, .rb: { step(1) },
                .x: { if let entry { model.save(entry); moreSettings(entry) } },
                .y: { focus.setFocus("game.play"); focus.handle(.a) },
            ],
            initialFocus: { "game.play" }
        )
    }

    private func step(_ by: Int) {
        guard entry != nil else { return }
        let all = Tab.allCases
        let index = (all.firstIndex(of: tab)! + by + all.count) % all.count
        withAnimation(Couch.focusSpring) { tab = all[index] }
        if focus.focused?.hasPrefix("game.row.") == true {
            DispatchQueue.main.async { focus.setFocus(rows.first.map { "game.row." + $0.id }) }
        }
    }

    // MARK: Left

    @ViewBuilder private func side(_ title: CouchTitle, size: CGSize) -> some View {
        ZStack(alignment: .bottomLeading) {
            CouchArt(title: title, wide: false)
                .overlay {
                    LinearGradient(stops: [.init(color: .clear, location: 0.3),
                                           .init(color: Couch.ground.opacity(0.85), location: 0.72),
                                           .init(color: Couch.ground, location: 1)],
                                   startPoint: .top, endPoint: .bottom)
                }
            VStack(alignment: .leading, spacing: 22) {
                Text(title.title)
                    .font(Couch.title(40))
                    .lineLimit(3).minimumScaleFactor(0.6)
                HStack(spacing: 12) {
                    CouchPlayButton(title: title, id: "game.play", entry: entry)
                    if catalog.updateAvailable(title) {
                        CouchButtonFace(title: "Update", symbol: "arrow.down")
                            .couchFocusable("game.update") { catalog.install(title) }
                    }
                    if let entry {
                        CouchButtonFace(title: nil, symbol: "ellipsis")
                            .couchFocusable("game.more") { model.save(entry); moreSettings(entry) }
                            .accessibilityLabel("More settings")
                    }
                    if catalog.canUninstall(title), catalog.transfers[title.id] == nil {
                        CouchButtonFace(title: nil, symbol: "trash")
                            .couchFocusable("game.uninstall") { confirmUninstall = true }
                            .accessibilityLabel("Uninstall")
                    }
                }
            }
            .padding(.horizontal, 40)
            .padding(.bottom, 92)
        }
        .frame(width: min(440, size.width * 0.38), height: size.height)
        .clipped()
        .overlay(alignment: .topLeading) {
            Button(action: back) {
                Image(systemName: "chevron.left")
                    .font(.system(size: 18, weight: .bold))
                    .frame(width: 44, height: 44)
                    .background(Circle().fill(Couch.ground.opacity(0.6)))
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Back")
            .padding(.leading, 32).padding(.top, 30)
        }
    }

    // MARK: Right

    @ViewBuilder private var settings: some View {
        if entry != nil {
            VStack(alignment: .leading, spacing: 18) {
                HStack(spacing: 8) {
                    CouchShoulder(button: .lb)
                    ForEach(Tab.allCases, id: \.self) { item in
                        CouchPill(title: item.rawValue, selected: item == tab)
                            .couchFocusable("game.tab." + item.rawValue) {
                                withAnimation(Couch.focusSpring) { tab = item }
                            }
                    }
                    CouchShoulder(button: .rb)
                }
                .padding(.top, 34)
                ScrollViewReader { proxy in
                    ScrollView(showsIndicators: false) {
                        VStack(spacing: 8) {
                            ForEach(rows) { row in
                                CouchSettingRow(row: row)
                                    .couchFocusable("game.row." + row.id, activate: { row.change(1) }, adjust: row.change)
                            }
                        }
                        .padding(.vertical, 8)
                        .padding(.bottom, 80)
                        .id(tab)
                        .transition(.opacity)
                    }
                    .onChange(of: focus.focused) { _, id in
                        guard let id, id.hasPrefix("game.row.") else { return }
                        withAnimation(Couch.focusSpring) { proxy.scrollTo(id, anchor: .center) }
                    }
                }
                .animation(.easeInOut(duration: 0.2), value: tab)
            }
            .padding(.leading, 40)
            .padding(.trailing, Couch.margin)
        } else if let title, let transfer = catalog.transfers[title.id] {
            VStack(alignment: .leading, spacing: 16) {
                Text("\(Int(transfer.fraction * 100))%").font(Couch.title(64)).monospacedDigit()
                CouchProgress(transfer: transfer, height: 8).frame(maxWidth: 420)
                HStack(spacing: 24) {
                    if transfer.total > 0 { Text("\(CouchBytes.text(transfer.done)) / \(CouchBytes.text(transfer.total))") }
                    if transfer.state == .active, transfer.bytesPerSecond > 0 {
                        Text(CouchBytes.text(UInt64(transfer.bytesPerSecond)) + "/s")
                    }
                }
                .font(Couch.body(17, .medium)).monospacedDigit()
                .foregroundStyle(Couch.secondary)
            }
            .padding(48)
            .frame(maxHeight: .infinity)
        } else if let info {
            CouchInstallFigures(info: info)
                .padding(48)
                .frame(maxHeight: .infinity)
        }
    }

    // MARK: Rows

    private var rows: [CouchSetting] {
        guard let entry else { return [] }
        let path = entry.windowsPath
        switch tab {
        case .display:
            var resolutions = ResolutionChoices.groups().flatMap(\.choices).map { ($0.value, $0.label) }
            if !resolutions.contains(where: { $0.0 == entry.resolution }) {
                resolutions.append((entry.resolution, entry.resolution.replacingOccurrences(of: "x", with: " × ")))
            }
            var fps: [(Int, String)] = []
            if ProMotionIntent.has30Cap || entry.fpsMode == 3 { fps.append((3, "30")) }
            if ProMotionIntent.has40Cap || entry.fpsMode == 4 { fps.append((4, "40")) }
            fps += [(1, "60"), (0, "Display maximum"), (2, "Uncapped")]
            return [
                .choice("resolution", "Resolution", resolutions, entry.resolution) { set(\.resolution, $0) },
                .choice("scaling", "Scaling", DisplayMode.allCases.map { ($0.rawValue, $0.label) }, entry.displayMode.rawValue) { set(\.display, $0) },
                .choice("metalfx", "Upscaling", [(0.0, "Off"), (1.5, "MetalFX 1.5×"), (2.0, "MetalFX 2×")], entry.metalFXUpscale ?? 0) {
                    set(\.metalFXUpscale, $0 == 0 ? nil : $0)
                },
                .toggle("framegen", "Frame generation", entry.frameGeneration ?? false) { set(\.frameGeneration, $0 ? true : nil) },
                .choice("fps", "Frame limit", fps, entry.fpsMode) { set(\.fpsMode, $0) },
                .toggle("overlay", "Performance overlay", entry.performance) { set(\.performance, $0) },
            ]
        case .performance:
            var list: [CouchSetting] = [
                .choice("cores", "CPU cores", [(0, "Automatic"), (1, "1"), (2, "2"), (4, "4"), (6, "6")], entry.cpuCount ?? 0) {
                    set(\.cpuCount, $0 == 0 ? nil : $0)
                },
                .choice("x87", "x87 precision", [(LibraryEntry.X87Precision.automatic, "Automatic"), (LibraryEntry.X87Precision.reduced, "Reduced"), (LibraryEntry.X87Precision.full, "Full")],
                        entry.x87Precision) { set(\.x87Precision, $0) },
                .toggle("avx", "AVX and AVX2", prefs.avx) { on in prefs.avx = on; LibraryPrefs.setAVX(on, for: path) },
                .toggle("reservations", "Large memory reservations", entry.largeReservations ?? false) { set(\.largeReservations, $0 ? true : nil) },
            ]
            if SyncEngine.current == .fastsync {
                list.append(.toggle("fastsync", "Fast synchronization", entry.fastSync ?? true) { set(\.fastSync, $0) })
            }
            return list
        case .controls:
            var list: [CouchSetting] = []
            if GamepadInput.keyboardMouseAvailable {
                list.append(.choice("pad", "Controller", [("", "Game's own"), ("dinput", "XInput and DirectInput"), ("keys", "Keyboard and mouse")],
                                    entry.controllerMode ?? "") { set(\.controllerMode, $0.isEmpty ? nil : $0) })
            }
            list += [
                .toggle("touch", "Touch controls", entry.touchControls) { set(\.touchControls, $0) },
                .choice("opacity", "Control opacity", [0.25, 0.4, 0.55, 0.7, 0.85, 1.0].map { ($0, "\(Int($0 * 100))%") },
                        Self.nearest(entry.controlOpacity ?? 0.7, in: [0.25, 0.4, 0.55, 0.7, 0.85, 1.0])) { set(\.controlOpacity, $0) },
                .choice("size", "Control size", [0.5, 0.75, 1.0, 1.25, 1.5, 2.0].map { ($0, "\(Int($0 * 100))%") },
                        Self.nearest(entry.controlSize ?? 1, in: [0.5, 0.75, 1.0, 1.25, 1.5, 2.0])) { set(\.controlSize, $0) },
            ]
            return list
        case .compatibility:
            var list: [CouchSetting] = [
                .choice("gpu", "Graphics card", [("", "Automatic")] + GPUCards.all.map { ($0.id, $0.title) }, prefs.gpuCard) { id in
                    prefs.gpuCard = id; LibraryPrefs.setGPUCard(id, for: path)
                },
            ]
            if GPUCards.card(prefs.gpuCard) == nil {
                list += [
                    .toggle("nvidia", "Report an NVIDIA GPU", prefs.nvidia) { on in prefs.nvidia = on; LibraryPrefs.setNvidia(on, for: path) },
                    .toggle("oldnvidia", "Older NVIDIA card (Direct3D 9)", prefs.olderNvidia) { on in prefs.olderNvidia = on; LibraryPrefs.setOlderNvidia(on, for: path) },
                ]
            }
            list += [
                .toggle("vcrt", "Wine's C++ runtime", prefs.wineVCRT) { on in prefs.wineVCRT = on; LibraryPrefs.setWineVCRT(on, for: path) },
                .toggle("japanese", "Japanese locale", prefs.japanese) { on in prefs.japanese = on; LibraryPrefs.setJapanese(on, for: path) },
            ]
            // Steam's one-time installs (DirectX, runtimes) before the game: Skip for a game
            // they stall (Game details › Steam keeps the same choice).
            if let appID = entry.steamAppID, DockInstallers.choiceEnabled, dock.installPrograms[appID] != nil {
                list.append(.choice("installers", "One-time installs", [(true, "Run at next start"), (false, "Skip")],
                                    dock.installRunNext[appID] ?? true) { dock.setRunsInstallers(appID, $0) })
            }
            if entry.usesLaunchOptions {
                list.append(.choice("start", "Start", [("direct", "Directly"), ("desktop", "In the Wine desktop")],
                                    entry.runsInDesktop ? "desktop" : "direct") { set(\.launchMode, $0 == "desktop" ? "desktop" : nil) })
            }
            return list
        }
    }

    private func set<V>(_ path: WritableKeyPath<LibraryEntry, V>, _ value: V) {
        guard var next = entry else { return }
        next[keyPath: path] = value
        entry = next
    }

    private static func nearest(_ value: Double, in options: [Double]) -> Double {
        options.min { abs($0 - value) < abs($1 - value) } ?? value
    }
}

/// One setting row's model: its label, its value as text, and the change for a step.
struct CouchSetting: Identifiable {
    enum Kind { case toggle(Bool), choice(String) }
    let id: String
    let label: String
    let kind: Kind
    let change: (Int) -> Void

    static func toggle(_ id: String, _ label: String, _ on: Bool, _ set: @escaping (Bool) -> Void) -> CouchSetting {
        CouchSetting(id: id, label: label, kind: .toggle(on)) { _ in set(!on) }
    }

    static func choice<V: Equatable>(_ id: String, _ label: String, _ options: [(V, String)], _ current: V,
                                     _ set: @escaping (V) -> Void) -> CouchSetting {
        let index = options.firstIndex { $0.0 == current } ?? 0
        let text = options.indices.contains(index) ? options[index].1 : ""
        return CouchSetting(id: id, label: label, kind: .choice(text)) { step in
            guard !options.isEmpty else { return }
            let next = (index + (step >= 0 ? 1 : -1) + options.count) % options.count
            set(options[next].0)
        }
    }
}

/// A setting row: the label, then a switch or the value between two chevrons.
struct CouchSettingRow: View {
    let row: CouchSetting
    @Environment(\.couchFocused) private var focused

    var body: some View {
        HStack {
            Text(row.label).font(Couch.body(17, .medium))
            Spacer(minLength: 16)
            switch row.kind {
            case .toggle(let on):
                Capsule()
                    .fill(on ? Couch.accent : Couch.line)
                    .frame(width: 52, height: 30)
                    .overlay(alignment: on ? .trailing : .leading) {
                        Circle().fill(on ? Couch.onAccent : Couch.faint).frame(width: 24, height: 24).padding(3)
                    }
                    .animation(Couch.focusSpring, value: on)
            case .choice(let value):
                HStack(spacing: 14) {
                    Image(systemName: "chevron.left").font(.system(size: 13, weight: .heavy)).opacity(focused ? 1 : 0.35)
                    Text(value).font(Couch.body(17, .semibold)).frame(minWidth: 150).lineLimit(1)
                        .contentTransition(.numericText())
                        .animation(.snappy(duration: 0.2), value: value)
                    Image(systemName: "chevron.right").font(.system(size: 13, weight: .heavy)).opacity(focused ? 1 : 0.35)
                }
            }
        }
        .foregroundStyle(focused ? Couch.ground : Couch.text)
        .padding(.horizontal, 22)
        .frame(height: 64)
        .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(focused ? Couch.text : Couch.surface))
        .scaleEffect(focused ? 1.015 : 1)
        .animation(Couch.focusSpring, value: focused)
    }
}

/// What an install takes and what is free, on a game's page before Install.
struct CouchInstallFigures: View {
    let info: CouchInstallInfo

    var body: some View {
        VStack(alignment: .leading, spacing: 26) {
            if info.loading {
                ProgressView().tint(Couch.secondary).controlSize(.large).frame(height: 70)
            }
            if let download = info.download { figure("Download", download) }
            if info.unknown { figure("Download", text: "Unknown", color: Couch.faint) }
            if let install = info.install { figure("On device", install) }
            if let free = info.free { figure("Free", free, color: info.fits ? Couch.good : Couch.danger) }
        }
        .animation(Couch.fade, value: info)
    }

    private func figure(_ label: String, _ bytes: Int64, color: Color = Couch.text) -> some View {
        figure(label, text: CouchBytes.text(bytes), color: color)
    }

    private func figure(_ label: String, text: String, color: Color = Couch.text) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label).font(Couch.body(15, .semibold)).foregroundStyle(Couch.faint)
            Text(text).font(Couch.title(40)).monospacedDigit().foregroundStyle(color)
        }
        .accessibilityElement(children: .combine)
    }
}

/// A destructive choice over the screen: the action, or Cancel (B).
struct CouchConfirm: View {
    let title: String
    let action: String
    let symbol: String
    let confirm: () -> Void
    let cancel: () -> Void

    var body: some View {
        ZStack {
            Color.black.opacity(0.6).ignoresSafeArea().onTapGesture(perform: cancel)
            VStack(spacing: 28) {
                Text(title).font(Couch.title(30)).multilineTextAlignment(.center).lineLimit(2)
                HStack(spacing: 14) {
                    CouchButtonFace(title: "Cancel", symbol: nil)
                        .couchFocusable("confirm.cancel", activate: cancel)
                    CouchDangerFace(title: action, symbol: symbol)
                        .couchFocusable("confirm.ok", activate: confirm)
                }
            }
            .padding(40)
            .frame(maxWidth: 560)
            .background(RoundedRectangle(cornerRadius: 24, style: .continuous).fill(Couch.surface))
        }
        .couchScope("confirm", hints: [CouchHint(button: .a, title: "Select"), CouchHint(button: .b, title: "Cancel")],
                    handlers: CouchHandlers(buttons: [.b: cancel], initialFocus: { "confirm.cancel" }))
    }
}

/// CouchButtonFace in the danger colour.
struct CouchDangerFace: View {
    let title: String
    let symbol: String
    @Environment(\.couchFocused) private var focused

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: symbol).font(.system(size: 19, weight: .bold))
            Text(title).font(Couch.body(20, .bold))
        }
        .foregroundStyle(focused ? Couch.ground : Couch.danger)
        .padding(.horizontal, 34)
        .frame(height: 60)
        .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(focused ? Couch.danger : Color.white.opacity(0.12)))
        .couchRing(radius: 14, lift: 1.04)
    }
}
