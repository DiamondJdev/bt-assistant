import Foundation
import Testing
@testable import BTKit

/// What Mac 11's Chat adds over `DirectChatModelTests`: the model picker, usage, and what the thread shows.
@MainActor
@Suite struct Mac11ChatTests {
    private let setup = DirectSetup()
    private let defaults = UserDefaults(suiteName: UUID().uuidString)!
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }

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

    // MARK: Selection

    @Test func explicitSelectionReachesAdapter() async throws {
        let chat = try await connected()
        let selected = ModelChoice(provider: "codex", model: "sonnet", effort: "low")
        chat.pick(selected)
        #expect(chat.choice == selected)
        var record: PendingTurn?
        provider.onStart = { record = setup.pending }
        await send("Hi", in: chat)
        let sent = try #require(record)
        #expect(sent.choice == selected)
        let body = try #require(provider.bodies.first)
        #expect(body["provider"] == "codex" && body["model"] == "sonnet" && body["effort"] == "low")
        // The chip says the same after the reply, in a new chat, and after a restart.
        #expect(chat.choice == selected)
        chat.startNewConversation()
        #expect(chat.choice == selected)
        #expect(try await connected().choice == selected)
    }

    /// BT used to list the CLI's own "default" as a model.
    @Test func aSavedDefaultBecomesTheModelItStoodFor() async throws {
        let old = ModelChoice(provider: "claude", model: "default", effort: "high")
        ModelSelection(provider: "claude", models: ["claude": old], favorites: ["claude/default"]).save(defaults)
        let chat = try await connected()
        #expect(chat.choice == ModelChoice(provider: "claude", model: "opus", effort: "high"))
        #expect(chat.favorites == ["claude/opus"] && ModelRow.rows(in: chat, tab: nil, query: "").map(\.model.id) == ["opus"])
        // Even when it's sent before the models are known.
        chat.runtimes = [:]
        #expect(chat.choice == old)
        await send("Hi", in: chat)
        #expect(provider.bodies.first?["model"] == "opus" && provider.bodies.first?["effort"] == "high")
    }

    @Test func aNewChatStartsOnTheDefaultModel() async throws {
        let chat = try await connected()
        #expect(chat.choice == ModelChoice(provider: "claude", model: "opus"))
        await send("Hi", in: chat)
        #expect(provider.bodies.first?["model"] == "opus" && provider.bodies.first?["effort"] == nil)
    }

    /// A pick made while BT answers is for the next message, so the end of this one must not undo it.
    @Test func aPickDuringAReplyIsForTheNextMessage() async throws {
        let chat = try await connected()
        provider.hold = true
        chat.draft = "Hi"
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        let next = ModelChoice(provider: "codex", model: "sonnet", effort: "high")
        chat.pick(next)
        provider.finish(FakeRuntime.ended())
        await sending.value
        #expect(provider.bodies[0]["provider"] == "claude" && chat.choice == next)
    }

    @Test func anotherModelKeepsTheEffortOnlyIfItHasIt() async throws {
        let chat = try await connected()
        chat.pick(ModelChoice(provider: "claude", model: "opus", effort: "max"))
        chat.pick(model: "sonnet", of: "claude")
        #expect(chat.choice == ModelChoice(provider: "claude", model: "sonnet"))
        chat.pick(ModelChoice(provider: "claude", model: "sonnet", effort: "high"))
        chat.pick(model: "opus", of: "claude")
        #expect(chat.choice == ModelChoice(provider: "claude", model: "opus", effort: "high"))
    }

    /// The runtime checks too, but only after Firefly has stored the message.
    @Test(arguments: [ModelChoice(provider: "claude", model: "gone"), ModelChoice(provider: "claude", model: "opus", effort: "gone")])
    func aModelThatIsGoneIsRefusedBeforeAnythingIsStored(choice: ModelChoice) async throws {
        let turns = try await setup.connected()
        await #expect(throws: DirectTurnCoordinator.Failure.self) { try await turns.choice(for: "claude", wanted: choice) }
        #expect(try await turns.choice(for: "claude", wanted: setup.claude) == setup.claude)
        #expect(hub.count("begin") == 0)
        // Once the list is known, the chip shows the model that would really be used.
        let chat = try await connected()
        chat.pick(choice)
        #expect(chat.choice == ModelChoice(provider: "claude", model: "opus"))
    }

    // MARK: Picker

    @Test func searchCoversEveryProvider() async throws {
        let chat = try await connected()
        #expect(ModelRow.rows(in: chat, tab: "codex", query: "").map(\.provider) == ["codex", "codex"])
        #expect(ModelRow.rows(in: chat, tab: nil, query: "").isEmpty)
        #expect(ModelRow.rows(in: chat, tab: "codex", query: " SONN").map(\.id) == ["claude/sonnet", "codex/sonnet"])
        #expect(ModelRow.rows(in: chat, tab: nil, query: "claude op").map(\.id) == ["claude/opus"])
        chat.toggleFavorite("codex/opus")
        #expect(ModelRow.rows(in: chat, tab: nil, query: "").map(\.id) == ["codex/opus"])
        #expect(try await connected().favorites == ["codex/opus"])
        chat.toggleFavorite("codex/opus")
        #expect(chat.favorites.isEmpty)
    }

    /// A list that couldn't be read is not an empty list.
    @Test func modelsThatCannotBeReadSayWhy() async throws {
        let chat = ChatModel(direct: try setup.coordinator())
        #expect(chat.models(of: "claude") == .loading)
        provider.ready = false
        await chat.loadLocalProviders()
        #expect(chat.models(of: "claude") == .unavailable("Claude is signed out."))
        #expect(chat.choice == nil)
    }

    /// The provider list has to stop offering a sign-in the provider just refused.
    @Test func aRejectedSignInRefreshesTheProviders() async throws {
        let chat = try await connected()
        provider.scripts = [[FakeRuntime.ended(["status": "failed", "code": "auth", "text": "", "native_ref": .null])]]
        provider.onStart = { [provider] in provider.signedOut = ["claude"] }
        provider.refreshes = []
        await send("Hi", in: chat)
        try await eventually { chat.runtimes["claude"]?.value?.status.signedIn == false }
        // Only the owner's refresh asks the CLIs again; it also forgets that the sign-in was refused.
        #expect(!provider.refreshes.contains(true))
        await chat.loadLocalProviders(refresh: true)
        #expect(provider.refreshes.suffix(2) == [true, true])
    }

    @Test func aRejectedSignInInAnotherConversationStillCounts() async throws {
        let chat = try await connected()
        provider.hold = true
        chat.draft = "Hi"
        let sending = Task { await chat.send() }
        try await eventually { provider.starts == 1 && chat.streamingText != nil }
        chat.startNewConversation()
        provider.signedOut = ["claude"]
        provider.finish(FakeRuntime.ended(["status": "failed", "code": "auth", "text": "", "native_ref": .null]))
        await sending.value
        try await eventually { chat.runtimes["claude"]?.value?.status.signedIn == false }
    }

    // MARK: Usage

    @Test func unknownUsageStaysUnknown() async throws {
        let chat = try await connected()
        #expect(chat.capabilities(of: "claude") == nil && chat.model(for: chat.choice)?.context == nil)
        provider.capabilities = Self.record(61)
        await chat.loadLocalProviders()
        #expect(chat.capabilities(of: "claude")?.session?.usedPercent == 61 && chat.capabilities(of: "claude")?.week == nil)
    }

    private static func record(_ percent: Double) -> ProviderCapabilities {
        ProviderCapabilities(host: "mac", profile: "mac-dev", provider: "claude", version: "1", models: nil, usage: [UsageReading(
            limitID: "claude", window: "five_hour", windowMinutes: 300, usedPercent: percent, resetsAt: nil, source: "session", checkedAt: Date()
        )])
    }

    /// Claude says how much is used only while it answers.
    @Test func aReplyBringsNewUsage() async throws {
        let chat = try await connected()
        provider.capabilities = Self.record(12)
        await send("Hi", in: chat)
        try await eventually { chat.capabilities(of: "claude")?.session?.usedPercent == 12 }
    }

    /// The server can say a model takes images after the picker has already been filled.
    @Test func aNewModelListRefreshesThePicker() async throws {
        let chat = try await connected()
        provider.capabilities = Self.record(12)
        hub.claudeModels = ["claude-new-1": ["images": .null, "summaries": true]]
        hub.goDown()
        hub.isUp = true
        try await eventually { chat.capabilities(of: "claude")?.session?.usedPercent == 12 }
    }

    @Test func aSlowAnswerCannotReplaceANewerOne() async throws {
        let runtime = SlowRuntime()
        let chat = ChatModel(direct: DirectTurnCoordinator(
            runtime: runtime, dispatcher: LocalToolDispatcher(modules: []),
            profile: try RuntimeProfile.resolve(bundleID: "com.diamondjdev.bt.dev", support: setup.root)
        ))
        let first = Task { await chat.loadLocalProviders() }
        try await eventually { runtime.waiting.count == 1 }
        let second = Task { await chat.loadLocalProviders() }
        try await eventually { runtime.waiting.count == 2 }
        runtime.waiting[1].resume(returning: Self.record(50))
        await second.value
        runtime.waiting[0].resume(returning: Self.record(20))
        await first.value
        #expect(chat.capabilities(of: "claude")?.session?.usedPercent == 50)
    }

    /// A reply finishing during a refresh loads what was known before it.
    @Test func aRefreshOvertakenByALoadStillShowsItsUsage() async throws {
        let runtime = SlowRuntime()
        let chat = ChatModel(direct: DirectTurnCoordinator(
            runtime: runtime, dispatcher: LocalToolDispatcher(modules: []),
            profile: try RuntimeProfile.resolve(bundleID: "com.diamondjdev.bt.dev", support: setup.root)
        ))
        let refresh = Task { await chat.loadLocalProviders(refresh: true) }
        try await eventually { runtime.waiting.count == 1 }
        let load = Task { await chat.loadLocalProviders() }
        try await eventually { runtime.waiting.count == 2 }
        runtime.waiting[1].resume(returning: Self.record(20))
        await load.value
        runtime.waiting[0].resume(returning: Self.record(50))
        try await eventually { runtime.waiting.count == 3 }
        runtime.waiting[2].resume(returning: Self.record(50))
        await refresh.value
        #expect(chat.capabilities(of: "claude")?.session?.usedPercent == 50)
    }

    // MARK: Turns

    @Test func tabSwitchDuringStream() async throws {
        let chat = try await connected()
        let store = AppStore(chat: chat, liveDataOnly: true)
        let router = Mac11Router(store: store)
        router.open(.chat())
        let selected = ModelChoice(provider: "claude", model: "sonnet", effort: "low")
        chat.pick(selected)
        provider.hold = true
        chat.draft = "Hi"
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        let original = try #require(chat.selectedSessionID)
        chat.draft = "Next"
        router.pickerOwnsDigits = true
        router.select(.calendar)
        #expect(!router.pickerOwnsDigits)
        router.open(.chat(sessionID: original))
        #expect(chat.selectedSessionID == original && chat.streamingText == "Hello")
        #expect(chat.draft == "Next" && chat.choice == selected)
        provider.finish(FakeRuntime.ended())
        await sending.value
        #expect(provider.starts == 1 && chat.turns.map(\.text) == ["Hi", "Hello!"])
        #expect(chat.selectedSessionID == original)
    }

    @Test func aPickedModelLeavesOneReceiptAfterReconnecting() async throws {
        let chat = try await connected()
        let selected = ModelChoice(provider: "claude", model: "sonnet", effort: "low")
        chat.pick(selected)
        hub.dropReplyTo = "finish"
        await send("Hi", in: chat)
        try await eventually { setup.pending == nil && !chat.isSending }
        #expect(provider.starts == 1 && hub.rows.count == 1 && hub.rows["turn-1"]?.state == "completed")
        #expect(setup.history.map(\.text) == ["Hi", "Hello!"] && chat.choice == selected)
    }

    @Test func aSpentLimitKeepsTheMessageAndOffersTheOther() async throws {
        let chat = try await connected()
        provider.scripts = [[FakeRuntime.ended(["status": "failed", "code": "usage_limit", "text": "", "native_ref": .null])]]
        await send("Hi", in: chat)
        #expect(chat.turns.map(\.text) == ["Hi"] && provider.starts == 1)
        #expect(chat.switchOffer == SwitchOffer(from: "claude", to: "codex", text: "Hi", problem: nil))
        await chat.acceptSwitch()
        #expect(provider.bodies.map { $0["provider"] } == ["claude", "codex"])
        #expect(chat.switchOffer == nil && chat.turns.last?.text == "Hello!" && chat.choice?.provider == "codex")
        // It was for this conversation; the owner's usual pick stands.
        chat.startNewConversation()
        #expect(chat.choice?.provider == "claude")
    }

    @Test func aSwitchThatCannotWorkSaysWhy() async throws {
        let chat = try await connected()
        provider.signedOut = ["codex"]
        provider.scripts = [[FakeRuntime.ended(["status": "failed", "code": "usage_limit", "text": "", "native_ref": .null])]]
        await send("Hi", in: chat)
        try await eventually { chat.switchOffer?.problem == "Codex · signed out" }
        await chat.acceptSwitch()
        #expect(provider.starts == 1)
        // Any other failure isn't about the provider's limit.
        provider.scripts = [[FakeRuntime.ended(["status": "failed", "code": "crashed", "text": "", "native_ref": .null])]]
        await send("Again", in: chat)
        #expect(chat.switchOffer == nil)
    }

    @Test func toolsShowWhileBTWorks() async throws {
        let chat = try await connected()
        provider.hold = true
        provider.scripts = [[RuntimeFrame(.toolRequest, id: "c1", body: ["turn": "t", "name": "calendar_list_events", "arguments": [:]])]]
        chat.draft = "Hi"
        let sending = Task { await chat.send() }
        try await eventually { chat.activity.map(ChatText.step) == ["Read your calendar"] }
        #expect(ChatText.activity("calendar_list_events") == "Read your calendar")
        #expect(LocalToolDispatcher.safeReads.union(LocalToolDispatcher.proposals).union(LocalToolDispatcher.saves).allSatisfy { ChatText.activity($0) != $0 })
        provider.finish(FakeRuntime.ended())
        await sending.value
        #expect(chat.activity.isEmpty)
    }

    @Test func aNewConversationIsListedWhileItRuns() async throws {
        let chat = try await connected()
        provider.hold = true
        chat.draft = "Hi"
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        try await eventually { chat.sessions.map(\.id) == ["s-1"] }
        provider.finish(FakeRuntime.ended())
        await sending.value
    }

    /// The bundled font has no bold of its own for `Text` to find.
    @Test func boldAndLinksAreMarked() {
        let runs = ChatBubble.markdown("a **b** [c](https://example.com)", size: 15).runs
        #expect(runs.filter { $0.font != nil }.count == 1 && runs.filter { $0.underlineStyle == .single }.count == 1)
    }

    nonisolated static let underscoreCases: [(String, String, [String])] = [
        ("def __init__(self):", "def __init__(self):", []),
        ("def __init__(self, x): return self.__y__", "def __init__(self, x): return self.__y__", []),
        ("if __name__ == \"__main__\":", "if __name__ == \"__main__\":", []),
        ("__x, __y = 1, 2", "__x, __y = 1, 2", []),
        ("__x = 1\ny = z__", "__x = 1\ny = z__", []),
        ("a__b ___ c", "a__b ___ c", []),
        ("\\_\\_init\\_\\_", "__init__", []),
        ("**__init__** and **b**", "__init__ and b", ["__init__", "b"]),
        ("__Note__ (__two words__)", "__Note__ (two words)", ["two words"]),
        ("__init__ is __very `__x__` important__.", "__init__ is very __x__ important.", ["very ", "__x__", " important"]),
        ("`__x__` `__two words__` `\\__x__`", "__x__ __two words__ \\__x__", []),
        ("``a ` __x__`` ```\n__y__\n``` it's a ` __z__", "a ` __x__ __y__ it's a ` __z__", []),
        ("___two words___ ___x___", "two words ___x___", ["two words"]),
        ("__use the ` key now__", "use the ` key now", ["use the ` key now"]),
        ("__`a b`__ __`__x__` is__", "a b __x__ is", ["a b", "__x__", " is"]),
        ("<input name=\"__x__\"> <!-- __x__ -->", "<input name=\"__x__\"> <!-- __x__ -->", []),
        ("__see https://e.com/__x__.py now__", "see https://e.com/__x__.py now", ["see ", "https://e.com/__x__.py", " now"]),
        ("__two words, __init__ too__", "two words, __init__ too", ["two words, __init__ too"]),
        ("f\"https://{__host__}/x\" ['https://e.com/',__x__]", "f\"https://{__host__}/x\" ['https://e.com/',__x__]", []),
        ("a@np.__array__.T A<B::__x__> f](__x__)", "a@np.__array__.T A<B::__x__> f](__x__)", []),
        ("é😀 __x__\r\n__y__", "é😀 __x__\n__y__", []),
        ("__x = `a`\ny = z__", "__x = a\ny = z__", []),
        ("__a*b*c__ __**x**__ __`y`__", "__abc__ __x__ __y__", ["x"]),
        ("**__init__ and `__x__` b**", "__init__ and __x__ b", ["__init__ and ", "__x__", " b"]),
        ("a\0 __x__", "a\u{FFFD} __x__", []),
        ("![alt __x__](https://e.com/a.png)", "alt __x__", []),
        ("self.__a = b; c = self.d__", "self.__a = b; c = self.d__", []),
        ("`__x__`**b**`__y__`", "__x__b__y__", ["b"]),
        ("private \u{E000} __x__", "private \u{E000} __x__", []),
    ]

    /// `__` is bold only around two or more words on one line, so names in unfenced code stay as written.
    @Test(arguments: underscoreCases)
    func doubleUnderscoresInNamesAreKept(source: String, shown: String, bold: [String]) {
        for styled in [BTMessageView.markdown(source), ChatBubble.markdown(source, size: 15)] {
            #expect(String(styled.characters) == shown)
            let strong = styled.runs.filter { $0.inlinePresentationIntent?.contains(.stronglyEmphasized) == true }
            #expect(strong.map { String(styled[$0.range].characters) } == bold)
        }
    }

    @Test(arguments: [
        ("[see __init__](https://example.com/__init__.py?a=__b__)", "see __init__", "https://example.com/__init__.py?a=__b__"),
        ("[__x__ `__y__` __two words__](https://e.com)", "__x__ __y__ two words", "https://e.com"),
        ("[`__x__`](https://e.com)", "__x__", "https://e.com"),
        ("[`` __x__ `` and `__y__`](https://e.com)", "__x__ and __y__", "https://e.com"),
        ("<https://example.com/__init__.py?a=__b__>", "https://example.com/__init__.py?a=__b__", "https://example.com/__init__.py?a=__b__"),
        ("https://example.com/__init__.py", "https://example.com/__init__.py", "https://example.com/__init__.py"),
        ("Https://e.com/__init__.py", "Https://e.com/__init__.py", "Https://e.com/__init__.py"),
        ("[x](https://my__bucket.example.com/a)", "x", "https://my__bucket.example.com/a"),
        ("__[two words](https://e.com/__init__.py)__", "two words", "https://e.com/__init__.py"),
        ("a__b@example.com", "a__b@example.com", "mailto:a__b@example.com"),
        ("<a__b@example.com>", "a__b@example.com", "mailto:a__b@example.com"),
    ])
    func linksKeepDoubleUnderscores(source: String, shown: String, address: String) {
        let styled = ChatBubble.markdown(source, size: 15)
        #expect(String(styled.characters) == shown)
        #expect(styled.runs.map { $0.link?.absoluteString } == [address])
        #expect(styled.runs.allSatisfy { $0.underlineStyle == .single })
    }

    /// Fenced code keeps its characters and line breaks; the fences and language tag go.
    @Test(arguments: [
        ("a\n```python\ndef __init__(self):\n    x = \"**y**\"\n\n    z\n```\n**b**", "a\ndef __init__(self):\n    x = \"**y**\"\n\n    z\nb"),
        ("```\r\na\r\nb\r\n```", "a\nb"),
        ("~~~\n```\n~~~", "```"),
        ("````md\n```\nx\n```\n````", "```\nx\n```"),
        ("1. Run:\n   ```sh\n   ls\n     -l\n   ```", "1. Run:\nls\n  -l"),
        ("Use ```x``` here", "Use x here"),
        ("```x``` first\n**b**", "x first\nb"),
        // After a list marker, in a quote, and with a fence line inside the code.
        ("- ```sh\n  ls\n  ```\n**b**", "- \nls\nb"),
        ("> ```python\n> a = 1\n>\n>   b\n> ```\n**c**", "a = 1\n\n  b\nc"),
        ("```python\ndef f():\n    ```\n    __x__\n```\n**b**", "def f():\n    ```\n    __x__\nb"),
        // Code on the fence line, with nothing below it.
        ("```ls -la\n```", "ls -la"),
        // Still streaming.
        ("a\n```pyth", "a"),
        ("a\n```python\n", "a"),
        ("a\n```python\ndef __init__(self):\n    x", "a\ndef __init__(self):\n    x"),
        ("a\n```\nx\n``", "a\nx\n``"),
    ])
    func fencedCodeIsKeptAsWritten(source: String, shown: String) {
        #expect(String(BTMessageView.markdown(source).characters) == shown)
        #expect(String(ChatBubble.markdown(source, size: 15).characters) == shown)
    }

    /// Otherwise a reply that opens with code starts as an empty bubble.
    @Test(arguments: [("", false), ("```", false), ("```python\n", false), ("```python\nx", true), ("Hi", true)])
    func aStreamingBubbleWaitsForSomethingToShow(text: String, shows: Bool) {
        #expect(ChatText.hasSomethingToShow(text) == shows)
    }

    @Test func markdownAroundAFenceStillWorks() {
        let styled = ChatBubble.markdown("**a** `c`\n```\n**x**\ny\n```\n**b** [d](https://example.com)", size: 15)
        func text(where matches: (AttributedString.Runs.Run) -> Bool) -> [String] {
            styled.runs.filter(matches).map { String(styled[$0.range].characters) }
        }
        #expect(text { $0.inlinePresentationIntent == .code } == ["c", "**x**\ny"])
        #expect(text { $0.inlinePresentationIntent == .stronglyEmphasized && $0.font != nil } == ["a", "b"])
        #expect(text { $0.underlineStyle == .single } == ["d"])
    }

    /// The connection dropped mid-send, so the bubble can't claim the message arrived.
    @Test func anUnsureMessageSaysSo() async throws {
        let chat = try await connected()
        hub.dropReplyTo = "begin"
        hub.isUp = false
        await send("Hi", in: chat)
        let turn = try #require(chat.turns.first)
        #expect(chat.deliveryNote(turn.id) == "Checking whether this arrived…")
        hub.isUp = true
        try await eventually { chat.selectedSessionID == "s-1" && setup.pending == nil }
        #expect(chat.turns.allSatisfy { chat.deliveryNote($0.id) == nil })
    }

    // MARK: Thread

    @Test func timesShowOnlyAfterAHalfHourGap() throws {
        var calendar = Calendar.bt
        calendar.timeZone = TimeZone(identifier: "America/Chicago")!
        let now = try #require(calendar.date(from: DateComponents(year: 2026, month: 12, day: 22, hour: 15)))
        func turn(_ minutesAgo: Double) -> ChatTurn {
            ChatTurn(id: "\(minutesAgo)", ts: now.timeIntervalSince1970 - minutesAgo * 60, role: "user", text: "", compute: nil)
        }
        let turns = [turn(60 * 24 * 20), turn(60 * 24), turn(60 * 24 - 29), turn(60)]
        let labels = turns.indices.map { ChatText.timeLabel(before: $0, in: turns, now: now, calendar: calendar) }
        #expect(labels == [nil, "Mon 3:00 PM", nil, "2:00 PM"])
        #expect(ChatText.time(Date(timeIntervalSince1970: turns[0].ts), now: now, calendar: calendar) == "Dec 2 3:00 PM")
    }
}

/// Answers about Claude only when the test says so.
@MainActor
private final class SlowRuntime: DirectRuntime {
    var waiting: [CheckedContinuation<ProviderCapabilities, Never>] = []

    func report(on provider: String, refresh: Bool) async throws -> RuntimeReport {
        let record = provider == "claude" ? await withCheckedContinuation { waiting.append($0) } : nil
        return RuntimeReport(status: ProviderStatus(
            key: provider, installed: true, version: "1", signedIn: true, accountLabel: nil, status: "ready", resetAt: nil, message: nil
        ), models: nil, capabilities: record)
    }

    func fit(_ body: [String: JSONValue]) async throws -> RuntimeFit { RuntimeFit(fits: true, needed: 1, window: 2) }
    func compact(_ body: [String: JSONValue]) async throws -> [String: JSONValue] { [:] }

    func run(id: String, body: [String: JSONValue]) async throws -> AsyncThrowingStream<RuntimeFrame, any Error> { throw CancellationError() }
    func interrupt(id: String) async {}
    func answerTool(id: String, ok: Bool, content: String) async {}
    func answerPermission(id: String, allow: Bool, reason: String?, always: Bool) async {}
}

@MainActor
@Suite struct ArrivingReplyTests {
    @Test(arguments: [
        ("One line", ["One line"]),
        ("a\n\nb", ["a", "\nb"]),
        ("a\nb\n\n\nc\n\nd", ["a\nb", "\n\nc", "\nd"]),
        ("a\n\n", ["a", "\n"]),
        ("\n\na", ["\n\na"]),
        ("", [""]),
    ])
    func aReplyIsCutAtItsEmptyLines(text: String, pieces: [String]) {
        let cut = MarkdownPart.paragraphs(text).map(\.text)
        #expect(cut == pieces && cut.joined(separator: "\n") == text)
    }

    @Test func codeKeepsItsEmptyLines() {
        let parts = MarkdownPart.paragraphs("a\n```\nb\n\nc\n```\n\nd")
        #expect(parts.map(\.text) == ["a", "b\n\nc", "\nd"] && parts.map(\.isCode) == [false, true, false])
    }
}
