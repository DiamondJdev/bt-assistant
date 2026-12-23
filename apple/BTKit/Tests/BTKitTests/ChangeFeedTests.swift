import Foundation
import Testing
@testable import BTKit

@MainActor
@Suite struct ChangeFeedTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }
    private var file: URL { setup.root.appendingPathComponent("BT Dev/direct/changes.json") }

    private func entry(_ id: String, _ revision: Int, deleted: Bool = false) -> ChangeEntry {
        ChangeEntry(kind: "branch", id: id, revision: revision, deleted: deleted, state: deleted ? nil : ["revision": .number(Double(revision))])
    }

    private func page(
        _ entries: [ChangeEntry], seq: Int, epoch: String = "e1", reset: Bool = false, more: Bool = false, live: Bool = false
    ) -> ChangePage {
        ChangePage(live: live, epoch: epoch, seq: seq, reset: reset, more: more, entries: entries)
    }

    private func frame(_ page: ChangePage) throws -> JSONValue {
        guard case .object(let fields) = try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(page)) else { return .null }
        return .object(fields.merging(["type": "changes", "v": 2]) { $1 })
    }

    @Test func anOlderSnapshotChangesNothing() {
        let (held, first) = ChangeCache().applying(page([entry("a", 3)], seq: 5, reset: true))
        #expect(first == [entry("a", 3)])
        let (after, changed) = held.applying(page([entry("a", 2)], seq: 4))
        #expect(changed.isEmpty && after == held && after.seq == 5)
        #expect(held.applying(page([entry("a", 3)], seq: 6)).changed.isEmpty)
    }

    @Test func aDeletedObjectCannotComeBack() {
        let (gone, changed) = ChangeCache().applying(page([entry("a", 4, deleted: true)], seq: 5, reset: true))
        #expect(changed == [entry("a", 4, deleted: true)])
        #expect(gone.applying(page([entry("a", 3)], seq: 6)).changed.isEmpty)
    }

    @Test func aNewEpochDropsEverythingHeld() {
        let (held, _) = ChangeCache().applying(page([entry("a", 9), entry("b", 9)], seq: 50, reset: true))
        let (after, changed) = held.applying(page([entry("a", 1)], seq: 2, epoch: "e2", reset: true))
        #expect(after.epoch == "e2" && after.seq == 2 && after.entries == [entry("a", 1)] && changed == [entry("a", 1)])
        // Without a reset, a page from another history can't be placed.
        #expect(held.applying(page([entry("a", 99)], seq: 60, epoch: "e2")).cache == held)
    }

    @Test func aConnectionReadsEveryPageAndTheNextLaunchContinues() async throws {
        hub.pages = [
            try frame(page([entry("a", 1)], seq: 1, reset: true, more: true)),
            try frame(page([entry("b", 1)], seq: 2)),
        ]
        let first = try await setup.connected()
        try await eventually { first.changes.cache.seq == 2 }
        #expect(first.changes.cache.entries.map(\.id).sorted() == ["a", "b"])
        first.use(server: nil)

        let second = try setup.coordinator()
        #expect(second.changes.cache == first.changes.cache)
        second.use(server: setup.url)
        try await eventually { hub.syncs.count == 3 }
        let asked = [("", 0), ("e1", 1), ("e1", 2)].map { DirectRequest.sync(epoch: $0.0, after: $0.1).json }
        #expect(hub.syncs == asked)
        #expect(try FileManager.default.attributesOfItem(atPath: file.path)[.posixPermissions] as? Int == 0o600)
    }

    @Test func aLiveChangeIsNotTakenForAnAnswer() async throws {
        hub.pages = [try frame(page([], seq: 0, reset: true))]
        let turns = try await setup.connected()
        try await eventually { turns.changes.cache.epoch == "e1" }
        var heard: [ChangeEntry] = []
        turns.changes.onChange = { changed, _ in heard += changed }
        setup.provider.onStart = { [hub] in
            hub.sockets.last?.push(try! JSONEncoder().encode(try! frame(page([entry("a", 1)], seq: 1, live: true))))
        }
        let outcome = try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        #expect(outcome.revision == 2 && hub.sockets.count == 1)
        try await eventually { !heard.isEmpty }
        #expect(heard == [entry("a", 1)] && turns.changes.cache.seq == 1)
    }

    /// Firefly answers a sync and pushes a live change right behind it, before the app has acted on the answer.
    @Test func aLiveChangeRightBehindTheLastPageIsKept() async throws {
        hub.pages = [try frame(page([entry("a", 1)], seq: 1, reset: true))]
        hub.pushAfterSync = try frame(page([entry("b", 1)], seq: 2, live: true))
        let turns = try await setup.connected()
        try await eventually { turns.changes.cache.seq == 2 }
        #expect(turns.changes.cache.entries.map(\.id).sorted() == ["a", "b"])
    }

    @Test func aFailedSyncIsTriedAgainOnTheSameConnection() async throws {
        hub.refuse = ("sync", "failed")
        hub.pages = [try frame(page([entry("a", 1)], seq: 1, reset: true))]
        let turns = try await setup.connected()
        try await eventually { turns.changes.cache.seq == 1 }
        #expect(hub.sockets.count == 1 && hub.count("sync") == 2)
    }

    @Test func aResetIsReportedEvenWhenNothingIsLeft() {
        let feed = ChangeFeed(root: setup.root)
        feed.receive(page([entry("a", 1)], seq: 1, reset: true))
        var resets: [Bool] = []
        feed.onChange = { changed, reset in if changed.isEmpty { resets.append(reset) } }
        feed.receive(page([], seq: 0, epoch: "e2", reset: true))
        #expect(resets == [true] && feed.cache.entries.isEmpty)
    }

    @Test func anUnreadableCacheIsReadAgainFromTheStart() async throws {
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("{".utf8).write(to: file)
        #expect(try setup.coordinator().changes.cache == ChangeCache())
    }
}
