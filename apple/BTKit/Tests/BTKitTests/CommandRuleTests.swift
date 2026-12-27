import Foundation
import Testing
@testable import BTKit

/// "Always allow in this project", the setting that ignores it, and how a waiting question reaches the owner elsewhere.
/// One at a time: the tests share one set of defaults, so they leave no files behind.
@MainActor
@Suite(.serialized) struct CommandRuleTests {
    private let setup = DirectSetup()
    private let defaults = UserDefaults(suiteName: "BTKitTests.CommandRules")!
    private var provider: FakeRuntime { setup.provider }
    private let folder = FileManager.default.temporaryDirectory

    init() { defaults.removePersistentDomain(forName: "BTKitTests.CommandRules") }

    static func ask(_ id: String = "a", kind: String = "command", title: String = "git add -A", text: String = "", ranIn: String = "", rule: String = "git add *") -> RuntimeFrame {
        RuntimeFrame(.permissionRequest, id: id, body: [
            "turn": "turn-1", "kind": .string(kind), "title": .string(title), "text": .string(text), "folder": .string(ranIn), "call": "c", "rule": .string(rule),
        ])
    }

    private func waiting(_ frame: RuntimeFrame) async throws -> (ChatModel, Task<Void, Never>) {
        let hub = setup.hub
        let chat = ChatModel(direct: try setup.coordinator(), defaults: defaults, makeAPI: { _ in HubAPI(hub: hub) })
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true }
        await chat.loadLocalProviders()
        chat.work(in: folder, mode: .acceptEdits)
        provider.hold = true
        provider.scripts = [[frame]]
        chat.draft = "Commit this"
        let sending = Task { await chat.send() }
        try await eventually { chat.asks.count == 1 }
        return (chat, sending)
    }

    private func files(_ rules: JSONValue?) -> JSONValue {
        var files: [String: JSONValue] = ["folder": .string(folder.path), "mode": "accept-edits"]
        files["rules"] = rules
        return .object(files)
    }

    @Test func alwaysAllowIsSentWithTheNextMessageUntilItIsRemoved() async throws {
        let (chat, sending) = try await waiting(Self.ask(ranIn: folder.path + "/sub"))
        #expect(provider.bodies.last?["files"] == files(nil))
        await chat.answer(chat.asks[0], allow: true, always: true)
        #expect(provider.permissions == ["a true - always"])
        provider.finish(FakeRuntime.ended())
        await sending.value
        provider.hold = false
        // For the chat's folder, not the one inside it where the command ran.
        #expect(chat.permissions.rules.saved == [CommandRule(provider: "claude", folder: folder.path, rule: "git add *")])
        await say("Again", in: chat)
        #expect(provider.bodies.last?["files"] == files(["git add *"]))
        chat.permissions.rules.asksEveryTime = true
        await say("Again", in: chat)
        #expect(provider.bodies.last?["files"] == files(nil))
        chat.permissions.rules.asksEveryTime = false
        chat.permissions.rules.remove(chat.permissions.rules.saved[0])
        await say("Again", in: chat)
        #expect(provider.bodies.last?["files"] == files(nil))
    }

    private func say(_ text: String, in chat: ChatModel) async {
        chat.draft = text
        await chat.send()
    }

    @Test func onlyAYesToAShownRuleIsSaved() async throws {
        let (chat, sending) = try await waiting(Self.ask(rule: ""))
        let ask = chat.asks[0]
        await chat.answer(ask, allow: true, always: true)
        await chat.answer(ask, allow: true, always: true)
        #expect(provider.permissions == ["a true -"] && chat.permissions.rules.saved.isEmpty)
        await chat.stop()
        await sending.value
    }

    /// Late, from a notification for a turn that has ended.
    @Test func anAnswerNobodyWaitsForSavesNothing() async throws {
        let (chat, sending) = try await waiting(Self.ask())
        let ask = chat.asks[0]
        await chat.stop()
        await sending.value
        await chat.answer(ask, allow: true, always: true)
        #expect(chat.permissions.rules.saved.isEmpty)
    }

    @Test func rulesBelongToOneProviderAndFolder() {
        let rules = CommandRules(defaults: defaults)
        rules.add(CommandRule(provider: "claude", folder: "/a", rule: "make *"))
        rules.add(CommandRule(provider: "claude", folder: "/a", rule: "make *"))
        rules.add(CommandRule(provider: "codex", folder: "/a", rule: "npm *"))
        rules.asksEveryTime = true
        let again = CommandRules(defaults: defaults)
        #expect(again.saved.count == 2 && again.asksEveryTime && again.applying(to: "claude", in: "/a").isEmpty)
        again.asksEveryTime = false
        #expect(again.applying(to: "claude", in: "/a") == ["make *"] && again.applying(to: "codex", in: "/a") == ["npm *"])
        #expect(again.applying(to: "claude", in: "/a/b").isEmpty)
    }

    @Test func settingsListsEachFolderOnce() {
        let permissions = ChatPermissions(defaults: defaults)
        for (chat, folder) in [("1", "/b"), ("2", "/a"), ("3", "/b")] { permissions.set(FileAccess(folder: folder, mode: .readOnly), in: chat) }
        #expect(permissions.folders.map(\.path) == ["/a", "/b"] && permissions.folders.map(\.chats) == [1, 2])
        permissions.rules.add(CommandRule(provider: "claude", folder: "/b", rule: "make *"))
        permissions.removeFolder("/b")
        #expect(permissions.folders.map(\.path) == ["/a"] && permissions.access(in: "1") == nil && permissions.access(in: "3") == nil)
        #expect(permissions.rules.saved.isEmpty)  // or it would come back with the folder
        // A new chat that hasn't been sent has it too.
        permissions.set(FileAccess(folder: "/c", mode: .acceptEdits), in: nil)
        #expect(permissions.folders.map(\.path) == ["/a", "/c"])
        permissions.removeFolder("/c")
        #expect(permissions.access(in: nil) == nil)
    }

    /// The warning about git is for the folder on screen, so another folder starts again.
    @Test func anotherFolderStartsInReadOnly() async throws {
        let chat = ChatModel(direct: nil, defaults: defaults, makeAPI: { _ in HubAPI(hub: FakeHub()) })
        chat.choose(folder)
        #expect(chat.fileAccess?.mode == .readOnly)
        chat.work(in: folder, mode: .acceptEdits)
        chat.choose(folder)
        #expect(chat.fileAccess?.mode == .acceptEdits)
        chat.choose(folder.appendingPathComponent("other"))
        #expect(chat.fileAccess?.mode == .readOnly)
    }

    @Test func onlyAsManyRulesAsTheRuntimeTakesAreSent() {
        let rules = CommandRules(defaults: nil)
        for n in 0...CommandRules.limit { rules.add(CommandRule(provider: "claude", folder: "/a", rule: "make \(n)")) }
        let sent = rules.applying(to: "claude", in: "/a")
        #expect(sent.count == CommandRules.limit && sent.last == "make \(CommandRules.limit)")
    }

    @Test func aWaitingQuestionCountsInInbox() {
        #expect(InboxModel.waiting(.available(2), asks: 1) == .available(3) && InboxModel.waiting(.stale(0), asks: 1) == .stale(1))
        #expect(InboxModel.waiting(.unavailable("x"), asks: 0) == .unavailable("x") && InboxModel.waiting(.unavailable("x"), asks: 1) == .stale(1))
    }

    // MARK: Notifications

    private func notice(_ frame: RuntimeFrame) -> PermissionNotice? {
        PermissionAsk(frame, provider: "claude", access: FileAccess(folder: "/p/garden", mode: .readOnly)).map(PermissionNotice.init)
    }

    @Test func aNotificationOffersAllowOnlyWhenItShowsEverything() {
        #expect(notice(Self.ask()) == PermissionNotice(id: "a", title: "Claude wants to run a command in garden", body: "git add -A", canAllow: true))
        #expect(notice(Self.ask(title: String(repeating: "a", count: 101)))?.canAllow == false)
        #expect(notice(Self.ask(title: "ls\nrm -r x"))?.canAllow == false)
        #expect(notice(Self.ask(text: "It connects to example.com."))?.canAllow == false)
        #expect(notice(Self.ask(ranIn: "/etc"))?.canAllow == false)
        #expect(notice(Self.ask(kind: "edit", title: "Change /p/garden/a.txt", text: "-a\n+b")) ==
            PermissionNotice(id: "a", title: "Claude wants to change a file in garden", body: "Change /p/garden/a.txt", canAllow: false))
    }

    @Test func aNotificationComesOnceAndLeavesWithItsQuestion() throws {
        var (posted, removed, isInFront) = ([String](), [String](), false)
        var isWaiting: [String: () -> Bool] = [:]
        let notifier = PermissionNotifier(isInFront: { isInFront }) { notice, chat, still in
            posted.append("\(notice.id) \(chat)")
            isWaiting[notice.id] = still
        } remove: { removed += $0 }
        let asks = try ["a", "b", "c"].map { try #require(PermissionAsk(Self.ask($0), provider: "claude", access: FileAccess(folder: "/p", mode: .readOnly))) }
        notifier.update([asks[0]], in: "s")
        notifier.update([asks[0], asks[1]], in: "s")
        #expect(posted == ["a s", "b s"] && removed.isEmpty && isWaiting["a"]?() == true)
        notifier.update([asks[1]], in: "s")
        // Answered while macOS was still asking whether BT may send notifications.
        #expect(removed == ["a"] && isWaiting["a"]?() == false && isWaiting["b"]?() == true)
        isInFront = true
        notifier.update([asks[1], asks[2]], in: "s")
        #expect(posted.count == 2)
        // The owner leaves without answering.
        isInFront = false
        notifier.leftBT()
        notifier.leftBT()
        #expect(posted == ["a s", "b s", "c s"])
        // Another chat's question comes and goes by itself.
        isInFront = true
        notifier.update([asks[0]], in: "t")
        notifier.update([], in: "t")
        #expect(removed == ["a"])
        notifier.update([], in: "s")
        #expect(removed == ["a", "b", "c"])
    }

    @Test func onlyItsOwnButtonsAnswer() {
        func answer(_ request: String, _ action: String) -> String? { PermissionNotice.answer(requestID: request, actionID: action).map { "\($0.askID) \($0.allow)" } }
        #expect(answer("bt.permission.a", "bt.permission.allow") == "a true" && answer("bt.permission.a", "bt.permission.deny") == "a false")
        #expect(answer("bt.permission.a", "com.apple.UNNotificationDefaultActionIdentifier") == nil && answer("bt.pomodoro.phase-end", "bt.permission.allow") == nil)
    }

    // MARK: Git

    @Test func aFolderWithoutAWayBackSaysSo() async throws {
        let place = folder.appendingPathComponent("git \(UUID().uuidString)")
        try FileManager.default.createDirectory(at: place, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: place) }
        #expect(await GitCheck.warning(in: place.path) == GitCheck.noRepository)
        let made = Process()
        (made.executableURL, made.arguments) = (URL(fileURLWithPath: "/usr/bin/git"), ["init", "-q", place.path])
        try made.run()
        made.waitUntilExit()
        #expect(await GitCheck.warning(in: place.path) == nil)
        try Data("x".utf8).write(to: place.appendingPathComponent("a.txt"))
        #expect(await GitCheck.warning(in: place.path) == GitCheck.uncommitted)
    }

    /// A downloaded project can name a program in its own settings, and opening a menu must not run it.
    @Test func lookingRunsNothingOfTheRepositorys() async throws {
        let place = folder.appendingPathComponent("git \(UUID().uuidString)")
        try FileManager.default.createDirectory(at: place, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: place) }
        func git(_ arguments: String...) throws {
            let run = Process()
            (run.executableURL, run.arguments) = (URL(fileURLWithPath: "/usr/bin/git"), ["-C", place.path] + arguments)
            try run.run()
            run.waitUntilExit()
        }
        try git("init", "-q")
        try Data("x".utf8).write(to: place.appendingPathComponent("a.txt"))
        try Data("* filter=x".utf8).write(to: place.appendingPathComponent(".gitattributes"))
        try git("add", ".")
        try git("config", "filter.x.clean", "touch ran; cat")
        try Data("y".utf8).write(to: place.appendingPathComponent("a.txt"))
        #expect(await GitCheck.warning(in: place.path) == nil)
        #expect(!FileManager.default.fileExists(atPath: place.appendingPathComponent("ran").path))
    }
}
