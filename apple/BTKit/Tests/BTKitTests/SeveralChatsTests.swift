import Foundation
import Testing
@testable import BTKit

/// Chats that answer at the same time on this Mac.
@MainActor
@Suite struct SeveralChatsTests {
    private let setup = DirectSetup()
    private let defaults = UserDefaults(suiteName: "several-\(UUID().uuidString)")!
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }

    private func connected() async throws -> ChatModel {
        hub.history["a"] = [("user", "One"), ("bt", "First")]
        hub.history["b"] = [("user", "Two"), ("bt", "Second")]
        let hub = hub
        let chat = ChatModel(direct: try setup.coordinator(), defaults: defaults, makeAPI: { _ in HubAPI(hub: hub) })
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true && chat.hasLoadedSessions }
        provider.hold = true
        return chat
    }

    /// Sends in a chat and waits until its reply has begun.
    private func start(_ text: String, in id: String?, _ chat: ChatModel) async throws -> Task<Void, Never> {
        if let id { await chat.select(id) } else { chat.startNewConversation() }
        chat.draft = text
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" && chat.canStop }
        return sending
    }

    private func ask(_ id: String, turn: String) -> RuntimeFrame {
        RuntimeFrame(.permissionRequest, id: id, body: [
            "turn": .string(turn), "kind": "command", "title": .string("make \(id)"), "text": "", "folder": "", "call": .string("call-\(id)"),
        ])
    }

    private func turn(in session: String) throws -> String { try #require(hub.rows.first { $0.value.session == session }?.key) }

    @Test func eachChatShowsOnlyItsOwnReply() async throws {
        let chat = try await connected()
        let first = try await start("More A", in: "a", chat)
        let second = try await start("More B", in: "b", chat)
        #expect(hub.count("begin") == 2 && chat.replies.count == 2)
        provider.say(" there", turn: try turn(in: "a"))
        try await eventually { chat.replies.first { $0.sessionID == "a" }?.text == "Hello there" }
        #expect(chat.streamingText == "Hello")
        // Opening a chat in the middle of its reply shows what's there so far.
        await chat.select("a")
        #expect(chat.streamingText == "Hello there" && chat.turns.map(\.text) == ["One", "First", "More A"])
        provider.finish(FakeRuntime.ended(), turn: try turn(in: "b"))
        await second.value
        #expect(chat.streamingText == "Hello there" && chat.isSending && chat.turns.count == 3)
        provider.finish(FakeRuntime.ended(), turn: try turn(in: "a"))
        await first.value
        #expect(!chat.isSending && chat.turns.map(\.text) == ["One", "First", "More A", "Hello!"])
        #expect(hub.history["b"]?.map(\.text) == ["Two", "Second", "More B", "Hello!"])
    }

    @Test func stopEndsOnlyTheChatOnScreen() async throws {
        let chat = try await connected()
        let first = try await start("More A", in: "a", chat)
        let second = try await start("More B", in: "b", chat)
        await chat.stop()
        await second.value
        #expect(provider.interrupts == 1 && !chat.isSending && chat.notice == "You stopped this reply.")
        #expect(chat.status(of: "a") == .working && chat.status(of: "b") == nil)
        provider.finish(FakeRuntime.ended())
        await first.value
        #expect(hub.history["a"]?.last?.text == "Hello!")
    }

    @Test func aNewChatStartsWhileAnotherAnswers() async throws {
        let chat = try await connected()
        let first = try await start("New one", in: nil, chat)
        let session = try #require(chat.selectedSessionID)
        let second = try await start("New two", in: nil, chat)
        #expect(chat.selectedSessionID != session && chat.turns.map(\.text) == ["New two"])
        #expect(chat.status(of: session) == .working)
        provider.finish(FakeRuntime.ended(), turn: try turn(in: session))
        await first.value
        #expect(chat.turns.map(\.text) == ["New two"] && chat.status(of: session) == .done)
        await chat.stop()
        await second.value
    }

    @Test func theListSaysHowRepliesEndedUntilTheChatIsOpened() async throws {
        let chat = try await connected()
        let first = try await start("More A", in: "a", chat)
        let second = try await start("More B", in: "b", chat)
        chat.startNewConversation()
        provider.finish(FakeRuntime.ended(), turn: try turn(in: "a"))
        provider.finish(FakeRuntime.ended(["status": "failed", "code": "usage_limit", "message": "Claude's limit was reached.", "text": ""]), turn: try turn(in: "b"))
        await first.value
        await second.value
        #expect(chat.status(of: "a") == .done && chat.status(of: "b") == .failed && chat.errorMessage == nil)
        await chat.select("a")
        #expect(chat.status(of: "a") == nil && chat.errorMessage == nil)
        // Its chat says why, as it would have if it had been open.
        await chat.select("b")
        #expect(chat.status(of: "b") == nil && chat.errorMessage?.contains("Claude's limit was reached.") == true)
        #expect(chat.limited?.text == "More B")
    }

    /// The owner looks at another version of the same chat when it ends.
    @Test func aFailureIsShownInTheVersionItHappenedIn() async throws {
        let chat = try await connected()
        chat.ended["a"] = EndedReply(status: .failed, branchID: "main", problem: "Why")
        await chat.open("a", branch: "other")
        #expect(chat.errorMessage != "Why" && chat.status(of: "a") == .failed)
        await chat.open("a", branch: "main")
        #expect(chat.errorMessage == "Why" && chat.status(of: "a") == nil)
    }

    @Test func aLostConnectionIsReportedInItsOwnChat() async throws {
        let chat = try await connected()
        await chat.select("a")
        hub.dropRequest = "begin"
        hub.onRequest["begin"] = { [hub] in
            hub.isUp = false
            Task { await chat.select("b") }
        }
        chat.draft = "More"
        await chat.send()
        await chat.select("b")
        #expect(chat.errorMessage?.contains("while your message was being sent") != true)
    }

    @Test func aReplyThatEndsOnScreenLeavesNoStatus() async throws {
        let chat = try await connected()
        let first = try await start("More A", in: "a", chat)
        provider.finish(FakeRuntime.ended())
        await first.value
        #expect(chat.status(of: "a") == nil)
    }

    @Test func questionsWaitInTwoChats() async throws {
        let chat = try await connected()
        for id in ["a", "b"] { chat.permissions.set(FileAccess(folder: FileManager.default.temporaryDirectory.path, mode: .readOnly), in: id) }
        let first = try await start("More A", in: "a", chat)
        let second = try await start("More B", in: "b", chat)
        let turns = (a: try turn(in: "a"), b: try turn(in: "b"))
        provider.push(ask("qa", turn: turns.a), turn: turns.a)
        provider.push(ask("qb", turn: turns.b), turn: turns.b)
        try await eventually { chat.permissions.asks.count == 2 }
        #expect(chat.asks.map(\.id) == ["qb"] && chat.status(of: "a") == .approval && chat.status(of: "b") == .approval)
        #expect(chat.permissions.session(asking: "qa") == "a" && chat.permissions.session(asking: "qb") == "b")
        // Answered from Inbox or a notification, while another chat is open.
        await chat.answer(try #require(chat.permissions.asks.first { $0.id == "qa" }), allow: true)
        try await eventually { chat.permissions.asks.map(\.id) == ["qb"] }
        #expect(provider.permissions == ["qa true -"] && chat.status(of: "a") == .working)
        // Words in the box answer the chat on screen.
        chat.draft = "Not that"
        await chat.send()
        #expect(provider.permissions == ["qa true -", "qb false Not that"] && chat.permissions.asks.isEmpty)
        provider.finish(FakeRuntime.ended(), turn: turns.a)
        provider.finish(FakeRuntime.ended(), turn: turns.b)
        await first.value
        await second.value
    }

    @Test func anErrorElsewhereDoesNotClearTheOneOnScreen() async throws {
        let chat = try await connected()
        let first = try await start("More A", in: "a", chat)
        await chat.select("b")
        chat.errorMessage = "Something here"
        await chat.stop()  // nothing runs here
        #expect(provider.interrupts == 0 && chat.isBusy("a") && !chat.isSending)
        provider.finish(FakeRuntime.ended(["status": "failed", "code": "crashed", "text": ""]))
        await first.value
        #expect(chat.status(of: "a") == .failed && chat.errorMessage == "Something here")
        #expect(chat.turns.map(\.text) == ["Two", "Second"])
    }
}
