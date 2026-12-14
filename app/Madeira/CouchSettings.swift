// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md
//
// Settings in the couch interface: the pages down the left, the chosen page on the
// right. Interface is the couch's own page, driven by the pad like the rest; the other
// pages are Madeira's own (SettingsPages.swift), shown in place on the dark ground, so
// every setting is here and none is kept twice.

import SwiftUI

struct CouchSettings: View {
    let back: () -> Void
    var startDock: (DockGame, Bool) -> Void

    enum Page: Hashable {
        case interface
        case standard(SettingsPages.Page)
        var id: String {
            switch self {
            case .interface: return "interface"
            case .standard(let page): return page.title
            }
        }
        var title: String {
            switch self {
            case .interface: return "Interface"
            case .standard(let page): return page.title
            }
        }
        var symbol: String {
            switch self {
            case .interface: return "gamecontroller"
            case .standard(let page): return page.symbol
            }
        }
    }

    @ObservedObject private var focus = CouchFocus.shared
    @State private var page = Page.interface
    @AppStorage("madeiraCouchTab") private var startTab = 0

    private var pages: [Page] {
        [.interface] + SettingsPages.groups.flatMap { $0.1 }.filter { $0.shown }.map { .standard($0) }
    }

    var body: some View {
        HStack(alignment: .top, spacing: 28) {
            VStack(alignment: .leading, spacing: 18) {
                HStack(spacing: 14) {
                    Button(action: back) {
                        Image(systemName: "chevron.left")
                            .font(.system(size: 18, weight: .bold))
                            .frame(width: 44, height: 44)
                            .background(Circle().fill(Couch.surface))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Back")
                    Text("Settings").font(Couch.title(28))
                }
                ScrollViewReader { proxy in
                    ScrollView(showsIndicators: false) {
                        VStack(alignment: .leading, spacing: 4) {
                            ForEach(pages, id: \.id) { item in
                                CouchRailItem(title: item.title, symbol: item.symbol, selected: item == page)
                                    .couchFocusable("settings.page." + item.id) { page = item }
                            }
                        }
                        .padding(.vertical, 6)
                        .padding(.bottom, 70)
                    }
                    .onChange(of: focus.focused) { _, id in
                        guard let id, id.hasPrefix("settings.page.") else { return }
                        if let item = pages.first(where: { "settings.page." + $0.id == id }), item != page {
                            withAnimation(.easeInOut(duration: 0.2)) { page = item }
                        }
                        withAnimation(Couch.focusSpring) { proxy.scrollTo(id, anchor: .center) }
                    }
                }
            }
            .frame(width: 290)

            Group {
                switch page {
                case .interface: interface
                case .standard(let standard):
                    NavigationStack {
                        SettingsPageView(page: standard, startDock: startDock)
                            .scrollContentBackground(.hidden)
                            .background(Couch.ground)
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
                }
            }
            .id(page.id)
            .transition(.opacity)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        }
        .padding(.horizontal, Couch.margin)
        .padding(.top, 30)
        .padding(.bottom, 56)
        .couchScope("settings", hints: [CouchHint(button: .b, title: "Back")], handlers: CouchHandlers(
            buttons: [.b: back],
            initialFocus: { "settings.page." + page.id }
        ))
    }

    private var interface: some View {
        VStack(spacing: 8) {
            if let name = focus.padName {
                HStack(spacing: 16) {
                    Image(systemName: "gamecontroller.fill").font(.system(size: 26, weight: .semibold))
                    Text(name).font(Couch.body(19, .semibold))
                    Spacer()
                    if let level = focus.padBattery {
                        Label("\(Int((level * 100).rounded()))%", systemImage: level > 0.2 ? "battery.75percent" : "battery.25percent")
                            .font(Couch.body(17, .semibold)).monospacedDigit()
                            .foregroundStyle(level > 0.2 ? Couch.good : Couch.danger)
                    }
                }
                .padding(.horizontal, 22)
                .frame(height: 84)
                .background(RoundedRectangle(cornerRadius: Couch.radius, style: .continuous).fill(Couch.surface))
                .padding(.bottom, 10)
            }
            ForEach(interfaceRows) { row in
                CouchSettingRow(row: row)
                    .couchFocusable("settings.row." + row.id, activate: { row.change(1) }, adjust: row.change)
            }
        }
        .padding(.top, 58)
    }

    private var interfaceRows: [CouchSetting] {
        [
            .choice("start", "Start on", [(0, "Home"), (1, "Library")], startTab) { startTab = $0 },
            .toggle("couch", "Couch interface", true) { on in
                CouchUI.set(on)
                LogStore.shared.log("[couch] interface \(on ? "on" : "off")")
            },
        ]
    }
}

/// A page in the settings rail.
struct CouchRailItem: View {
    let title: String
    let symbol: String
    let selected: Bool
    @Environment(\.couchFocused) private var focused

    var body: some View {
        HStack(spacing: 14) {
            Image(systemName: symbol).font(.system(size: 16, weight: .semibold)).frame(width: 22)
            Text(title).font(Couch.body(17, .semibold)).lineLimit(1)
            Spacer(minLength: 0)
        }
        .foregroundStyle(focused ? Couch.ground : (selected ? Couch.text : Couch.secondary))
        .padding(.horizontal, 16)
        .frame(height: 50)
        .background {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(focused ? Couch.text : (selected ? Couch.raised : .clear))
        }
        .scaleEffect(focused ? 1.02 : 1)
        .animation(Couch.focusSpring, value: focused)
        .animation(.easeInOut(duration: 0.2), value: selected)
    }
}
