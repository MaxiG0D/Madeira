// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md
//
// The couch interface's list of games: every game the library and the stores know,
// installed or not, in one shape. Installed games open their page and play; the others
// install through their store's own queue (the same one the standard library uses),
// and their download shows on the card. The list is rebuilt at most a few times a second
// while any store changes (a download's progress among them), never while a screen draws.

import SwiftUI
import Combine

struct CouchTitle: Identifiable, Equatable {
    enum Store: String, CaseIterable {
        case steam, epic, gog, itch, ea, local
        var name: String {
            switch self {
            case .steam: return "Steam"
            case .epic: return "Epic"
            case .gog: return "GOG"
            case .itch: return "itch.io"
            case .ea: return "EA"
            case .local: return "Local"
            }
        }
    }
    enum Key: Hashable {
        case entry(UUID), steam(Int), epic(String), gog(String), itch(Int), ea(String)
    }

    let key: Key
    let store: Store
    let title: String
    let installed: Bool
    var lastPlayed: Date?
    /// A cover URL the store gave (Epic, GOG, itch, EA); Steam and library games use the cover cache.
    var coverURL: URL?
    var wideURL: URL?
    var steamAppID: Int?

    var id: String {
        switch key {
        case .entry(let id): return "entry-" + id.uuidString
        case .steam(let id): return "steam-\(id)"
        case .epic(let id): return "epic-" + id
        case .gog(let id): return "gog-" + id
        case .itch(let id): return "itch-\(id)"
        case .ea(let id): return "ea-" + id
        }
    }
}

/// A game's download as the couch cards show it.
struct CouchTransfer: Equatable {
    enum State: Equatable { case queued, active, paused, failed }
    var state: State
    var fraction: Double
    var done: UInt64 = 0
    var total: UInt64 = 0
    var bytesPerSecond: Double = 0
}

/// What an install takes and what the drive has, as far as the store says.
struct CouchInstallInfo: Equatable {
    var download: Int64?
    var install: Int64?
    var free: Int64?
    /// The store is still asked for the sizes.
    var loading = false
    /// The store answered without sizes.
    var unknown = false
    var fits: Bool {
        guard let free, let need = install ?? download else { return true }
        return free >= need
    }
}

@MainActor
final class CouchCatalog: ObservableObject {
    static let shared = CouchCatalog()

    @Published private(set) var titles: [CouchTitle] = []
    /// The games played most recently, installed ones only.
    @Published private(set) var recent: [CouchTitle] = []
    @Published private(set) var transfers: [String: CouchTransfer] = [:]
    /// A store's list is being read (at launch, on return to the app or by the Refresh button).
    @Published private(set) var refreshing = false

    private var bag: Set<AnyCancellable> = []
    private var started = false

    func start() {
        guard !started else { rebuild(); return }
        started = true
        let library = LibraryModel.shared
        let changes: [AnyPublisher<Void, Never>] = [
            library.objectWillChange.map { _ in () }.eraseToAnyPublisher(),
            SteamGamesModel.shared.objectWillChange.map { _ in () }.eraseToAnyPublisher(),
            SteamOwnedLibrary.shared.objectWillChange.map { _ in () }.eraseToAnyPublisher(),
            EpicLibrary.shared.objectWillChange.map { _ in () }.eraseToAnyPublisher(),
            GOGLibrary.shared.objectWillChange.map { _ in () }.eraseToAnyPublisher(),
            ItchLibrary.shared.objectWillChange.map { _ in () }.eraseToAnyPublisher(),
            EALibrary.shared.objectWillChange.map { _ in () }.eraseToAnyPublisher(),
        ]
        Publishers.MergeMany(changes)
            .throttle(for: .milliseconds(400), scheduler: RunLoop.main, latest: true)
            .sink { [weak self] in self?.rebuild() }
            .store(in: &bag)
        Publishers.CombineLatest4(SteamOwnedLibrary.shared.$refreshing, EpicLibrary.shared.$refreshing,
                                  GOGLibrary.shared.$refreshing, ItchLibrary.shared.$refreshing)
            .combineLatest(EALibrary.shared.$refreshing)
            .map { $0.0 || $0.1 || $0.2 || $0.3 || $1 }
            .removeDuplicates()
            .sink { [weak self] in self?.refreshing = $0 }
            .store(in: &bag)
        rebuild()
    }

    /// The Refresh button: reads every signed-in store's list and the installed games again now,
    /// however recent the last read, and shows a store's message when it refused.
    func refreshAll() {
        guard !refreshing else { return }
        let before = titles.count
        LogStore.shared.log("[couch] refresh by hand")
        SteamOwnedLibrary.shared.error = nil; EpicLibrary.shared.error = nil; GOGLibrary.shared.error = nil
        ItchLibrary.shared.error = nil; EALibrary.shared.error = nil
        SteamGamesModel.shared.refresh()
        Task {
            async let steam: Void = SteamOwnedLibrary.shared.refreshLibrary(interactive: true)
            async let epic: Void = EpicLibrary.shared.refreshLibrary(interactive: true)
            async let gog: Void = GOGLibrary.shared.refreshLibrary(interactive: true)
            async let itch: Void = ItchLibrary.shared.refreshLibrary(interactive: true)
            async let ea: Void = EALibrary.shared.refreshLibrary(interactive: true)
            _ = await (steam, epic, gog, itch, ea)
            rebuild()
            LogStore.shared.log("[couch] refresh done titles=\(titles.count) before=\(before)")
            if let problem = SteamOwnedLibrary.shared.error ?? EpicLibrary.shared.error ?? GOGLibrary.shared.error
                ?? ItchLibrary.shared.error ?? EALibrary.shared.error { LibraryModel.shared.error = problem }
        }
    }

    func rebuild() {
        let library = LibraryModel.shared
        var list: [CouchTitle] = []
        var seen = Set<String>()
        func add(_ title: CouchTitle) {
            guard !seen.contains(title.id) else { return }
            seen.insert(title.id); list.append(title)
        }
        func played(_ match: (LibraryEntry) -> Bool) -> Date? {
            library.entries.first(where: match)?.lastPlayed
        }

        // Games added by hand (their own programs in drive_c).
        for entry in library.entries where entry.desktop != true && entry.listedInLibrary
            && entry.steamAppID == nil && entry.epicAppName == nil && entry.gogProductID == nil
            && entry.itchGameID == nil && entry.eaOfferID == nil {
            add(CouchTitle(key: .entry(entry.id), store: .local, title: entry.title, installed: true,
                           lastPlayed: entry.lastPlayed, steamAppID: entry.steamID))
        }

        // Steam: installed through Dock or Madeira's own downloads, then owned.
        let steam = SteamOwnedLibrary.shared
        let owned = SteamOwnedLibrary.enabled ? steam.owned : []
        for item in LibraryGridSteamItems.items(installed: SteamGamesModel.shared.games, owned: owned, search: "") {
            let installed = item.installed?.installed == true
            add(CouchTitle(key: .steam(item.id), store: .steam, title: item.name, installed: installed,
                           lastPlayed: played { $0.steamAppID == item.id }, steamAppID: item.id))
        }

        let epic = EpicLibrary.shared
        for game in epic.installed.values {
            let cover = epic.owned.first { $0.appName == game.appName }
            add(CouchTitle(key: .epic(game.appName), store: .epic, title: game.title, installed: true,
                           lastPlayed: played { $0.epicAppName == game.appName }, coverURL: cover?.cover, wideURL: cover?.wide))
        }
        if epic.signedIn {
            for game in epic.owned where epic.installed[game.appName] == nil {
                add(CouchTitle(key: .epic(game.appName), store: .epic, title: game.title, installed: false,
                               coverURL: game.cover, wideURL: game.wide))
            }
        }

        let gog = GOGLibrary.shared
        for game in gog.installed.values {
            let cover = gog.owned.first { $0.id == game.productID }
            add(CouchTitle(key: .gog(game.productID), store: .gog, title: game.title, installed: true,
                           lastPlayed: played { $0.gogProductID == game.productID }, coverURL: cover?.cover, wideURL: cover?.wide))
        }
        if gog.signedIn {
            for game in gog.owned where gog.installed[game.id] == nil {
                add(CouchTitle(key: .gog(game.id), store: .gog, title: game.title, installed: false,
                               coverURL: game.cover, wideURL: game.wide))
            }
        }

        let itch = ItchLibrary.shared
        for game in itch.installed.values {
            let cover = (itch.owned + itch.added).first { $0.id == game.gameID }
            add(CouchTitle(key: .itch(game.gameID), store: .itch, title: game.title, installed: true,
                           lastPlayed: played { $0.itchGameID == game.gameID }, coverURL: cover?.cover))
        }
        for game in itch.owned + itch.added where itch.installed[game.id] == nil {
            add(CouchTitle(key: .itch(game.id), store: .itch, title: game.title, installed: false, coverURL: game.cover))
        }

        let ea = EALibrary.shared
        for game in ea.installed.values {
            let cover = ea.owned.first { $0.id == game.offerID }
            add(CouchTitle(key: .ea(game.offerID), store: .ea, title: game.title, installed: true,
                           lastPlayed: played { $0.eaOfferID == game.offerID }, coverURL: cover?.cover, wideURL: cover?.wide))
        }
        if ea.signedIn {
            for game in ea.owned where ea.installed[game.id] == nil && game.downloadable {
                add(CouchTitle(key: .ea(game.id), store: .ea, title: game.title, installed: false,
                               coverURL: game.cover, wideURL: game.wide))
            }
        }

        list.sort { a, b in
            if a.lastPlayed != b.lastPlayed { return (a.lastPlayed ?? .distantPast) > (b.lastPlayed ?? .distantPast) }
            return a.title.localizedStandardCompare(b.title) == .orderedAscending
        }
        let recent = Array(list.filter { $0.installed && $0.lastPlayed != nil }.prefix(10))
        let fill = list.filter { $0.installed && $0.lastPlayed == nil }.prefix(max(0, 6 - recent.count))
        if titles != list {
            let installedCount = list.filter(\.installed).count
            if list.count != titles.count || installedCount != titles.filter(\.installed).count {
                LogStore.shared.log("[couch] catalog titles=\(list.count) installed=\(installedCount)")
            }
            titles = list
        }
        let shelf = recent + fill
        if self.recent != shelf { self.recent = shelf }
        let moving = currentTransfers()
        if transfers != moving { transfers = moving }
    }

    private func currentTransfers() -> [String: CouchTransfer] {
        var out: [String: CouchTransfer] = [:]
        func state<S: Equatable>(_ s: S, queued: S, active: S, paused: S) -> CouchTransfer.State {
            s == queued ? .queued : s == active ? .active : s == paused ? .paused : .failed
        }
        for (id, d) in SteamOwnedLibrary.shared.downloads {
            out["steam-\(id)"] = CouchTransfer(state: state(d.state, queued: .queued, active: .active, paused: .paused), fraction: d.progress.fraction,
                                           done: d.progress.doneBytes, total: d.progress.totalBytes, bytesPerSecond: d.progress.bytesPerSecond)
        }
        for (id, d) in EpicLibrary.shared.downloads {
            out["epic-" + id] = CouchTransfer(state: state(d.state, queued: .queued, active: .active, paused: .paused), fraction: d.progress.fraction,
                                           done: d.progress.doneBytes, total: d.progress.totalBytes, bytesPerSecond: d.progress.bytesPerSecond)
        }
        for (id, d) in GOGLibrary.shared.downloads {
            out["gog-" + id] = CouchTransfer(state: state(d.state, queued: .queued, active: .active, paused: .paused), fraction: d.progress.fraction,
                                           done: d.progress.doneBytes, total: d.progress.totalBytes, bytesPerSecond: d.progress.bytesPerSecond)
        }
        for (id, d) in ItchLibrary.shared.downloads {
            out["itch-\(id)"] = CouchTransfer(state: state(d.state, queued: .queued, active: .active, paused: .paused), fraction: d.progress.fraction,
                                           done: d.progress.doneBytes, total: d.progress.totalBytes, bytesPerSecond: d.progress.bytesPerSecond)
        }
        for (id, d) in EALibrary.shared.downloads {
            out["ea-" + id] = CouchTransfer(state: state(d.state, queued: .queued, active: .active, paused: .paused), fraction: d.progress.fraction,
                                           done: d.progress.doneBytes, total: d.progress.totalBytes, bytesPerSecond: d.progress.bytesPerSecond)
        }
        return out
    }

    func title(_ id: String) -> CouchTitle? { titles.first { $0.id == id } }

    /// Download size, size on the device and free space for a game not installed yet.
    func installInfo(_ title: CouchTitle) -> CouchInstallInfo {
        let documents = URL.documentsDirectory
        switch title.key {
        case .steam(let id):
            let steam = SteamOwnedLibrary.shared
            let game = steam.game(id)
            let folder = SteamOwnedLibrary.drive.appendingPathComponent(steam.library(for: id), isDirectory: true)
            return CouchInstallInfo(download: game?.downloadBytes.map { Int64(clamping: $0) },
                                    install: game?.installBytes.map { Int64(clamping: $0) },
                                    free: EpicDownloader.freeSpace(at: FileManager.default.fileExists(atPath: folder.path) ? folder : documents))
        case .gog(let id):
            let gog = GOGLibrary.shared
            guard case .known(let d, let i) = gog.sizes[id] else {
                return CouchInstallInfo(free: EpicDownloader.freeSpace(at: documents), loading: gog.signedIn && gog.sizes[id] == nil,
                                        unknown: gog.sizes[id] != nil)
            }
            return CouchInstallInfo(download: d > 0 ? d : nil, install: i > 0 ? i : nil, free: EpicDownloader.freeSpace(at: documents))
        case .ea(let id):
            let ea = EALibrary.shared
            guard case .known(let d, let i) = ea.sizes[id] else {
                return CouchInstallInfo(free: EpicDownloader.freeSpace(at: documents), loading: ea.signedIn && ea.sizes[id] == nil,
                                        unknown: ea.sizes[id] != nil)
            }
            return CouchInstallInfo(download: d > 0 ? d : nil, install: i > 0 ? i : nil, free: EpicDownloader.freeSpace(at: documents))
        default:
            return CouchInstallInfo(free: EpicDownloader.freeSpace(at: documents))
        }
    }

    /// Asks the stores that size a game on request (GOG, EA); the others know it already or never say.
    func loadInstallInfo(_ title: CouchTitle) async {
        switch title.key {
        case .gog(let id): await GOGLibrary.shared.loadSize(id)
        case .ea(let id): await EALibrary.shared.loadSize(id)
        default: break
        }
    }

    // MARK: Actions

    /// The library entry an installed game plays from (its settings live on it).
    func entry(for title: CouchTitle) -> LibraryEntry? {
        let library = LibraryModel.shared
        switch title.key {
        case .entry(let id):
            return library.entries.first { $0.id == id }
        case .steam(let id):
            guard let game = SteamGamesModel.shared.games.first(where: { $0.id == id && $0.installed }) else { return nil }
            return library.steamEntry(game, title: title.title)
        case .epic(let id):
            return EpicLibrary.shared.installed[id].map { library.epicEntry($0) }
        case .gog(let id):
            return GOGLibrary.shared.installed[id].map { library.gogEntry($0) }
        case .itch(let id):
            return ItchLibrary.shared.installed[id].map { library.itchEntry($0) }
        case .ea(let id):
            return EALibrary.shared.installed[id].map { library.eaEntry($0) }
        }
    }

    /// Queues the game in its store's downloads (or resumes a paused one).
    func install(_ title: CouchTitle) {
        switch title.key {
        case .entry: return
        case .steam(let id): SteamOwnedLibrary.shared.install(id)
        case .epic(let id): EpicLibrary.shared.install(id)
        case .gog(let id): GOGLibrary.shared.install(id)
        case .itch(let id): ItchLibrary.shared.install(id)
        case .ea(let id): EALibrary.shared.install(id)
        }
        LogStore.shared.log("[couch] install \(title.id)")
        rebuild()
    }

    func pause(_ title: CouchTitle) {
        switch title.key {
        case .entry: return
        case .steam(let id): SteamOwnedLibrary.shared.pause(id)
        case .epic(let id): EpicLibrary.shared.pause(id)
        case .gog(let id): GOGLibrary.shared.pause(id)
        case .itch(let id): ItchLibrary.shared.pause(id)
        case .ea(let id): EALibrary.shared.pause(id)
        }
        rebuild()
    }

    /// The store lists a newer build than the one installed (Steam, EA); Install updates it.
    func updateAvailable(_ title: CouchTitle) -> Bool {
        guard title.installed, transfers[title.id] == nil else { return false }
        switch title.key {
        case .steam(let id):
            let games = SteamGamesModel.shared
            return SteamOwnedLibrary.shared.updateAvailable(appID: id, installedBuild: games.builds[id], installedBranch: games.branches[id])
        case .ea(let id): return EALibrary.shared.updateAvailable(id)
        default: return false
        }
    }

    /// A store install that Madeira's own downloads made, so Uninstall may delete it.
    func canUninstall(_ title: CouchTitle) -> Bool {
        guard title.installed else { return false }
        switch title.key {
        case .entry: return false
        case .steam(let id): return steamInstall(id) != nil
        case .epic(let id): return EpicLibrary.shared.installed[id] != nil
        case .gog(let id): return GOGLibrary.shared.installed[id] != nil
        case .itch(let id): return ItchLibrary.shared.installed[id] != nil
        case .ea(let id): return EALibrary.shared.installed[id] != nil
        }
    }

    /// Deletes the game's files and its library entry, as the store's own Uninstall does.
    func uninstall(_ title: CouchTitle) {
        guard canUninstall(title) else { return }
        LogStore.shared.log("[couch] uninstall \(title.id)")
        switch title.key {
        case .entry: return
        case .steam(let id): if let game = steamInstall(id) { SteamOwnedLibrary.shared.uninstall(game) }
        case .epic(let id): EpicLibrary.shared.uninstall(id)
        case .gog(let id): GOGLibrary.shared.uninstall(id)
        case .itch(let id): ItchLibrary.shared.uninstall(id)
        case .ea(let id): EALibrary.shared.uninstall(id)
        }
        rebuild()
    }

    private func steamInstall(_ id: Int) -> DockGame? {
        SteamGamesModel.shared.games.first { $0.id == id && SteamInstallPaths.isManaged(library: $0.library) }
    }

    /// The store's own message when it refused (signed out, invalid library, ...).
    func storeError(_ title: CouchTitle) -> String? {
        switch title.store {
        case .steam: return SteamOwnedLibrary.shared.error
        case .epic: return EpicLibrary.shared.error
        case .gog: return GOGLibrary.shared.error
        case .itch: return ItchLibrary.shared.error
        case .ea: return EALibrary.shared.error
        case .local: return nil
        }
    }
}

// MARK: - Art

/// A game's cover (portrait) or backdrop (wide), from the library's cover cache where it
/// has the game, else the store's URL. Crossfades in when it lands.
struct CouchArt: View {
    let title: CouchTitle
    var wide = false

    var body: some View {
        GeometryReader { geo in
            ZStack {
                Couch.raised
                CouchArtImage(title: title, wide: wide, size: geo.size)
            }
            .frame(width: geo.size.width, height: geo.size.height)
            .clipped()
        }
        .accessibilityHidden(true)
    }
}

private struct CouchArtImage: View {
    let title: CouchTitle
    let wide: Bool
    let size: CGSize
    @State private var image: UIImage?
    @Environment(\.displayScale) private var scale

    var body: some View {
        ZStack {
            if let image {
                Image(uiImage: image).resizable().scaledToFill()
                    .frame(width: size.width, height: size.height).clipped()
                    .transition(.opacity)
            } else if let url = remoteURL {
                AsyncImage(url: url, transaction: Transaction(animation: Couch.fade)) { phase in
                    if case .success(let picture) = phase {
                        picture.resizable().scaledToFill().frame(width: size.width, height: size.height).clipped()
                            .transition(.opacity)
                    } else { placeholder }
                }
            } else {
                placeholder
            }
        }
        .onAppear(perform: load)
        .onChange(of: title.id) { _, _ in image = nil; load() }
        .onReceive(LibraryCoverCache.shared.updates) { key in
            if key == source?.key { load() }
        }
    }

    private var placeholder: some View {
        Text(title.title)
            .font(Couch.title(wide ? 34 : 18))
            .foregroundStyle(Couch.faint)
            .multilineTextAlignment(.center)
            .lineLimit(3).minimumScaleFactor(0.6)
            .padding(14)
    }

    private var remoteURL: URL? {
        if source != nil && !wide { return nil }
        if wide {
            if let id = title.steamAppID { return SteamCatalog.hero(id) }
            return title.wideURL ?? title.coverURL
        }
        return title.coverURL
    }

    private var source: LibraryCoverCache.Source? {
        switch title.key {
        case .entry(let id):
            return LibraryModel.shared.entries.first { $0.id == id }.flatMap { LibraryCoverCache.Source.entry($0) }
        case .steam(let id):
            return .steam(id)
        default:
            return nil
        }
    }

    private func load() {
        guard !wide, let source else { return }
        let width = Int((max(size.width, 1) * scale).rounded(.up))
        if let found = LibraryCoverCache.shared.image(for: source, pixelWidth: width) {
            if image == nil { withAnimation(Couch.fade) { image = found.image } } else { image = found.image }
        }
    }
}
