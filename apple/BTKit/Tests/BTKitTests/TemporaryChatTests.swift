import Foundation
import Testing
@testable import BTKit

/// A temporary chat runs without Firefly, sends only its own messages, and leaves nothing on disk or in the regular chat.
@MainActor
@Suite struct TemporaryChatTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }
    private var folder: URL { setup.root.appendingPathComponent("bt-temporary-mac-dev", isDirectory: true) }

    init() {
        provider.temporaryProblems = ["codex": "Codex isn't available for temporary chats."]
    }

    /// No server address, so nothing here can have used one.
    private func opened(defaults: UserDefaults? = nil) async throws -> (TemporaryChat, ChatModel) {
        let chat = ChatModel(direct: try setup.coordinator(), defaults: defaults, makeAPI: { [hub] _ in HubAPI(hub: hub) })
        await chat.loadLocalProviders()
        let temporary = TemporaryChat(runtime: provider, chat: chat, folder: folder)
        temporary.open()
        return (temporary, chat)
    }

    private func send(_ text: String, in temporary: TemporaryChat) async {
        temporary.draft = text
        await temporary.send()
    }

    private func files(in folder: URL) -> [String] {
        (FileManager.default.enumerator(atPath: folder.path)?.allObjects as? [String] ?? []).filter { !$0.hasSuffix("direct") && $0 != "BT Dev" }
    }

    @Test func closingItForgetsItsParsedText() async throws {
        _ = MarkdownCache.text("a secret", style: "plain") { AttributedString("a secret") }
        try await opened().0.close()
        var isParsedAgain = false
        _ = MarkdownCache.text("a secret", style: "plain") {
            isParsedAgain = true
            return AttributedString("a secret")
        }
        #expect(isParsedAgain)
    }

    @Test func itRunsWithoutAServerAndSavesNothing() async throws {
        let defaults = try #require(UserDefaults(suiteName: UUID().uuidString))
        let (temporary, chat) = try await opened(defaults: defaults)
        let reads = LocalToolDispatcher.safeReads
        await send("A secret", in: temporary)
        await send("And another", in: temporary)
        #expect(temporary.turns.map(\.text) == ["A secret", "Hello!", "And another", "Hello!"])
        #expect(provider.bodies.count == 2)
        let body = try #require(provider.bodies.last)
        #expect(body["temporary"] == true && body["tools"] == [] && body["resume_ref"] == .null && body["context"] == nil)
        #expect(body["revision"] == 3 && body["seen_revision"] == 0 && body["session_id"] == "temporary")
        guard case .array(let history)? = body["history"] else { Issue.record("no history"); return }
        #expect(history.count == 3 && history.first == ["role": "user", "text": "A secret"])
        // Firefly, the regular chat, its record of an unfinished turn and the settings never heard of it.
        #expect(hub.history.isEmpty && chat.turns.isEmpty && chat.draft.isEmpty && setup.pending == nil && !chat.isSending)
        #expect(files(in: setup.root).isEmpty && reads == LocalToolDispatcher.safeReads)
        #expect(defaults.data(forKey: ModelSelection.key) == nil)
    }

    @Test func closingDiscardsIt() async throws {
        let (temporary, _) = try await opened()
        await send("A secret", in: temporary)
        temporary.draft = "more"
        temporary.close()
        #expect(!temporary.isOpen && !temporary.isShown && temporary.turns.isEmpty && temporary.draft.isEmpty)
        temporary.open()
        #expect(temporary.isShown && temporary.turns.isEmpty)
        await send("Hi", in: temporary)
        #expect(provider.bodies.last?["revision"] == 1)
    }

    /// The runtime's last words must not land in the next chat.
    @Test func closingStopsTheReplyAndDropsIt() async throws {
        let (temporary, _) = try await opened()
        provider.hold = true
        temporary.draft = "A secret"
        let sending = Task { await temporary.send() }
        try await eventually { temporary.streamingText == "Hello" }
        temporary.close()
        temporary.open()
        await sending.value
        #expect(provider.interrupts == 1 && temporary.turns.isEmpty && temporary.notice == nil && !temporary.isSending)
    }

    @Test func itKnowsHowFullItIsUntilItCloses() async throws {
        let (chat, _) = try await opened()
        #expect(chat.contextUse == nil)
        provider.scripts = [[FakeRuntime.ended(["context": ["used": 10, "window": 40]])]]
        await send("Hi", in: chat)
        #expect(chat.contextUse == ContextUse(used: 10, window: 40))
        chat.close()
        #expect(chat.contextUse == nil)
    }

    /// Asking again takes messages away, so the old number is too high unless they come back.
    @Test(arguments: [("interrupted", nil), ("failed", 10)] as [(JSONValue, Int?)])
    func messagesThatGoTakeTheirReadingAlong(status: JSONValue, used: Int?) async throws {
        let (chat, _) = try await opened()
        provider.scripts = [[FakeRuntime.ended(["context": ["used": 10, "window": 40]])], [FakeRuntime.ended(["status": status])]]
        await send("Hi", in: chat)
        await chat.askAgain(chat.turns[0])
        #expect(chat.contextUse?.used == used)
    }

    @Test func stopEndsTheReply() async throws {
        let (temporary, _) = try await opened()
        provider.hold = true
        temporary.draft = "Hi"
        let sending = Task { await temporary.send() }
        try await eventually { temporary.streamingText == "Hello" }
        await temporary.stop()
        await sending.value
        #expect(provider.interrupts == 1 && !temporary.isSending && temporary.turns.map(\.text) == ["Hi"])
        #expect(temporary.notice == "You stopped this reply.")
    }

    /// The runtime can still be starting when Stop is pressed.
    @Test func stopBeforeTheTurnStartsStillStopsIt() async throws {
        let (temporary, _) = try await opened()
        provider.hold = true
        var stopping: Task<Void, Never>?
        provider.onStart = { stopping = Task { await temporary.stop() } }
        await send("Hi", in: temporary)
        await stopping?.value
        #expect(provider.interrupts >= 1 && !temporary.isSending)
    }

    @Test func aFailureGivesTheMessageBack() async throws {
        let (temporary, _) = try await opened()
        provider.scripts = [[FakeRuntime.ended(["status": "failed", "text": "", "code": "too_large", "message": "Too large."])]]
        await send("Hi", in: temporary)
        #expect(temporary.turns.isEmpty && temporary.draft == "Hi" && temporary.errorMessage == "Too large.")
    }

    /// Nothing is saved, so there are no versions: the old message, its reply and everything after are gone.
    @Test func anEditReplacesWhatCameAfter() async throws {
        let (temporary, _) = try await opened()
        await send("Hi", in: temporary)
        await send("More", in: temporary)
        temporary.draft = "half a thought"
        temporary.edit(temporary.turns[0])
        #expect(temporary.edited == "Hi" && !temporary.canSendEdit)
        temporary.edited = "Better"
        await temporary.askAgain(temporary.turns[1])  // would take the message being edited away
        #expect(temporary.turns.count == 4 && temporary.editing != nil && provider.starts == 2)
        await temporary.sendEdit()
        #expect(temporary.turns.map(\.text) == ["Better", "Hello!"] && temporary.editing == nil && temporary.draft == "half a thought")
        #expect(provider.bodies.last?["revision"] == 1)
        await temporary.askAgain(temporary.turns[1])
        #expect(temporary.turns.map(\.text) == ["Better", "Hello!"] && provider.starts == 4)
    }

    @Test func anEditThatFailsBringsEverythingBack() async throws {
        let (temporary, _) = try await opened()
        await send("Hi", in: temporary)
        await send("More", in: temporary)
        provider.scripts = [[FakeRuntime.ended(["status": "failed", "text": "", "code": "too_large", "message": "Too large."])]]
        temporary.edit(temporary.turns[0])
        temporary.edited = "Better"
        await temporary.sendEdit()
        #expect(temporary.turns.map(\.text) == ["Hi", "Hello!", "More", "Hello!"] && temporary.errorMessage == "Too large.")
        #expect(temporary.editing?.id == temporary.turns[0].id && temporary.edited == "Better" && temporary.draft.isEmpty)
    }

    /// A runtime that died couldn't remove its own files, so the app does.
    @Test func aRuntimeCrashLeavesNoFiles() async throws {
        let (temporary, _) = try await opened()
        provider.crash = true
        provider.onStart = { [folder] in try? leave(in: folder) }
        await send("Hi", in: temporary)
        #expect(!FileManager.default.fileExists(atPath: folder.path))
        #expect(temporary.draft == "Hi" && temporary.errorMessage != nil && !temporary.isSending)
    }

    @Test func theNextLaunchRemovesWhatACrashLeft() async throws {
        try leave(in: folder)
        let (temporary, _) = try await opened()
        #expect(!FileManager.default.fileExists(atPath: folder.path) && temporary.turns.isEmpty)
    }

    // MARK: Who may answer

    @Test func onlyACheckedProviderAnswers() async throws {
        let (temporary, chat) = try await opened()
        chat.pick(ModelChoice(provider: "codex", model: "opus"))
        #expect(temporary.choice?.provider == "claude" && temporary.problem == nil)
        #expect(temporary.problem(of: "codex") == "Codex isn't available for temporary chats.")
        temporary.pick(model: "sonnet", of: "claude")
        await send("Hi", in: temporary)
        #expect(provider.bodies.last?["model"] == "sonnet")
        // The pick stays in this chat.
        #expect(chat.choice?.provider == "codex")
    }

    @Test func withNobodyToAnswerItSaysWhy() async throws {
        provider.temporaryProblems["claude"] = "Claude 9.9 isn't available for temporary chats."
        let (temporary, _) = try await opened()
        #expect(temporary.choice == nil && temporary.problem?.contains("Claude 9.9") == true)
        #expect(temporary.problem?.contains("Codex isn't available") == true)
        await send("Hi", in: temporary)
        #expect(provider.bodies.isEmpty && temporary.draft == "Hi")
    }

    @Test func aProviderWithoutModelsSaysWhy() async throws {
        provider.listsNoModels = ["claude"]
        let (temporary, _) = try await opened()
        #expect(temporary.choice == nil && temporary.problem?.contains("Claude didn't say which models it has.") == true)
    }

    /// A runtime older than this app says nothing about temporary chats, which must not count as a yes.
    @Test func aRuntimeThatDoesNotSayIsNotAsked() {
        let status = ProviderStatus(key: "claude", installed: true, version: "1", signedIn: true, accountLabel: nil, status: "ready", resetAt: nil, message: nil)
        #expect(RuntimeReport(status: status, models: nil, capabilities: nil).temporaryProblem != nil)
    }

    // MARK: Getting around

    @Test func otherChatsHideItAndTheShortcutBringsItBack() async throws {
        let (temporary, chat) = try await opened()
        let store = AppStore(chat: chat, liveDataOnly: true)
        store.temporary = temporary
        let router = Mac11Router(store: store)
        await send("Hi", in: temporary)
        router.newChat()
        #expect(temporary.isOpen && !temporary.isShown && router.selected == .chat)
        router.open(.home)
        router.newTemporaryChat()
        #expect(temporary.isShown && router.selected == .chat && temporary.turns.count == 2)
        router.open(.home)
        router.select(.chat)
        #expect(temporary.isShown)
        router.open(.chat(sessionID: "s-1"))
        #expect(temporary.isOpen && !temporary.isShown)
        temporary.open()
        // Home's box starts a regular chat.
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true }
        store.today.draft = "Hello"
        router.sendFromHome()
        #expect(!temporary.isShown)
    }

    /// Recovery and Inbox borrow the regular chat on their own. The box being typed in must not turn into a saved chat's.
    @Test func onlyTheOwnerPutsAnotherChatInItsPlace() async throws {
        let (temporary, chat) = try await opened()
        await chat.select("s-1")
        await chat.select(nil)
        #expect(temporary.isShown)
        let store = AppStore(chat: chat, liveDataOnly: true)
        store.temporary = temporary
        let router = Mac11Router(store: store)
        router.open(.chat(sessionID: "s-1"))  // waits for a server
        router.newTemporaryChat()
        chat.serverAddress = "http://127.0.0.1:8081"
        router.openPendingChat()
        await Task.yield()
        #expect(temporary.isShown && chat.selectedSessionID == nil)
    }
}

private func leave(in folder: URL) throws {
    try FileManager.default.createDirectory(at: folder.appendingPathComponent("turn/config"), withIntermediateDirectories: true)
    try Data("x".utf8).write(to: folder.appendingPathComponent("turn/config/.claude.json"))
}
