// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md
//
// Home: the game you are on, large, with Play; the games played last in a row under it.
// Moving along the row brings each game up behind the buttons.

import SwiftUI

struct CouchHome: View {
    let openGame: (String) -> Void
    let switchTab: (Int) -> Void
    let openSettings: () -> Void

    @ObservedObject private var catalog = CouchCatalog.shared
    @ObservedObject private var focus = CouchFocus.shared
    /// The game the hero shows: the shelf card focused last, else the first one.
    @State private var heroID: String?

    private var shelf: [CouchTitle] {
        catalog.recent.isEmpty ? Array(catalog.titles.prefix(8)) : catalog.recent
    }
    private var hero: CouchTitle? {
        heroID.flatMap { id in shelf.first { $0.id == id } } ?? shelf.first
    }

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .topLeading) {
                if let hero {
                    CouchHeroBackdrop(title: hero, height: geo.size.height * 0.74)
                }
                VStack(alignment: .leading, spacing: 0) {
                    Spacer(minLength: 0)
                    if let hero {
                        heroBlock(hero)
                            .padding(.bottom, 34)
                        shelfRow
                            .padding(.bottom, 64)
                    } else {
                        emptyState.frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                }
                .frame(width: geo.size.width, height: geo.size.height, alignment: .bottomLeading)
            }
        }
        .ignoresSafeArea()
        .couchScope("home", hints: hints, handlers: handlers)
        .onChange(of: focus.focused) { _, id in
            guard let id, id.hasPrefix("home.shelf."), focus.scope == "home" else { return }
            let titleID = String(id.dropFirst("home.shelf.".count))
            if heroID != titleID { withAnimation(Couch.fade) { heroID = titleID } }
        }
    }

    private var hints: [CouchHint] {
        let installed = hero?.installed ?? true
        return [CouchHint(button: .a, title: installed ? "Play" : "Install"),
                CouchHint(button: .y, title: "Details"),
                CouchHint(button: .menu, title: "Settings")]
    }

    private var handlers: CouchHandlers {
        CouchHandlers(
            buttons: [
                .lb: { switchTab(-1) }, .rb: { switchTab(1) },
                .y: { if let hero { openGame(hero.id) } },
                .menu: openSettings,
            ],
            initialFocus: { hero == nil ? "home.empty" : "home.play" }
        )
    }

    @ViewBuilder private func heroBlock(_ title: CouchTitle) -> some View {
        VStack(alignment: .leading, spacing: 24) {
            Text(title.title)
                .font(Couch.title(56))
                .lineLimit(2).minimumScaleFactor(0.6)
                .shadow(color: .black.opacity(0.5), radius: 18, y: 4)
                .id(title.id)
                .transition(.opacity.combined(with: .offset(y: 8)))
                .frame(maxWidth: 760, alignment: .leading)
            HStack(spacing: 14) {
                CouchPlayButton(title: title, id: "home.play")
                CouchButtonFace(title: nil, symbol: "slider.horizontal.3")
                    .couchFocusable("home.more") { openGame(title.id) }
                    .accessibilityLabel("Game settings")
            }
        }
        .padding(.horizontal, Couch.margin + 12)
        .animation(Couch.fade, value: title.id)
    }

    private var shelfRow: some View {
        ScrollViewReader { proxy in
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 20) {
                    ForEach(shelf) { title in
                        CouchCoverCard(title: title, width: 158)
                            .couchFocusable("home.shelf." + title.id) { openGame(title.id) }
                    }
                    CouchMoreCard(width: 158)
                        .couchFocusable("home.shelf.all") { switchTab(1) }
                }
                .padding(.horizontal, Couch.margin + 12)
                .padding(.vertical, 18)
            }
            .onChange(of: focus.focused) { _, id in
                guard let id, id.hasPrefix("home.shelf.") else { return }
                withAnimation(Couch.focusSpring) { proxy.scrollTo(id, anchor: .center) }
            }
        }
    }

    private var emptyState: some View {
        VStack(spacing: 22) {
            Image(systemName: "gamecontroller")
                .font(.system(size: 54, weight: .light))
                .foregroundStyle(Couch.faint)
            CouchButtonFace(title: "Sign in to a store", symbol: "person.crop.circle", primary: true)
                .couchFocusable("home.empty", activate: openSettings)
        }
    }
}

/// The wide art behind Home's title, fading into the ground at its foot.
struct CouchHeroBackdrop: View {
    let title: CouchTitle
    let height: CGFloat

    var body: some View {
        ZStack {
            CouchArt(title: title, wide: true)
                .id(title.id)
                .transition(.opacity)
        }
        .frame(height: height)
        .frame(maxWidth: .infinity)
        .overlay {
            LinearGradient(stops: [.init(color: Couch.ground.opacity(0.0), location: 0.35),
                                   .init(color: Couch.ground.opacity(0.75), location: 0.78),
                                   .init(color: Couch.ground, location: 1)],
                           startPoint: .top, endPoint: .bottom)
        }
        .overlay {
            LinearGradient(colors: [Couch.ground.opacity(0.55), .clear], startPoint: .leading, endPoint: .center)
        }
        .clipped()
        .animation(Couch.fade, value: title.id)
        .allowsHitTesting(false)
    }
}

/// A game's portrait card: its cover, its download when one runs, dimmed when not installed.
struct CouchCoverCard: View {
    let title: CouchTitle
    var width: CGFloat
    /// The game's name under the cover (the Library grid).
    var showsTitle = false
    @ObservedObject private var catalog = CouchCatalog.shared
    @Environment(\.couchFocused) private var focused

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            cover
            if showsTitle {
                Text(title.title)
                    .font(Couch.body(15, focused ? .semibold : .medium))
                    .foregroundStyle(focused ? Couch.text : (title.installed ? Couch.secondary : Couch.faint))
                    .lineLimit(1)
                    .frame(width: width, alignment: .leading)
                    .offset(y: focused ? 6 : 0)
                    .animation(Couch.focusSpring, value: focused)
            }
        }
        .accessibilityElement()
        .accessibilityLabel(title.title)
    }

    private var cover: some View {
        let transfer = catalog.transfers[title.id]
        return ZStack(alignment: .bottomLeading) {
            CouchArt(title: title)
                .saturation(title.installed || transfer != nil ? 1 : 0.35)
                .opacity(title.installed || transfer != nil ? 1 : 0.7)
            if !title.installed && transfer == nil {
                Image(systemName: "arrow.down")
                    .font(.system(size: 15, weight: .bold))
                    .frame(width: 32, height: 32)
                    .background(Circle().fill(Couch.ground.opacity(0.78)))
                    .padding(10)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topTrailing)
            }
            if let transfer {
                CouchProgress(transfer: transfer).padding(10)
            }
        }
        .frame(width: width, height: width * 1.5)
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        .couchRing(radius: 14, lift: 1.07)
    }
}

/// The last card on Home's row: the whole library.
struct CouchMoreCard: View {
    var width: CGFloat
    var body: some View {
        RoundedRectangle(cornerRadius: 14, style: .continuous)
            .fill(Couch.surface)
            .overlay {
                Image(systemName: "square.grid.2x2.fill")
                    .font(.system(size: 28, weight: .semibold))
                    .foregroundStyle(Couch.secondary)
            }
            .frame(width: width, height: width * 1.5)
            .couchRing(radius: 14, lift: 1.07)
            .accessibilityLabel("Library")
    }
}

/// A download's bar on a card or a page.
struct CouchProgress: View {
    let transfer: CouchTransfer
    var height: CGFloat = 6

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.white.opacity(0.22))
                Capsule().fill(color)
                    .frame(width: max(height, geo.size.width * transfer.fraction))
                    .animation(.easeOut(duration: 0.4), value: transfer.fraction)
            }
        }
        .frame(height: height)
        .shadow(color: .black.opacity(0.4), radius: 4)
    }
    private var color: Color {
        switch transfer.state {
        case .active: return Couch.accent
        case .queued, .paused: return Couch.secondary
        case .failed: return Couch.danger
        }
    }
}
