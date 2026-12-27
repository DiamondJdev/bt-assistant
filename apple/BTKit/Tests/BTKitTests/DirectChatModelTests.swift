import AppKit
import Foundation
import Testing
@testable import BTKit

/// The chat screen's model over turns that run on this Mac.
@MainActor
@Suite struct DirectChatModelTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }

    /// A socket from the old route would be a second way to run the same message.
    private func model() throws -> ChatModel {
        let hub = hub
        let chat = ChatModel(direct: try setup.coordinator(), makeAPI: { _ in HubAPI(hub: hub) }, makeSocket: { _ in
            Issue.record("opened the old chat socket")
            return URLSessionChatSocket(url: URL(string: "ws://127.0.0.1:1")!)
        })
        chat.serverAddress = "http://127.0.0.1:8081"
        return chat
    }

    private func connected() async throws -> ChatModel {
        let chat = try model()
        try await eventually { chat.isReachable == true }
        return chat
    }

    @Test func aDirectTurnShowsInTheChat() async throws {
        let chat = try await connected()
        chat.draft = " Hi "
        await chat.send()
        #expect(chat.turns.map(\.text) == ["Hi", "Hello!"] && chat.turns.last?.compute == "claude")
        #expect(chat.selectedSessionID == "s-1" && chat.draft.isEmpty && !chat.isSending && chat.errorMessage == nil)
        #expect(chat.provider == "claude" && setup.pending == nil)
        chat.choose("codex")
        chat.draft = "Again"
        await chat.send()
        #expect(provider.bodies.map { $0["provider"] } == ["claude", "codex"] && provider.bodies[1]["revision"] == 3)
        #expect(chat.turns.count == 4 && chat.provider == "codex")
    }

    @Test func offlineKeepsTheDraft() async throws {
        hub.isUp = false
        let chat = try model()
        chat.draft = "Hi"
        await chat.send()
        #expect(chat.draft == "Hi" && chat.turns.isEmpty && chat.errorMessage != nil && !chat.isSending)
        #expect(provider.starts == 0 && hub.received.isEmpty && chat.isReachable == false)
    }

    @Test func anotherConversationDoesNotAbandonTheTurn() async throws {
        hub.history["other"] = [("user", "Old")]
        let chat = try await connected()
        provider.hold = true
        chat.draft = "Hi"
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        await chat.select("other")
        #expect(chat.turns.map(\.text) == ["Old"] && chat.streamingText == nil && chat.isSending)
        chat.draft = "Two"
        await chat.send()
        #expect(chat.draft == "Two" && hub.count("begin") == 1)
        let session = try #require(hub.rows["turn-1"]?.session)
        await chat.select(session)
        #expect(chat.turns.map(\.text) == ["Hi"] && chat.streamingText == "Hello")
        await chat.select("other")
        provider.finish(FakeRuntime.ended())
        await sending.value
        #expect(chat.turns.map(\.text) == ["Old"] && !chat.isSending && chat.streamingText == nil)
        #expect(hub.history[session]?.map(\.text) == ["Hi", "Hello!"] && provider.interrupts == 0)
    }

    @Test func stopEndsTheTurnAndKeepsTheMessage() async throws {
        let chat = try await connected()
        provider.hold = true
        chat.draft = "Hi"
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        #expect(chat.canStop)
        await chat.stop()
        await sending.value
        #expect(provider.interrupts == 1 && chat.turns.map(\.text) == ["Hi"] && !chat.isSending && !chat.canStop)
        #expect(chat.errorMessage == nil && chat.notice != nil && setup.pending == nil)
    }

    @Test func aFailureSaysWhyAndKeepsTheProvider() async throws {
        let chat = try await connected()
        provider.scripts = [[FakeRuntime.ended(["status": "failed", "code": "usage_limit", "message": "Claude's limit was reached.", "text": "", "native_ref": .null])]]
        chat.draft = "Hi"
        await chat.send()
        #expect(chat.errorMessage?.contains("Claude's limit was reached.") == true && chat.turns.map(\.text) == ["Hi"])
        #expect(provider.starts == 1 && chat.provider == "claude")
    }

    @Test func aSignedOutProviderKeepsTheDraft() async throws {
        let chat = try await connected()
        provider.ready = false
        chat.draft = "Hi"
        await chat.send()
        #expect(chat.draft == "Hi" && chat.errorMessage == "Claude is signed out." && hub.count("begin") == 0 && chat.turns.isEmpty)
    }

    /// Firefly was gone before anyone could ask whether the message arrived.
    @Test(arguments: [true, false])
    func anUnsureMessageSettlesByItself(arrived: Bool) async throws {
        let chat = try await connected()
        if arrived { hub.dropReplyTo = "begin" } else { hub.dropRequest = "begin" }
        hub.isUp = false
        chat.draft = "Hi"
        await chat.send()
        #expect(chat.turns.map(\.text) == ["Hi"] && chat.draft.isEmpty && chat.errorMessage != nil)
        hub.isUp = true
        if arrived {
            try await eventually { chat.selectedSessionID == "s-1" && setup.pending == nil }
            #expect(chat.draft.isEmpty && chat.turns.map(\.text) == ["Hi"])
        } else {
            try await eventually { chat.draft == "Hi" }
            #expect(chat.turns.isEmpty)
        }
        #expect(provider.starts == 0)
    }

    @Test func aSlowListDoesNotHideWhatHappenedToAMessage() async throws {
        let chat = try await connected()
        hub.dropRequest = "begin"
        hub.isUp = false
        chat.draft = "Hi"
        await chat.send()
        let gate = Gate()
        hub.onSessions = { await gate.wait() }
        hub.isUp = true
        try await eventually { gate.isWaiting && chat.errorMessage?.contains("back in the box") == true }
        gate.open()
        try await eventually { chat.hasLoadedSessions && chat.isReachable == true }
        try await Task.sleep(for: .milliseconds(50))
        #expect(chat.draft == "Hi" && chat.errorMessage?.contains("back in the box") == true)
    }

    /// The draft is saved a moment after the last keystroke, and quitting can come first.
    @Test func quittingSavesTheLastWords() async throws {
        let chat = try await connected()
        chat.draft = "the last words"
        NotificationCenter.default.post(name: NSApplication.willTerminateNotification, object: nil)
        #expect(try model().draft == "the last words")
    }

    @Test func aSlowProviderDoesNotHideTheOther() async throws {
        let chat = try await connected()
        var (asked, isOpen) = (0, false)
        provider.onReport = {
            asked += 1
            guard asked == 1 else { return }
            while !isOpen { try? await Task.sleep(for: .milliseconds(5)) }
        }
        let loading = Task { await chat.loadLocalProviders() }
        for _ in 0..<200 where chat.runtimes.isEmpty { try await Task.sleep(for: .milliseconds(5)) }
        #expect(chat.runtimes.count == 1)
        isOpen = true
        await loading.value
        #expect(chat.runtimes.count == 2 && chat.providers.map(\.key) == ["claude", "codex"])
    }

    #if BT_DIAGNOSTICS
    @Test func diagnosticsCountEveryUpdateOfTheText() async throws {
        let chat = try await connected()
        chat.enableDiagnostics()
        chat.modules = [LongModule()]
        chat.draft = "Hi"
        await chat.send()
        let turn = try #require(DiagnosticsRecorder.shared.snapshot().turns.last { $0.contextChars == LongModule.length })
        #expect(turn.chunks == 2 && turn.firstTextMs != nil)
    }

    /// Its length tells this turn from other tests' in the shared recorder.
    private struct LongModule: ToolModule {
        static let length = 1237
        let id = "long", tools: [ToolDefinition] = []
        var snapshot: String? { String(repeating: "x", count: Self.length) }
    }
    #endif

    /// A second try while the first message is still unsettled must not lose track of the first.
    @Test(arguments: [true, false])
    func aSecondMessageDoesNotLoseTheFirst(arrived: Bool) async throws {
        let chat = try await connected()
        if arrived { hub.dropReplyTo = "begin" } else { hub.dropRequest = "begin" }
        hub.isUp = false
        chat.draft = "One"
        await chat.send()
        chat.draft = "Two"
        await chat.send()
        #expect(chat.draft == "Two" && chat.turns.map(\.text) == ["One"])
        hub.isUp = true
        await chat.send()  // connects, settles the first, then goes out itself
        try await eventually { !chat.isSending && setup.pending == nil }
        if arrived {
            #expect(chat.selectedSessionID == "s-1" && hub.history["s-1"]?.map(\.text) == ["One", "Two", "Hello!"])
            #expect(chat.turns.map(\.text) == ["One", "Two", "Hello!"] && chat.draft.isEmpty)
        } else {
            #expect(chat.turns.map(\.text) == ["Two", "Hello!"] && chat.draft == "One")
        }
        #expect(hub.history.count == 1 && provider.starts == 1)
    }

    /// BT Dev's permission for servers that aren't on this Mac changes without the address changing.
    @Test func aServerThatIsNoLongerAllowedIsLeft() async throws {
        final class Permission { var isOn = true }
        let hub = hub, permission = Permission()
        let chat = ChatModel(direct: try setup.coordinator(), makeAPI: { _ in HubAPI(hub: hub) }, makeEndpoints: {
            ChatEndpoints(serverAddress: $0, loopbackOnly: !permission.isOn)
        })
        chat.serverAddress = "https://bt.example.ts.net"
        try await eventually { chat.isReachable == true }
        permission.isOn = false
        chat.startNewConversation()
        try await Task.sleep(for: .milliseconds(60))
        #expect(!hub.isConnected && hub.count("hello") == 1)
        permission.isOn = true
        await chat.loadSessions()
        try await eventually { hub.isConnected }
    }

    /// Nothing is open after a restart, so the conversation opens to say its last message got no answer.
    @Test(arguments: ["", "Typing"])
    func aCrashIsExplainedAfterTheRestart(draft: String) async throws {
        let crashed = try await connected()
        provider.hold = true
        crashed.draft = "Hi"
        let sending = Task { await crashed.send() }
        try await eventually { crashed.streamingText == "Hello" }
        crashed.serverAddress = ""  // that process is gone; its record isn't
        let chat = try model()
        chat.draft = draft
        try await eventually { setup.pending == nil && !chat.sessions.isEmpty }
        if draft.isEmpty {
            try await eventually { chat.errorMessage != nil }
            #expect(chat.selectedSessionID == "s-1" && chat.turns.map(\.text) == ["Hi"])
            #expect(chat.errorMessage?.contains("cut off") == true)
        } else {
            try await Task.sleep(for: .milliseconds(100))
            #expect(chat.selectedSessionID == nil && chat.draft == "Typing")
        }
        #expect(provider.starts == 1)
        sending.cancel()
    }

    @Test func aStuckReplyIsShownUntilDiscarded() async throws {
        let chat = try await connected()
        hub.refuse = ("finish", "conflict")
        chat.draft = "Hi"
        await chat.send()
        #expect(chat.stuckTurn != nil && chat.turns.map(\.text) == ["Hi", "Hello!"])
        await chat.discardStuckTurn()
        #expect(chat.stuckTurn == nil && setup.pending == nil)
    }

    @Test func aStuckReplyLeavesOtherChatsAlone() async throws {
        hub.history["other"] = [("user", "Old"), ("bt", "Reply")]
        let chat = try await connected()
        hub.refusedTurn = "turn-1"
        chat.draft = "Hi"
        await chat.send()
        let session = try #require(chat.selectedSessionID)
        await chat.select("other")
        #expect(chat.stuckTurn == nil && !chat.stuck.isEmpty)
        chat.draft = "Two"
        await chat.send()
        #expect(chat.turns.map(\.text) == ["Old", "Reply", "Two", "Hello!"] && chat.errorMessage == nil)
        await chat.select(session)
        #expect(chat.stuckTurn != nil)
    }

    @Test func roadmapChangesAreNotSentWhereTheyCannotRun() async throws {
        let chat = try await connected()
        let store = AppStore(chat: chat)
        store.projects = [
            Project(id: "new", name: "New", path: "", stack: "Swift"),
            Project(id: "old", name: "Old", path: "", stack: "Swift", stages: [RoadmapStage(index: 1, name: "Build", status: .current)]),
        ]
        // Projects has nothing to edit by hand until there is a roadmap, so only the second message points there.
        #expect(await store.draftRoadmap(projectID: "new") == false && chat.errorMessage?.contains("Projects") == false)
        #expect(await store.editRoadmap(projectID: "old") == false && chat.errorMessage?.contains("Projects") == true)
        #expect(provider.starts == 0 && chat.turns.isEmpty && chat.draft.isEmpty)
        #expect(store.route == .bt && chat.errorMessage?.contains("roadmap") == true)
    }
}

struct HubAPI: ChatAPI {
    let hub: FakeHub
    func sessions(matching query: String, limit: Int) async throws -> [ChatSessionSummary] {
        await hub.onSessions?()
        return await MainActor.run { hub.history.keys.filter { !$0.contains("#") }.sorted().map { ChatSessionSummary(id: $0, label: $0, updatedAt: 1) } }
    }
    func history(sessionID: String, branchID: String?, limit: Int) async throws -> [ChatTurn] {
        await MainActor.run { hub.turns(branchID.map { hub.key(sessionID, $0) } ?? hub.activeKey(sessionID)) }
    }
    func memories() async throws -> [ServerMemory] { [] }
    func providers() async throws -> [ProviderStatus] { [] }
    func requests() async throws -> [ServerRequest] { [] }
    func answer(requestID: String, decision: String, feedback: String?) async throws {}
}
