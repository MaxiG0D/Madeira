// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md
//
// Library: every game, installed or not, as covers. The filters above narrow it by
// store; Y sorts by last played or by name; X searches; View reads the stores again. In the grid the pad moves by
// rows and columns (not by measured frames), so it never stalls on a row that has not
// been built yet.

import SwiftUI

struct CouchLibrary: View {
    let openGame: (String) -> Void
    let switchTab: (Int) -> Void
    let openSettings: () -> Void

    enum Filter: Hashable {
        case all, installed, store(CouchTitle.Store)
        var id: String {
            switch self {
            case .all: return "all"
            case .installed: return "installed"
            case .store(let s): return s.rawValue
            }
        }
        var title: String {
            switch self {
            case .all: return "All"
            case .installed: return "Installed"
            case .store(let s): return s.name
            }
        }
    }

    @ObservedObject private var catalog = CouchCatalog.shared
    @ObservedObject private var focus = CouchFocus.shared
    @AppStorage("madeiraCouchFilter") private var filterID = "all"
    @AppStorage("madeiraCouchSortByName") private var byName = false
    @State private var search = ""
    @State private var searching = false
    @State private var columns = 6
    @FocusState private var searchField: Bool

    private var filters: [Filter] {
        var list: [Filter] = [.all, .installed]
        let stores = Set(catalog.titles.map(\.store))
        list += CouchTitle.Store.allCases.filter { stores.contains($0) }.map { .store($0) }
        return list
    }
    private var filter: Filter { filters.first { $0.id == filterID } ?? .all }

    private var shown: [CouchTitle] {
        var list = catalog.titles
        switch filter {
        case .all: break
        case .installed: list = list.filter(\.installed)
        case .store(let store): list = list.filter { $0.store == store }
        }
        let query = search.trimmingCharacters(in: .whitespaces)
        if !query.isEmpty { list = list.filter { $0.title.localizedCaseInsensitiveContains(query) } }
        if byName { list.sort { $0.title.localizedStandardCompare($1.title) == .orderedAscending } }
        else {
            // Installed first, each part by last played: what you can play now leads.
            list.sort { a, b in
                if a.installed != b.installed { return a.installed }
                if a.lastPlayed != b.lastPlayed { return (a.lastPlayed ?? .distantPast) > (b.lastPlayed ?? .distantPast) }
                return a.title.localizedStandardCompare(b.title) == .orderedAscending
            }
        }
        return list
    }

    var body: some View {
        let items = shown
        VStack(alignment: .leading, spacing: 0) {
            header(count: items.count)
                .padding(.top, 84)
                .padding(.horizontal, Couch.margin)
                .padding(.bottom, 14)
            GeometryReader { geo in
                let spacing: CGFloat = 22
                let inner = geo.size.width - Couch.margin * 2
                let count = max(3, Int((inner + spacing) / (176 + spacing)))
                let width = (inner - spacing * CGFloat(count - 1)) / CGFloat(count)
                ScrollViewReader { proxy in
                    ScrollView(showsIndicators: false) {
                        LazyVGrid(columns: Array(repeating: GridItem(.fixed(width), spacing: spacing), count: count), spacing: 30) {
                            ForEach(items) { title in
                                CouchCoverCard(title: title, width: width, showsTitle: true)
                                    .couchFocusable("lib.card." + title.id, identified: false) { openGame(title.id) }
                            }
                        }
                        .padding(.horizontal, Couch.margin)
                        .padding(.top, 12)
                        .padding(.bottom, 90)
                    }
                    .scrollDismissesKeyboard(.immediately)
                    .onChange(of: focus.focused) { _, id in
                        guard let id, id.hasPrefix("lib.card.") else { return }
                        withAnimation(Couch.focusSpring) { proxy.scrollTo(String(id.dropFirst("lib.card.".count)), anchor: .center) }
                    }
                }
                .onAppear { columns = count }
                .onChange(of: count) { _, new in columns = new }
            }
            .overlay {
                if items.isEmpty {
                    Image(systemName: search.isEmpty ? "square.dashed" : "magnifyingglass")
                        .font(.system(size: 44, weight: .light))
                        .foregroundStyle(Couch.faint)
                }
            }
        }
        .couchScope("library", hints: hints, handlers: handlers(items))
        .animation(.easeInOut(duration: 0.25), value: filterID)
        .animation(.easeInOut(duration: 0.25), value: byName)
    }

    @ViewBuilder private func header(count: Int) -> some View {
        HStack(spacing: 8) {
            ForEach(filters, id: \.id) { item in
                CouchPill(title: item.title, selected: item == filter)
                    .couchFocusable("lib.filter." + item.id) { filterID = item.id }
            }
            Spacer(minLength: 12)
            if searching {
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass").foregroundStyle(Couch.faint)
                    TextField("", text: $search, prompt: Text("Search").foregroundStyle(Couch.faint))
                        .focused($searchField)
                        .submitLabel(.search)
                        .onSubmit { searchField = false }
                        .frame(width: 200)
                    Button { search = ""; searching = false } label: {
                        Image(systemName: "xmark.circle.fill").foregroundStyle(Couch.faint)
                    }.buttonStyle(.plain).accessibilityLabel("Clear search")
                }
                .font(Couch.body(16, .medium))
                .padding(.horizontal, 14).frame(height: 42)
                .background(Capsule().fill(Couch.surface))
                .transition(.opacity.combined(with: .move(edge: .trailing)))
            } else {
                CouchIconPill(symbol: "magnifyingglass")
                    .couchFocusable("lib.search", activate: startSearch)
                    .accessibilityLabel("Search")
            }
            CouchIconPill(symbol: "arrow.clockwise", spinning: catalog.refreshing)
                .couchFocusable("lib.refresh") { catalog.refreshAll() }
                .accessibilityLabel(catalog.refreshing ? "Refreshing" : "Refresh")
            CouchIconPill(symbol: byName ? "textformat" : "clock")
                .couchFocusable("lib.sort") { byName.toggle() }
                .accessibilityLabel(byName ? "Sorted by name" : "Sorted by last played")
        }
        .animation(Couch.focusSpring, value: searching)
    }

    private func startSearch() {
        searching = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { searchField = true }
    }

    private var hints: [CouchHint] {
        [CouchHint(button: .a, title: "Open"),
         CouchHint(button: .y, title: byName ? "Recent" : "Name"),
         CouchHint(button: .x, title: "Search"),
         CouchHint(button: .options, title: "Refresh")]
    }

    private func handlers(_ items: [CouchTitle]) -> CouchHandlers {
        CouchHandlers(
            move: { move in gridMove(move, items) },
            buttons: [
                .lb: { switchTab(-1) }, .rb: { switchTab(1) },
                .y: { byName.toggle() },
                .x: startSearch,
                .options: { catalog.refreshAll() },
                .b: { if searching { search = ""; searching = false } else { switchTab(-1) } },
                .menu: openSettings,
            ],
            initialFocus: { items.first.map { "lib.card." + $0.id } ?? "lib.filter." + filterID }
        )
    }

    /// Rows and columns in the grid; from the filters, down goes to the grid's first row.
    private func gridMove(_ move: CouchMove, _ items: [CouchTitle]) -> Bool {
        guard let id = focus.focused else { return false }
        if id.hasPrefix("lib.filter.") || id == "lib.search" || id == "lib.refresh" || id == "lib.sort" {
            guard move == .down, let first = items.first else { return false }
            focus.setFocus("lib.card." + first.id); return true
        }
        guard id.hasPrefix("lib.card."), let index = items.firstIndex(where: { "lib.card." + $0.id == id }) else { return false }
        let cols = max(1, columns)
        var next: Int?
        switch move {
        case .left: next = index % cols == 0 ? nil : index - 1
        case .right: next = (index % cols == cols - 1 || index + 1 >= items.count) ? nil : index + 1
        case .up:
            if index < cols { focus.setFocus("lib.filter." + filterID); return true }
            next = index - cols
        case .down:
            let below = index + cols
            if below < items.count { next = below }
            else if (index / cols) < ((items.count - 1) / cols) { next = items.count - 1 }
        }
        if let next { focus.setFocus("lib.card." + items[next].id) }
        return true
    }
}

/// A round icon control in a header row.
struct CouchIconPill: View {
    let symbol: String
    /// Turns the icon while its work runs (Refresh).
    var spinning = false
    @Environment(\.couchFocused) private var focused
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    var body: some View {
        icon
            .font(.system(size: 17, weight: .semibold))
            .foregroundStyle(focused ? Couch.ground : Couch.secondary)
            .frame(width: 42, height: 42)
            .background(Circle().fill(focused ? Couch.text : Couch.surface))
            .overlay { Circle().strokeBorder(Couch.text, lineWidth: 3).padding(-5).opacity(focused ? 1 : 0) }
            .scaleEffect(focused ? 1.06 : 1)
            .animation(Couch.focusSpring, value: focused)
    }

    @ViewBuilder private var icon: some View {
        if spinning && !reduceMotion {
            TimelineView(.animation) { time in
                Image(systemName: symbol)
                    .rotationEffect(.degrees(time.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 1) * 360))
            }
        } else {
            Image(systemName: symbol).opacity(spinning ? 0.4 : 1)
        }
    }
}
