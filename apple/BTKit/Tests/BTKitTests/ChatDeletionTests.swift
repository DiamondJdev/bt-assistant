import Foundation
import Testing
@testable import BTKit

/// Deleting a chat here and on Firefly, whichever of them is there at the time.
@MainActor
@Suite struct ChatDeletionTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }
    private let defaults = UserDefaults(suiteName: "chat-deletion-\(UUID().uuidString)")!

    private final class Asked { var ids: [String] = [], sessions: [String] = [], stillRunning = false }
    private let asked = Asked()

    init() {
        hub.history = ["a": [("user", "One")], "b": [("user", "Two")]]
        answer { _ in nil }
    }

    /// Firefly's side of the command. A code refuses it, and nothing deletes it.
    private func answer(_ refusal: @escaping (String) -> String?) {
        let (hub, asked) = (hub, asked)
        hub.onCommand = { frame in
            guard case .string(let request)? = frame["request_id"], frame["name"] == "delete_conversation",
                  case .object(let args)? = frame["args"], case .string(let session)? = args["session_id"] else { return ["type": "error", "code": "invalid", "message": "?"] }
            asked.ids.append(request)
            asked.sessions.append(session)
            asked.stillRunning = asked.stillRunning || hub.rows.values.contains { $0.session == session && $0.state == "running" }
            if let code = refusal(session) { return ["type": "error", "code": .string(code), "message": "BT is making a change."] }
            hub.history[session] = nil
            return ["type": "command_receipt", "request_id": .string(request), "name": "delete_conversation", "result": ["session_id": .string(session)]]
        }
    }

    private func model() throws -> ChatModel {
        let hub = hub
        let chat = ChatModel(direct: try setup.coordinator(), defaults: defaults, makeAPI: { _ in HubAPI(hub: hub) })
        chat.serverAddress = "http://127.0.0.1:8081"
        return chat
    }

    private func connected() async throws -> ChatModel {
        let chat = try model()
        try await eventually { chat.isReachable == true && chat.hasLoadedSessions }
        return chat
    }

    private func summary(_ id: String) -> ChatSessionSummary { ChatSessionSummary(id: id, label: "Chat \(id)", updatedAt: 1) }
    private func waiting(_ chat: ChatModel) -> [String] { chat.direct?.deletions.waiting.map(\.sessionID) ?? [] }

    @Test func aDeletedChatIsGoneHereAndOnFirefly() async throws {
        let chat = try await connected()
        await chat.select("a")
        chat.work(in: URL(fileURLWithPath: "/tmp"))
        chat.note(ContextUse(used: 1, window: 2), from: setup.claude, in: "a", "main")
        await chat.delete(summary("a"))
        #expect(asked.sessions == ["a"] && chat.sessions.map(\.id) == ["b"] && waiting(chat).isEmpty)
        #expect(chat.selectedSessionID == nil && chat.turns.isEmpty && chat.errorMessage == nil)
        #expect(chat.permissions.access(in: "a") == nil && chat.contexts.kept.isEmpty)
        await chat.select("a")  // from a notification, say
        #expect(chat.selectedSessionID == nil && chat.errorMessage == nil)
    }

    @Test func whatBTThoughtGoesWithTheChat() async throws {
        let chat = try await connected()
        for id in ["a", "b"] {
            await chat.select(id)
            provider.scripts = [[RuntimeFrame(.activity, id: "t", body: ["step": "reasoning", "item": "i", "text": "Hm"]), FakeRuntime.ended()]]
            chat.draft = "More"
            await chat.send()
        }
        let kept = try #require(chat.turns.last)
        #expect(chat.pastActivity.count == 2)
        await chat.delete(summary("a"))
        #expect(chat.pastActivity.count == 1 && chat.steps(of: kept) == [.reasoning(item: "i", text: "Hm")])
        chat.serverAddress = "http://127.0.0.1:9999"
        #expect(chat.pastActivity.isEmpty)
    }

    @Test func anotherChatStaysOpen() async throws {
        let chat = try await connected()
        await chat.select("b")
        await chat.delete(summary("a"))
        #expect(chat.selectedSessionID == "b" && chat.turns.map(\.text) == ["Two"])
    }

    @Test func offlineItGoesHereAtOnceAndFromFireflyWhenItIsBack() async throws {
        let chat = try await connected()
        hub.goDown()
        try await eventually { chat.isReachable == false }
        await chat.delete(summary("a"))
        #expect(chat.sessions.map(\.id) == ["b"] && waiting(chat) == ["a"] && asked.ids.isEmpty)
        hub.isUp = true
        try await eventually { waiting(chat).isEmpty }
        #expect(asked.sessions == ["a"] && hub.history["a"] == nil && chat.sessions.map(\.id) == ["b"])
    }

    @Test func aRestartDoesNotForgetIt() async throws {
        let before = try await connected()
        hub.goDown()
        try await eventually { before.isReachable == false }
        await before.delete(summary("a"))
        before.serverAddress = ""
        answer { _ in nil }
        let chat = try model()
        hub.isUp = true
        try await eventually { chat.isReachable == true && waiting(chat).isEmpty && chat.hasLoadedSessions }
        #expect(asked.sessions == ["a"] && chat.sessions.map(\.id) == ["b"])
        #expect(try setup.coordinator().deletions.waiting.isEmpty)
    }

    @Test func aLostAnswerIsAskedForWithTheSameRequest() async throws {
        let chat = try await connected()
        hub.dropReplyTo = "command"
        await chat.delete(summary("a"))
        #expect(chat.sessions.map(\.id) == ["b"])
        try await eventually { waiting(chat).isEmpty }
        #expect(asked.ids.count == 2 && Set(asked.ids).count == 1)
    }

    @Test func oneThatIsGoneAlreadyIsDone() async throws {
        answer { _ in "not_found" }
        let chat = try await connected()
        await chat.delete(summary("a"))
        #expect(waiting(chat).isEmpty && chat.sessions.map(\.id) == ["b"] && chat.direct?.deletions.problem == nil)
    }

    @Test func aRefusalBringsTheChatBackAndSaysWhy() async throws {
        answer { $0 == "a" ? "busy" : nil }
        let chat = try await connected()
        chat.permissions.set(FileAccess(folder: "/tmp", mode: .readOnly), in: "a")
        await chat.delete(summary("a"))
        #expect(Set(chat.sessions.map(\.id)) == ["a", "b"] && waiting(chat).isEmpty)
        #expect(chat.direct?.deletions.problem == "“Chat a” wasn't deleted. BT is making a change.")
        #expect(chat.permissions.access(in: "a") != nil)
        await chat.delete(summary("b"))
        #expect(chat.direct?.deletions.problem == nil && chat.sessions.map(\.id) == ["a"])
    }

    @Test func aRunningReplyIsStoppedAndSavedFirst() async throws {
        let chat = try await connected()
        await chat.select("a")
        (provider.hold, provider.stopsSlowly) = (true, true)
        chat.draft = "More"
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        await chat.delete(summary("a"))
        #expect(asked.ids.isEmpty && waiting(chat) == ["a"] && chat.sessions.map(\.id) == ["b"])
        provider.finish(FakeRuntime.ended(["status": "interrupted", "text": "Hel"]))
        await sending.value
        try await eventually { waiting(chat).isEmpty }
        #expect(provider.interrupts == 1 && asked.sessions == ["a"] && !asked.stillRunning && setup.pending == nil)
        #expect(chat.sessions.map(\.id) == ["b"] && chat.selectedSessionID == nil && chat.turns.isEmpty && !chat.isSending)
    }

    @Test func onlyTheDeletedChatsReplyStops() async throws {
        let chat = try await connected()
        provider.hold = true
        var sending: [Task<Void, Never>] = []
        for id in ["a", "b"] {
            await chat.select(id)
            chat.draft = "More"
            sending.append(Task { await chat.send() })
            try await eventually { chat.streamingText == "Hello" }
        }
        await chat.delete(summary("a"))
        await sending[0].value
        try await eventually { waiting(chat).isEmpty }
        #expect(asked.sessions == ["a"] && !asked.stillRunning && provider.interrupts == 1 && chat.streamingText == "Hello")
        provider.finish(FakeRuntime.ended())
        await sending[1].value
        #expect(chat.turns.map(\.text) == ["Two", "More", "Hello!"])
    }

    @Test func aReplyInAnotherChatGoesOn() async throws {
        let chat = try await connected()
        await chat.select("b")
        provider.hold = true
        chat.draft = "More"
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        await chat.delete(summary("a"))
        #expect(waiting(chat).isEmpty && provider.interrupts == 0 && chat.streamingText == "Hello")
        provider.finish(FakeRuntime.ended())
        await sending.value
        #expect(chat.turns.map(\.text) == ["Two", "More", "Hello!"])
    }

    /// BT was cut off in the middle of a reply, and the chat was deleted before Firefly heard how it ended.
    @Test func aTurnLeftOverFromBeforeDoesNotOpenTheDeletedChatAgain() async throws {
        let crashed = try await connected()
        await crashed.select("a")
        provider.hold = true
        crashed.draft = "More"
        let sending = Task { await crashed.send() }
        try await eventually { crashed.streamingText == "Hello" }
        hub.goDown()
        crashed.serverAddress = ""
        let chat = try model()
        await chat.delete(summary("a"))
        #expect(waiting(chat) == ["a"])
        hub.isUp = true
        try await eventually { waiting(chat).isEmpty && setup.pending == nil }
        try await Task.sleep(for: .milliseconds(100))
        #expect(!asked.stillRunning && chat.selectedSessionID == nil && chat.errorMessage == nil && chat.sessions.map(\.id) == ["b"])
        sending.cancel()
    }

    @Test func whatCannotBeSavedIsNotHidden() async throws {
        let chat = try await connected()
        let file = PrivateFile.directFolder(setup.root.appendingPathComponent("BT Dev")).appendingPathComponent("deletions.json")
        try FileManager.default.createDirectory(at: file.appendingPathComponent("in the way"), withIntermediateDirectories: true)
        await chat.delete(summary("a"))
        #expect(chat.sessions.count == 2 && asked.ids.isEmpty && chat.direct?.deletions.problem?.contains("Chat a") == true)
    }

    @Test func anotherServersDeletionWaitsForThatServer() async throws {
        let chat = try await connected()
        hub.goDown()
        try await eventually { chat.isReachable == false }
        await chat.delete(summary("a"))
        chat.serverAddress = "http://127.0.0.1:9999"
        hub.isUp = true
        try await eventually { chat.isReachable == true }
        try await Task.sleep(for: .milliseconds(60))
        #expect(asked.ids.isEmpty && waiting(chat) == ["a"])
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { waiting(chat).isEmpty }
        #expect(asked.sessions == ["a"])
    }

    @Test func inboxDropsADeletedPitchAndItsJobsAtOnce() async throws {
        hub.pages = [["type": "changes", "v": 2, "live": false, "epoch": "e1", "seq": 3, "reset": true, "more": false, "entries": [
            ["kind": "pitch", "id": "a", "revision": 1, "deleted": false, "state": ["id": "a", "provider": "bt", "title": "Gym", "text": "?", "created_at": 1]],
            ["kind": "pitch", "id": "b", "revision": 1, "deleted": false, "state": ["id": "b", "provider": "bt", "title": "Tea", "text": "?", "created_at": 1]],
            ["kind": "job", "id": "j", "revision": 1, "deleted": false, "state": ["session_id": "a", "branch_id": "main", "instruction": "Look", "state": "paused", "created_at": 1]],
        ]]]
        let chat = try await connected()
        let inbox = InboxModel(direct: try #require(chat.direct))
        try await eventually { inbox.pitches.count == 2 && inbox.jobs.count == 1 }
        hub.goDown()
        try await eventually { chat.isReachable == false }
        await chat.delete(summary("a"))
        #expect(inbox.pitches.map(\.id) == ["b"] && inbox.jobs.isEmpty)
    }

    /// Only the owner deletes chats.
    @Test func noModelOnThisMacCanDeleteAChat() async throws {
        let chat = try await connected()
        await chat.select("a")
        chat.draft = "Delete this chat"
        await chat.send()
        guard case .array(let tools)? = provider.bodies.last?["tools"] else { return #expect(Bool(false)) }
        let names = tools.compactMap { tool in if case .object(let fields) = tool, case .string(let name)? = fields["name"] { name } else { nil } }
        #expect(names.contains("propose_skill_deletion") && !names.contains { $0.contains("delete") || $0.contains("chat") })
    }
}
