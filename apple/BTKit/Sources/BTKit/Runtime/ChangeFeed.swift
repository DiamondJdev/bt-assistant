import Foundation
import Observation

/// The latest state of one object Firefly shares: a branch, an approval request, a pitch or an action.
struct ChangeEntry: Codable, Equatable, Sendable {
    let kind: String
    let id: String
    let revision: Int
    let deleted: Bool
    /// Nil once deleted.
    let state: JSONValue?
}

struct ChangePage: Codable, Equatable, Sendable {
    /// Sent without being asked for.
    let live: Bool
    let epoch: String
    let seq: Int
    /// The cursor was from another history, so everything held before this page is wrong.
    let reset: Bool
    let more: Bool
    let entries: [ChangeEntry]
}

/// What this Mac has seen of the feed. The cursor and the objects are one value, so they're saved together.
struct ChangeCache: Codable, Equatable, Sendable {
    private(set) var epoch = ""
    private(set) var seq = 0
    private var objects: [String: ChangeEntry] = [:]
    /// When Firefly last said that this is everything.
    var checkedAt: Date?

    var entries: [ChangeEntry] { Array(objects.values) }

    /// Nil until something named the chat.
    func chatTitle(of id: String) -> (title: String, revision: Int)? {
        guard let held = objects["chat/\(id)"], case .object(let state)? = held.state, case .string(let title)? = state["title"] else { return nil }
        return (title, held.revision)
    }

    /// The cache after `page`, and the entries that were news. An older revision never replaces a newer one.
    func applying(_ page: ChangePage) -> (cache: ChangeCache, changed: [ChangeEntry]) {
        guard page.reset || page.epoch == epoch else { return (self, []) }
        var next = page.reset ? ChangeCache() : self
        next.epoch = page.epoch
        next.seq = max(next.seq, page.seq)
        var changed: [ChangeEntry] = []
        for entry in page.entries {
            let key = "\(entry.kind)/\(entry.id)"
            // A deleted object stays as a marker, so a late snapshot can't bring it back.
            if let held = next.objects[key], held.revision >= entry.revision { continue }
            next.objects[key] = entry
            changed.append(entry)
        }
        return (next, changed)
    }
}

/// Keeps `ChangeCache` up to date over one connection at a time, and on disk between launches.
@MainActor
@Observable
final class ChangeFeed {
    private let file: URL
    private(set) var cache: ChangeCache
    /// True from the end of a sync until that connection ends: nothing Firefly knows is missing here.
    private(set) var isCurrent = false
    @ObservationIgnored private var synced = 0
    /// Runs each time `isCurrent` becomes true.
    @ObservationIgnored var onCurrent: (() -> Void)?
    /// The entries that were news, and whether everything held before them is gone.
    @ObservationIgnored var onChange: (([ChangeEntry], Bool) -> Void)?

    init(root: URL) {
        file = PrivateFile.directFolder(root).appendingPathComponent("changes.json")
        // It's only a copy: if it can't be read, Firefly sends everything again.
        cache = (try? JSONDecoder().decode(ChangeCache.self, from: Data(contentsOf: file))) ?? ChangeCache()
    }

    /// Asks for whatever changed since the last page. The channel hands each page to `receive`, and Firefly
    /// sends later changes by itself after the last one.
    func sync(over channel: DirectChannel) async throws {
        while case .changes(let page) = try await channel.request(.sync(epoch: cache.epoch, after: cache.seq)), page.more {}
        guard channel.isReady else { return }
        synced += 1
        let mine = synced
        isCurrent = true
        Task {
            await channel.untilClosed()
            if synced == mine { isCurrent = false }
        }
        onCurrent?()
    }

    func receive(_ page: ChangePage) {
        var (next, changed) = cache.applying(page)
        // A page with more behind it leaves the rest as old as it was.
        if page.epoch == next.epoch, page.live || !page.more { next.checkedAt = .now }
        guard next != cache else { return }
        cache = next
        // ponytail: rewrites the whole file each time; move to SQLite if the feed grows past a few thousand objects.
        // If it can't be written, the old cursor and objects stay together, and the next launch reads from there.
        try? PrivateFile.write(JSONEncoder().encode(next), to: file)
        if page.reset || !changed.isEmpty { onChange?(changed, page.reset) }
    }
}
