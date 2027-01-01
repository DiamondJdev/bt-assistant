import Foundation
import Testing
@testable import BTKit

/// A chat with a folder on this Mac: which chat has it, and how it asks before it does something.
@MainActor
@Suite struct ChatPermissionTests {
    private let setup = DirectSetup()
    private let defaults = UserDefaults(suiteName: UUID().uuidString)!
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }
    private let folder = FileManager.default.temporaryDirectory

    private func connected() async throws -> ChatModel {
        let hub = hub
        let chat = ChatModel(direct: try setup.coordinator(), defaults: defaults, makeAPI: { _ in HubAPI(hub: hub) })
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true }
        await chat.loadLocalProviders()
        return chat
    }

    private func send(_ text: String, in chat: ChatModel) async {
        chat.draft = text
        await chat.send()
    }

    private static func ask(_ id: String, kind: String = "command", title: String = "make test", ranIn: String = "") -> RuntimeFrame {
        RuntimeFrame(.permissionRequest, id: id, body: ["turn": "turn-1", "kind": .string(kind), "title": .string(title), "text": "", "folder": .string(ranIn), "call": .string("call-\(id)")])
    }

    /// A chat whose turn waits for answers to `frames`.
    private func waiting(_ frames: [RuntimeFrame]) async throws -> (ChatModel, Task<Void, Never>) {
        let chat = try await connected()
        chat.work(in: folder)
        provider.hold = true
        provider.scripts = [frames]
        chat.draft = "Run the tests"
        let sending = Task { await chat.send() }
        try await eventually { chat.asks.count == frames.count }
        return (chat, sending)
    }

    /// Inbox, Home and both composers read these, and a reply can come in hundreds of pieces.
    @Test func aPieceOfTheReplyChangesOnlyTheText() async throws {
        let (chat, sending) = try await waiting([Self.ask("a")])
        var redraws = 0
        withObservationTracking { _ = (chat.permissions.waiting, chat.isSending, chat.activity, chat.status(of: "s-1")) } onChange: { MainActor.assumeIsolated { redraws += 1 } }
        provider.say("Hel")
        try await eventually { chat.streamingText == "Hel" }
        #expect(redraws == 0 && chat.asks.count == 1)
        await chat.stop()
        await sending.value
        #expect(redraws == 1 && chat.asks.isEmpty)
    }

    // MARK: The folder

    @Test func aChatStartsWithoutAFolder() async throws {
        let chat = try await connected()
        await send("Hi", in: chat)
        #expect(chat.fileAccess == nil && provider.bodies.first?["files"] == nil)
    }

    @Test func aNewChatKeepsItsFolderAndOthersDoNotGetIt() async throws {
        let chat = try await connected()
        chat.work(in: folder)
        await send("Hi", in: chat)
        let access = FileAccess(folder: folder.path, mode: .readOnly)
        #expect(provider.bodies.first?["files"] == ["folder": .string(folder.path), "mode": "read-only"])
        #expect(chat.selectedSessionID == "s-1" && chat.fileAccess == access)
        chat.startNewConversation()
        #expect(chat.fileAccess == nil)
        // It's still there after a restart.
        let again = try await connected()
        #expect(again.fileAccess == nil)
        await again.select("s-1")
        #expect(again.fileAccess == access)
        again.work(in: nil)
        await send("Again", in: again)
        #expect(provider.bodies.last?["files"] == nil)
    }

    @Test func aFolderPickedForAnUnsentChatIsDropped() async throws {
        let chat = try await connected()
        chat.work(in: folder)
        chat.startNewConversation()
        #expect(chat.fileAccess == nil)
    }

    @Test func aMissingFolderStopsTheMessageBeforeItIsStored() async throws {
        let chat = try await connected()
        chat.work(in: folder.appendingPathComponent("gone \(UUID().uuidString)"))
        await send("Hi", in: chat)
        #expect(provider.bodies.isEmpty && hub.count("begin") == 0 && chat.draft == "Hi")
        #expect(chat.errorMessage?.contains("can't find this chat's folder") == true)
    }

    @Test func compactingUsesTheFolder() async throws {
        let chat = try await connected()
        chat.work(in: folder)
        await send("Hi", in: chat)
        await chat.compact()
        let files: JSONValue = ["folder": .string(folder.path), "mode": "read-only"]
        #expect(provider.compacted.first?["files"] == files)
        // Claude keeps the conversation under the folder it last ran in, whatever is picked for the next message.
        chat.work(in: nil)
        await chat.compact()
        #expect(chat.fileAccess == nil && provider.compacted.last?["files"] == files)
        await send("Again", in: chat)
        chat.work(in: folder)
        await chat.compact()
        #expect(provider.compacted.count == 3 && provider.compacted.last?["files"] == nil)
    }

    @Test(arguments: [true, false]) func aPickMadeWhileANewChatIsSentIsKept(removes: Bool) async throws {
        let chat = try await connected()
        chat.work(in: folder)
        let other = folder.appendingPathComponent("other")
        hub.onRequest["begin"] = { chat.work(in: removes ? nil : other) }
        await send("Hi", in: chat)
        #expect(provider.bodies.first?["files"] == ["folder": .string(folder.path), "mode": "read-only"])
        #expect(chat.selectedSessionID == "s-1" && chat.fileAccess?.folder == (removes ? nil : other.path))
    }

    // MARK: Auto and Bypass permissions

    @Test func bypassIsConfirmedOnceInEachFolder() async throws {
        let chat = try await connected()
        #expect(chat.turnOn(.bypass) && chat.fileAccess == nil)  // no folder, nothing to turn on
        chat.work(in: folder)
        #expect(!chat.turnOn(.bypass) && chat.fileAccess?.mode == .readOnly)
        chat.agreeToBypass()
        #expect(chat.fileAccess?.mode == .bypass)
        await send("Hi", in: chat)
        #expect(provider.bodies.last?["files"] == ["folder": .string(folder.path), "mode": "bypass"])
        #expect(chat.turnOn(.readOnly) && chat.turnOn(.bypass) && chat.fileAccess?.mode == .bypass)
        chat.choose(folder.appendingPathComponent("other"))
        #expect(chat.fileAccess?.mode == .readOnly && !chat.turnOn(.bypass))
        // Kept after a restart, until the folder is removed.
        let again = ChatPermissions(defaults: defaults)
        #expect(again.bypassFolders == [folder.path])
        again.set(nil, in: "s-1")
        #expect(again.folders.map(\.path) == [folder.path] && again.folders.map(\.chats) == [0])  // or there'd be no way to take it back
        again.removeFolder(folder.path)
        #expect(ChatPermissions(defaults: defaults).bypassFolders.isEmpty)
    }

    @Test func aModelWithoutAutoPutsTheChatInReadOnly() async throws {
        provider.extraModels = [RuntimeModel(id: "old", name: "Old", isDefault: false, efforts: [], context: nil, auto: false)]
        let chat = try await connected()
        chat.work(in: folder)
        #expect(chat.turnOn(.auto) && chat.fileAccess?.mode == .auto)
        chat.dropModeModelCannotRun()
        #expect(chat.fileAccess?.mode == .auto && chat.notice == nil)
        chat.pick(model: "old", of: "claude")
        #expect(chat.problem(with: .auto) == "Old can't run Auto." && chat.problem(with: .bypass) == nil)
        // Even when no screen has noticed yet.
        await send("Hi", in: chat)
        #expect(provider.bodies.last?["files"] == ["folder": .string(folder.path), "mode": "read-only"])
        #expect(chat.fileAccess?.mode == .readOnly)
        _ = chat.turnOn(.auto)
        #expect(chat.fileAccess?.mode == .readOnly)
        // What the row under the box does as soon as the model changes.
        chat.pick(model: "opus", of: "claude")
        _ = chat.turnOn(.auto)
        chat.pick(model: "old", of: "claude")
        chat.dropModeModelCannotRun()
        #expect(chat.fileAccess?.mode == .readOnly && chat.notice == "Old can't run Auto. This chat is in Read-only from your next message.")
    }

    // MARK: Questions

    @Test func eachQuestionGetsItsOwnAnswerOnce() async throws {
        let (chat, sending) = try await waiting([Self.ask("a"), Self.ask("b", kind: "edit", title: "/p/a.txt")])
        let asks = chat.asks
        #expect(asks.map(\.title) == ["make test", "/p/a.txt"] && asks.allSatisfy { $0.provider == "claude" && $0.folder == folder.path })
        await chat.answer(asks[1], allow: false)
        await chat.answer(asks[0], allow: true)
        await chat.answer(asks[0], allow: false)
        #expect(provider.permissions == ["b false -", "a true -"] && chat.asks.isEmpty)
        #expect(chat.activity == [.refused(kind: "edit"), .file(id: "call-a", kind: "command", worked: nil)])
        provider.finish(FakeRuntime.ended())
        await sending.value
    }

    @Test func aReplyIsANoWithWords() async throws {
        let (chat, sending) = try await waiting([Self.ask("a")])
        await send("Use npm instead", in: chat)
        #expect(provider.permissions == ["a false Use npm instead"] && chat.draft.isEmpty && provider.bodies.count == 1)
        provider.finish(FakeRuntime.ended())
        await sending.value
    }

    @Test func aCommandNamesWhereItRuns() async throws {
        let (chat, sending) = try await waiting([Self.ask("a", ranIn: "/elsewhere")])
        #expect(chat.asks.first?.folder == "/elsewhere")
        await chat.stop()
        await sending.value
    }

    @Test func filesDoNotGoWithAnAnswer() async throws {
        let (chat, sending) = try await waiting([Self.ask("a")])
        let file = folder.appendingPathComponent("\(UUID().uuidString).txt")
        try Data("words".utf8).write(to: file)
        defer { try? FileManager.default.removeItem(at: file) }
        await chat.attach([.file(file)])
        try await eventually { !chat.draftFiles.isEmpty }
        await send("Look at this instead", in: chat)
        #expect(provider.permissions.isEmpty && chat.draft == "Look at this instead" && chat.answerProblem != nil)
        await chat.stop()
        await sending.value
    }

    @Test func eachProviderRemembersWhereItRan() {
        let permissions = ChatPermissions(defaults: nil)
        let (a, b) = (FileAccess(folder: "/a", mode: .readOnly), FileAccess(folder: "/b", mode: .readOnly))
        for (access, provider) in [(a, "claude"), (b, "codex")] {
            permissions.set(access, in: "s")
            permissions.send(access, to: provider, isNew: false, for: "r")
            permissions.show(DirectTurnCoordinator.Active(requestID: "r", sessionID: "s", branchID: "main"))
        }
        #expect(permissions.ran(in: "s", by: "claude") == a && permissions.ran(in: "s", by: "codex") == b && permissions.access(in: "s") == b)
    }

    /// The CLI is gone, so words typed now have to wait for the next message.
    @Test func aQuestionGoesWithItsTurn() async throws {
        let (chat, sending) = try await waiting([Self.ask("a")])
        var left: Int?
        hub.onRequest["finish"] = { left = chat.asks.count }
        provider.finish(FakeRuntime.ended(["status": "failed", "code": "crashed"]))
        await sending.value
        #expect(left == 0 && provider.permissions.isEmpty)
    }

    @Test func stoppingSaysNo() async throws {
        let (chat, sending) = try await waiting([Self.ask("a")])
        await chat.stop()
        await sending.value
        #expect(provider.permissions == ["a false -"] && provider.interrupts == 1 && chat.asks.isEmpty)
    }

    @Test func aQuestionShowsOnlyInItsOwnChat() async throws {
        let (chat, sending) = try await waiting([Self.ask("a")])
        chat.startNewConversation()
        #expect(chat.asks.isEmpty && chat.status(of: "s-1") == .approval)
        await chat.select("s-1")
        #expect(chat.asks.count == 1)
        await chat.stop()
        await sending.value
        #expect(chat.status(of: "s-1") == nil)
    }

    /// Nothing can be allowed that the owner can't see, or in a chat without a folder.
    @Test(arguments: [true, false]) func anUnreadableQuestionIsRefused(hasFolder: Bool) async throws {
        let chat = try await connected()
        if hasFolder { chat.work(in: folder) }
        provider.scripts = [[Self.ask("a", title: hasFolder ? "" : "make test"), FakeRuntime.ended()]]
        await send("Hi", in: chat)
        #expect(provider.permissions == ["a false -"])
    }

    @Test func stepsSayWhatHappened() {
        func frame(_ id: String, _ kind: String, _ worked: Bool) -> [String: JSONValue] {
            ["step": "file", "call": .string(id), "kind": .string(kind), "worked": .bool(worked)]
        }
        // A command that needed no answer ends first.
        let steps = [ActivityStep.file(id: "a", kind: "command", worked: nil)].adding(frame("b", "command", true)).adding(frame("c", "read", true))
        #expect(steps == [.file(id: "a", kind: "command", worked: nil), .file(id: "b", kind: "command", worked: true), .file(id: "c", kind: "read", worked: true)])
        let ended = steps.adding(frame("a", "command", false))
        #expect(ended.map(ChatText.step) == ["Ran a command: didn't work", "Ran a command", "Read files"] && ended[0].isProblem)
        #expect(ChatText.step(.refused(kind: "command")) == "You didn't allow a command")
        #expect(ChatText.step(.refused(kind: "read")) == "You didn't allow it")
        #expect(ChatText.step(.refused(kind: "memory_write")) == "You didn't allow saving a memory")
        #expect(ChatText.step(.refused(kind: "set_schedule")) == "You didn't allow changing a schedule")
    }

    @Test func aChangeNobodyCanConfirmDoesNotCountAsFailed() {
        let unsure = ActivityStep.unconfirmed("memory_write")
        #expect(ChatText.step(unsure) == "Tried saving a memory. BT can't tell whether it worked" && unsure.isProblem)
        #expect(ChatText.activity([.compacted, unsure], isThinking: false) == "Worked on this · 2 steps, 1 not confirmed")
    }
}
