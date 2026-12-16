// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md
//
// The couch interface's frame: Home and Library under one bar (LB and RB switch),
// a game's page and Settings pushed over them, the hint bar along the bottom. It
// takes the standard library's place in ContentView when Settings › Interface ›
// Couch interface is on, and carries the same alerts and first-run setup.

import SwiftUI

struct CouchRoot: View {
    var play: (LibraryEntry) -> Void
    var enableJIT: () -> Void
    var startDock: (DockGame, Bool) -> Void

    enum Tab: Int, CaseIterable {
        case home, library, downloads
        var title: String {
            switch self { case .home: "Home"; case .library: "Library"; case .downloads: "Downloads" }
        }
    }
    enum Route: Equatable { case game(String), settings }

    @ObservedObject private var model = LibraryModel.shared
    @ObservedObject private var onboarding = OnboardingModel.shared
    @ObservedObject private var jit = JITCoordinator.shared
    @ObservedObject private var focus = CouchFocus.shared
    @AppStorage("madeiraCouchTab") private var tabRaw = Tab.home.rawValue
    @State private var route: Route?
    /// The standard Game details page, for what the couch page does not cover.
    @State private var details: LibraryEntry?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase

    private var tab: Tab { Tab(rawValue: tabRaw) ?? .home }
    private var jitProblem: JITCoordinator.ConnectionProblem? {
        jit.connectionProblem.flatMap { model.error == $0.message ? $0 : nil }
    }

    var body: some View {
        ZStack(alignment: .top) {
            Couch.ground.ignoresSafeArea()
            ZStack {
                switch route {
                case .some(.game(let id)):
                    CouchGamePage(titleID: id, play: play, back: back, moreSettings: { details = $0 })
                        .transition(pushTransition)
                case .some(.settings):
                    CouchSettings(back: back, startDock: startDock)
                        .transition(pushTransition)
                case .none:
                    tabContent
                        .transition(.opacity)
                }
            }
            .animation(reduceMotion ? .easeOut(duration: 0.15) : Couch.screenSpring, value: route)

            VStack(spacing: 0) {
                if route == nil {
                    CouchTopBar(tab: tab, select: switchTab, settings: { open(.settings) })
                        .transition(.opacity)
                }
                Spacer(minLength: 0)
                CouchHintBar()
            }
            .animation(Couch.fade, value: route == nil)
        }
        .foregroundStyle(Couch.text)
        .environment(\.couchPlay, play)
        .preferredColorScheme(.dark)
        .toolbar(.hidden, for: .navigationBar)
        .persistentSystemOverlays(.hidden)
        .background(CouchTouchSpy().frame(width: 0, height: 0))
        .alert(jitProblem == nil ? L("Library") : L("Couldn't Enable JIT"),
               isPresented: Binding(get: { model.error != nil }, set: { if !$0 { model.error = nil } })) {
            if let jitProblem { jitConnectionActions(jitProblem, retry: enableJIT) { model.error = nil } }
            Button("OK", role: .cancel) { model.error = nil }
        } message: { Text(model.error ?? "") }
        .modifier(SigningRefreshOffer())
        .modifier(GameSetupInboxPresenter())
        .fullScreenCover(isPresented: $onboarding.presented) { OnboardingView() }
        .sheet(item: $details) { entry in
            LibraryDetail(entry: entry, play: { profile in
                play(profile)
                DispatchQueue.main.asyncAfter(deadline: .now() + 15) {
                    if details?.id == entry.id, model.startingJIT != entry.id { details = nil }
                }
            })
            .preferredColorScheme(.dark)
        }
        .onChange(of: details?.id) { _, id in focus.suspended = id != nil }
        .onChange(of: onboarding.presented) { _, shown in focus.suspended = shown }
        .onChange(of: model.current) { _, current in if current != nil { details = nil } }
        .onChange(of: model.error) { _, error in if error != nil { details = nil } }
        .onChange(of: jit.showSetup) { _, show in if show { details = nil } }
        .onAppear {
            focus.retain()
            startStores()
            CouchCatalog.shared.start()
            EndedSessionSurface.install(); EndedSessionSurface.hide(reason: "library-appeared")
            onboarding.presentIfNeeded()
            LogStore.shared.log("[couch] interface shown")
        }
        .onDisappear { focus.release() }
        .onChange(of: scenePhase) { _, phase in if phase == .active { startStores() } }
    }

    /// What the standard library's store sections start when they appear: the scan of
    /// installed Steam games, and each signed-in store's library and downloads. The
    /// couch interface shows none of those sections, so it starts them itself.
    private func startStores() {
        model.refreshFlag()
        SteamGamesModel.shared.refresh()
        if SteamOwnedLibrary.enabled { SteamOwnedLibrary.shared.start(); SteamOwnedLibrary.shared.reconcileSession() }
        if EpicLibrary.enabled { EpicLibrary.shared.start(); EpicLibrary.shared.reconcileSession() }
        if GOGLibrary.enabled { GOGLibrary.shared.start(); GOGLibrary.shared.reconcileSession() }
        if ItchLibrary.enabled { ItchLibrary.shared.start(); ItchLibrary.shared.reconcileSession() }
        if EALibrary.enabled { EALibrary.shared.start(); EALibrary.shared.reconcileSession() }
        refreshLists()
    }

    /// Reads the stores' lists again when the app comes back after five minutes, so a game
    /// bought or claimed elsewhere reaches the couch, which has no pull to refresh. On the
    /// first call the stores' own start does it, except EA's, which reads its cache only.
    private func refreshLists() {
        let now = Date(), first = Self.listsReadAt == nil
        guard now.timeIntervalSince(Self.listsReadAt ?? .distantPast) > 300 else { return }
        Self.listsReadAt = now
        if EALibrary.enabled { Task { await EALibrary.shared.refreshLibrary(interactive: false) } }
        guard !first else { return }
        if SteamOwnedLibrary.enabled { SteamOwnedLibrary.shared.refreshAfterForeground() }
        if EpicLibrary.enabled { Task { await EpicLibrary.shared.refreshLibrary(interactive: false) } }
        if GOGLibrary.enabled { Task { await GOGLibrary.shared.refreshLibrary(interactive: false) } }
        if ItchLibrary.enabled { Task { await ItchLibrary.shared.refreshLibrary(interactive: false) } }
    }
    private static var listsReadAt: Date?

    @ViewBuilder private var tabContent: some View {
        ZStack {
            switch tab {
            case .home:
                CouchHome(openGame: { open(.game($0)) }, switchTab: switchTab, openSettings: { open(.settings) })
                    .transition(.opacity.combined(with: .offset(x: -24)))
            case .library:
                CouchLibrary(openGame: { open(.game($0)) }, switchTab: switchTab, openSettings: { open(.settings) })
                    .transition(.opacity)
            case .downloads:
                CouchDownloads(openGame: { open(.game($0)) }, switchTab: switchTab, openSettings: { open(.settings) })
                    .transition(.opacity.combined(with: .offset(x: 24)))
            }
        }
        .animation(reduceMotion ? .easeOut(duration: 0.15) : .spring(response: 0.38, dampingFraction: 0.9), value: tab)
    }

    private var pushTransition: AnyTransition {
        reduceMotion ? .opacity : .asymmetric(insertion: .opacity.combined(with: .scale(scale: 1.03)),
                                              removal: .opacity.combined(with: .scale(scale: 1.03)))
    }

    private func switchTab(_ step: Int) {
        let next = (tab.rawValue + step + Tab.allCases.count) % Tab.allCases.count
        tabRaw = next
    }
    private func open(_ next: Route) { route = next }
    private func back() { route = nil }
}

/// Home and Library, the controller's state and the clock.
struct CouchTopBar: View {
    let tab: CouchRoot.Tab
    let select: (Int) -> Void
    let settings: () -> Void
    @ObservedObject private var focus = CouchFocus.shared
    @ObservedObject private var catalog = CouchCatalog.shared

    var body: some View {
        HStack(spacing: 8) {
            CouchShoulder(button: .lb)
            ForEach(CouchRoot.Tab.allCases, id: \.rawValue) { item in
                Button { select(item.rawValue - tab.rawValue) } label: {
                    HStack(spacing: 8) {
                        Text(item.title)
                        if item == .downloads, !catalog.transfers.isEmpty {
                            Text("\(catalog.transfers.count)")
                                .font(Couch.body(13, .bold)).monospacedDigit()
                                .foregroundStyle(Couch.onAccent)
                                .padding(.horizontal, 7).frame(minWidth: 22, minHeight: 22)
                                .background(Capsule().fill(Couch.accent))
                                .transition(.scale.combined(with: .opacity))
                        }
                    }
                        .font(Couch.body(17, .semibold))
                        .foregroundStyle(item == tab ? Couch.ground : Couch.secondary)
                        .padding(.horizontal, 20).frame(height: 42)
                        .background {
                            if item == tab {
                                Capsule().fill(Couch.text).matchedGeometryEffect(id: "tab", in: tabSpace)
                            }
                        }
                }
                .buttonStyle(.plain)
            }
            CouchShoulder(button: .rb)
            Spacer()
            if let name = focus.padName {
                HStack(spacing: 8) {
                    Image(systemName: "gamecontroller.fill").font(.system(size: 16, weight: .semibold))
                    if let level = focus.padBattery {
                        Text("\(Int((level * 100).rounded()))%").font(Couch.body(15, .semibold)).monospacedDigit()
                    }
                }
                .foregroundStyle(Couch.secondary)
                .accessibilityLabel(name)
                .transition(.opacity)
            }
            TimelineView(.everyMinute) { context in
                Text(context.date, format: .dateTime.hour().minute())
                    .font(Couch.body(15, .semibold)).monospacedDigit()
                    .foregroundStyle(Couch.text)
            }
            .padding(.leading, 14)
            Button(action: settings) {
                Image(systemName: "gearshape.fill")
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(Couch.secondary)
                    .frame(width: 42, height: 42)
                    .background(Circle().fill(Couch.surface))
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Settings")
            .padding(.leading, 8)
        }
        .padding(.horizontal, Couch.margin)
        .padding(.top, 14)
        .frame(height: 76)
        .animation(Couch.focusSpring, value: tab)
        .animation(.easeInOut(duration: 0.25), value: focus.padName)
    }
    @Namespace private var tabSpace
}
