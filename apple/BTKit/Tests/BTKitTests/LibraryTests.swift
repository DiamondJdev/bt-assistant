import AppKit
import Foundation
import SwiftUI
import Testing
@testable import BTKit

@MainActor
@Suite struct LibraryTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }

    private struct Wire: Decodable { let library, correct_memory, delete_memory: JSONValue }

    /// The server's tests answer with the same file.
    private static func wire() throws -> Wire {
        let root = URL(fileURLWithPath: #filePath).pathComponents.dropLast(5).joined(separator: "/")
        return try JSONDecoder().decode(Wire.self, from: Data(contentsOf: URL(fileURLWithPath: root + "/server/tests/fixtures/direct/library.json")))
    }

    private static func library() throws -> ServerLibrary {
        try ChatJSON.decoder.decode(ServerLibrary.self, from: JSONEncoder().encode(wire().library))
    }

    @MainActor private final class Server {
        var library: ServerLibrary?
        var reads = 0
        init(_ library: ServerLibrary) { self.library = library }
        func read() throws -> ServerLibrary {
            reads += 1
            guard let library else { throw URLError(.cannotConnectToHost) }
            return library
        }
    }

    private func model(_ server: Server) async throws -> LibraryModel {
        let direct = try setup.coordinator()
        direct.use(server: setup.url)
        try await eventually { direct.isConnected }
        let model = LibraryModel(direct: direct) { try server.read() }
        await model.load()
        return model
    }

    private func receipt(_ asked: [String: JSONValue]) -> [String: JSONValue] {
        ["type": "command_receipt", "request_id": asked["request_id"]!, "name": asked["name"] ?? "delete_memory", "result": ["memory_id": "coffee"]]
    }

    @Test func readsWhatTheServerSends() async throws {
        let model = try await model(Server(Self.library()))
        let library = try #require(model.library.value)
        #expect(library.memories.map(\.id) == ["coffee"] && library.memories[0].body == "No sugar.\nNo milk.")
        #expect(library.skills.map(\.name) == ["network-triage", "lab-report"] && library.skills.map(\.hasScripts) == [false, true])
        #expect(library.skillProblems == [.init(folder: "empty", reason: "It has no SKILL.md.")] && library.skillsFolder == "/data/skills")
    }

    @Test func changesNameTheRevisionOnScreen() async throws {
        let server = Server(try Self.library())
        let model = try await model(server)
        var sent: [JSONValue] = []
        hub.onCommand = { [self] in sent.append($0["args"]!); return receipt($0) }
        let memory = try #require(model.library.value?.memories.first)
        #expect(await model.correct(memory, description: "Drinks tea.", body: "Green.") == nil)
        #expect(await model.delete(memory) == nil)
        #expect(sent == [try Self.wire().correct_memory, try Self.wire().delete_memory])
        #expect(server.reads == 3)  // what's shown always comes from the server
    }

    @Test func aRefusedChangeSaysWhyAndShowsWhatIsThere() async throws {
        let server = Server(try Self.library())
        let model = try await model(server)
        hub.onCommand = { _ in ["type": "error", "code": "conflict", "message": "That memory changed."] }
        let memory = try #require(model.library.value?.memories.first)
        #expect(await model.correct(memory, description: "x", body: "") == "That memory changed.")
        #expect(server.reads == 2)
    }

    /// Otherwise every retry would send the revision that was just refused.
    @Test func aRefusedEditCanBeSavedOverWhatIsThereNow() async throws {
        let server = Server(try Self.library())
        let model = try await model(server)
        let memory = try #require(model.library.value?.memories.first)
        #expect(model.newer(than: memory) == nil)
        hub.onCommand = { _ in ["type": "error", "code": "conflict", "message": "That memory changed."] }
        let now = ServerLibrary.Memory(id: memory.id, name: memory.name, description: "Quit coffee.", type: "user", body: "", updated: "", revision: "r9")
        let old = try #require(server.library)
        server.library = ServerLibrary(memories: [now], skills: old.skills, skillProblems: [], skillsFolder: old.skillsFolder)
        _ = await model.correct(memory, description: "x", body: "")
        #expect(model.newer(than: memory) == now)
    }

    @Test func aLostAnswerIsAskedForAndNotSentAgain() async throws {
        let model = try await model(Server(Self.library()))
        hub.onCommand = { [self] in receipt($0) }
        hub.dropReplyTo = "command"
        let memory = try #require(model.library.value?.memories.first)
        #expect(await model.delete(memory) == nil)
        #expect(hub.count("command") == 1 && hub.count("command_status") == 1)
    }

    @Test func anUnreachableServerIsNotAnEmptyLibrary() async throws {
        let server = Server(try Self.library())
        let model = try await model(server)
        server.library = nil
        await model.load()
        guard case .stale(let kept) = model.library else { Issue.record("should be stale"); return }
        #expect(kept.memories.count == 1)
        let never = LibraryModel(direct: nil) { try server.read() }
        await never.load()
        guard case .unavailable = never.library else { Issue.record("should be unavailable"); return }
        #expect(!never.canChange)
    }

    @Test func memoriesAreNewestFirstAndCanBeFound() throws {
        func memory(_ id: String, _ updated: String, _ text: String) -> ServerLibrary.Memory {
            .init(id: id, name: id, description: text, type: "user", body: "about \(id)", updated: updated, revision: "r")
        }
        let all = [memory("a", "2026-12-01T00:00:00Z", "Tea"), memory("b", "", "By hand"), memory("c", "2026-12-20T00:00:00Z", "Coffee")]
        #expect(LibraryModel.shown(all, matching: "").map(\.id) == ["c", "a", "b"])
        #expect(LibraryModel.shown(all, matching: " coffee").map(\.id) == ["c"] && LibraryModel.shown(all, matching: "about b").map(\.id) == ["b"])
    }

    @Test func settingsListsBothSections() {
        #expect(Mac11SettingsSection.visible(isDev: true, matching: "memory") == [.memory])
        #expect(Mac11SettingsSection.visible(isDev: false, matching: "skills scripts") == [.skills])
    }

    /// Set BT_RENDER to a folder to look at the screens.
    @Test func screensDraw() async throws {
        let model = try await model(Server(Self.library()))
        let library = try #require(model.library.value)
        let views: [(String, AnyView)] = [
            ("memory", AnyView(Form { Mac11MemorySettings(library: model) }.formStyle(.grouped))),
            ("skills", AnyView(Form { Mac11SkillSettings(library: model) }.formStyle(.grouped))),
            ("edit", AnyView(MemoryEditor(memory: library.memories[0], library: model))),
        ]
        for (name, view) in views {
            let window = NSWindow(contentRect: NSRect(x: -4000, y: -4000, width: 560, height: 460), styleMask: [.titled], backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            let host = NSHostingView(rootView: view.mac11(.body).scrollContentBackground(.hidden).background(.mac11(.ground)).tint(.mac11(.act)).preferredColorScheme(.dark))
            window.contentView = host
            window.orderBack(nil)
            try await Task.sleep(for: .milliseconds(200))
            host.layoutSubtreeIfNeeded()
            #expect(host.fittingSize.height > 0)
            if let folder = ProcessInfo.processInfo.environment["BT_RENDER"], let image = host.bitmapImageRepForCachingDisplay(in: host.bounds) {
                host.cacheDisplay(in: host.bounds, to: image)
                try image.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: folder).appendingPathComponent("\(name).png"))
            }
            window.contentView = nil
            window.close()
        }
    }
}
