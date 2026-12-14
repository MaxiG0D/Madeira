// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md
//
// Downloads: every store's queue in one list, the running one first. A pauses or
// resumes the focused download, Y opens its game.

import SwiftUI

struct CouchDownloads: View {
    let openGame: (String) -> Void
    let switchTab: (Int) -> Void
    let openSettings: () -> Void

    @ObservedObject private var catalog = CouchCatalog.shared
    @ObservedObject private var focus = CouchFocus.shared

    /// Running first, then waiting, paused and failed; by name inside each.
    struct Item: Identifiable {
        let title: CouchTitle
        let transfer: CouchTransfer
        var id: String { title.id }
    }

    private var items: [Item] {
        func rank(_ state: CouchTransfer.State) -> Int {
            switch state { case .active: 0; case .queued: 1; case .paused: 2; case .failed: 3 }
        }
        return catalog.transfers.compactMap { id, transfer in catalog.title(id).map { Item(title: $0, transfer: transfer) } }
            .sorted { a, b in
                rank(a.transfer.state) != rank(b.transfer.state) ? rank(a.transfer.state) < rank(b.transfer.state)
                    : a.title.title.localizedStandardCompare(b.title.title) == .orderedAscending
            }
    }

    var body: some View {
        let list = items
        ScrollViewReader { proxy in
            ScrollView(showsIndicators: false) {
                VStack(spacing: 12) {
                    ForEach(list) { item in
                        CouchDownloadRow(title: item.title, transfer: item.transfer)
                            .id("dl.row." + item.title.id)
                            .couchFocusable("dl.row." + item.title.id) { toggle(item.title, item.transfer) }
                    }
                }
                .padding(.horizontal, Couch.margin)
                .padding(.top, 96)
                .padding(.bottom, 90)
                .animation(Couch.focusSpring, value: list.map(\.id))
            }
            .onChange(of: focus.focused) { _, id in
                guard let id, id.hasPrefix("dl.row.") else { return }
                withAnimation(Couch.focusSpring) { proxy.scrollTo(id, anchor: .center) }
            }
        }
        .overlay {
            if list.isEmpty {
                Image(systemName: "arrow.down.circle")
                    .font(.system(size: 44, weight: .light))
                    .foregroundStyle(Couch.faint)
            }
        }
        .couchScope("downloads", hints: hints(list), handlers: handlers(list))
    }

    private func toggle(_ title: CouchTitle, _ transfer: CouchTransfer) {
        if transfer.state == .active || transfer.state == .queued { catalog.pause(title) }
        else {
            catalog.install(title)
            if let problem = catalog.storeError(title) { LibraryModel.shared.error = problem }
        }
    }

    private var focusedItem: CouchTitle? {
        guard let id = focus.focused, id.hasPrefix("dl.row.") else { return nil }
        return catalog.title(String(id.dropFirst("dl.row.".count)))
    }

    private func hints(_ list: [Item]) -> [CouchHint] {
        guard !list.isEmpty else { return [] }
        var running = true
        if let item = focusedItem, let transfer: CouchTransfer = catalog.transfers[item.id] {
            running = transfer.state == .active || transfer.state == .queued
        }
        return [CouchHint(button: .a, title: running ? "Pause" : "Resume"),
                CouchHint(button: .y, title: "Game")]
    }

    private func handlers(_ list: [Item]) -> CouchHandlers {
        CouchHandlers(
            buttons: [
                .lb: { switchTab(-1) }, .rb: { switchTab(1) },
                .b: { switchTab(-1) },
                .y: { if let title = focusedItem { openGame(title.id) } },
                .menu: openSettings,
            ],
            initialFocus: { list.first.map { "dl.row." + $0.id } }
        )
    }
}

/// One download: its cover, name, bar, share, size and speed, and the Pause or Resume mark.
struct CouchDownloadRow: View {
    let title: CouchTitle
    let transfer: CouchTransfer
    @Environment(\.couchFocused) private var focused

    var body: some View {
        HStack(spacing: 20) {
            CouchArt(title: title)
                .frame(width: 60, height: 90)
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .firstTextBaseline) {
                    Text(title.title).font(Couch.body(19, .semibold)).lineLimit(1)
                    Spacer(minLength: 16)
                    Text(status).font(Couch.body(16, .semibold)).monospacedDigit()
                        .foregroundStyle(transfer.state == .failed ? Couch.danger : Couch.text)
                }
                CouchProgress(transfer: transfer, height: 6)
                HStack {
                    if transfer.total > 0 {
                        Text("\(CouchBytes.text(transfer.done)) / \(CouchBytes.text(transfer.total))")
                    }
                    Spacer()
                    if transfer.state == .active, transfer.bytesPerSecond > 0 {
                        Text(CouchBytes.text(UInt64(transfer.bytesPerSecond)) + "/s")
                    }
                }
                .font(Couch.body(14, .medium)).monospacedDigit()
                .foregroundStyle(Couch.faint)
            }
            Image(systemName: running ? "pause.fill" : "play.fill")
                .font(.system(size: 18, weight: .bold))
                .foregroundStyle(focused ? Couch.ground : Couch.secondary)
                .frame(width: 48, height: 48)
                .background(Circle().fill(focused ? Couch.text : Couch.raised))
        }
        .padding(16)
        .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(focused ? Couch.raised : Couch.surface))
        .couchRing(radius: 16, lift: 1.015)
        .accessibilityElement(children: .combine)
    }

    private var running: Bool { transfer.state == .active || transfer.state == .queued }
    private var status: String {
        switch transfer.state {
        case .queued: return "Queued"
        case .failed: return "Failed"
        case .paused, .active: return "\(Int(transfer.fraction * 100))%"
        }
    }
}

enum CouchBytes {
    static func text(_ bytes: UInt64) -> String { text(Int64(clamping: bytes)) }
    static func text(_ bytes: Int64) -> String { ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file) }
}
