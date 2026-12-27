import Foundation
import Testing
@testable import BTKit

@MainActor
struct BTLiveTests {
    static let thursday = BTScreenTests.thursday

    @Test func turnsBecomeMessagesWithStreamingReplyLast() {
        let turns = [
            ChatTurn(id: "a", ts: 10, role: "user", text: "Hi", compute: nil),
            ChatTurn(id: "b", ts: 20, role: "bt", text: "Hello", compute: "openai"),
        ]
        let messages = BTLive.messages(turns: turns, streaming: "Wor", now: Self.thursday)
        #expect(messages.map(\.role) == [.user, .bt, .bt])
        #expect(messages.map(\.text) == ["Hi", "Hello", "Wor"])
        #expect(messages[0].time == Date(timeIntervalSince1970: 10))
        #expect(messages[1].provider == "OpenAI")
        #expect(messages[2].provider == nil)
        #expect(messages[2].time == Self.thursday)
    }

    @Test func providerNamesTheModelThatAnswered() {
        #expect(BTLive.providerName("openai") == "OpenAI")
        #expect(BTLive.providerName("ollama") == "Ollama")
        #expect(BTLive.providerName("claude") == "Claude")
        #expect(BTLive.providerName(nil) == nil)
    }

    @Test func serverMemoriesBecomeTaggedMemories() {
        let server = [ServerMemory(name: "lab-room", description: "The CHEM lab is in room 210", type: "user", updated: "2026-10-21T18:05:00Z")]
        let memory = BTLive.memories(server)[0]
        #expect(memory.id == "lab-room")
        #expect(memory.text == "The CHEM lab is in room 210")
        #expect(memory.tag == "USER")
        #expect(memory.createdAt == Date(timeIntervalSince1970: 1_792_605_900))
    }

    @Test func emptyStreamShowsEllipsisAndNoStreamAddsNothing() {
        #expect(BTLive.messages(turns: [], streaming: "", now: Self.thursday).map(\.text) == ["…"])
        #expect(BTLive.messages(turns: [], streaming: nil, now: Self.thursday).isEmpty)
    }

    @Test func storeIsLiveOnlyWithAValidServerAddress() {
        let chat = ChatModel(makeAPI: { _ in EmptyChatAPI() })
        let store = AppStore(clock: { Self.thursday }, chat: chat)
        #expect(!store.btIsLive)
        chat.serverAddress = "not a url"
        #expect(!store.btIsLive)
        chat.serverAddress = "https://bt.example.ts.net"
        #expect(store.btIsLive)
        #expect(!AppStore(clock: { Self.thursday }).btIsLive)
    }

    @Test(arguments: [
        (nil, "NEW"),
        (-20 * 60.0, "NOW"),
        (-3 * 3600.0, "3H"),
        (-2 * 86400.0, "TUE"),
        (-6 * 86400.0, "FRI"),
        // A weekday alone would read as last week's.
        (-7 * 86400.0, "OCT 15"),
        (-21 * 86400.0, "OCT 1"),
    ] as [(Double?, String)])
    func ageLabel(offset: Double?, expected: String) {
        let date = offset.map { Self.thursday.addingTimeInterval($0) }
        #expect(BTFormat.age(date, now: Self.thursday, calendar: .bt) == expected)
    }
    // MARK: Provider switching

    private static let utc: Calendar = {
        var c = Calendar.bt
        c.timeZone = TimeZone(identifier: "UTC")!
        return c
    }()

    @Test func codexHasAName() {
        #expect(BTLive.providerName("codex") == "Codex")
    }

    @Test func switchLabelNamesTheFallback() {
        #expect(BTLive.switchLabel(provider: "codex", fallbackFrom: nil) == "Codex")
        #expect(BTLive.switchLabel(provider: "codex", fallbackFrom: "claude") == "Codex (fell back from Claude)")
    }

    @Test func fallbackNoticeExplainsWhoAnswered() {
        let now = Date(timeIntervalSince1970: 1_796_313_600) // 2026-12-03 16:00 UTC
        let reset = now.addingTimeInterval(600)
        #expect(BTLive.fallbackNotice(from: "claude", to: "codex", kind: "usage_limit", resetAt: reset, now: now, calendar: Self.utc)
            == "Claude's usage limit was reached, so Codex answered. Try Claude again at 4:10 PM.")
        #expect(BTLive.fallbackNotice(from: "claude", to: "codex", kind: "usage_limit", resetAt: nil, now: now, calendar: Self.utc)
            == "Claude's usage limit was reached, so Codex answered.")
        #expect(BTLive.fallbackNotice(from: "claude", to: "codex", kind: "auth", resetAt: nil, now: now, calendar: Self.utc)
            == "Claude is signed out, so Codex answered.")
        #expect(BTLive.fallbackNotice(from: "codex", to: "claude", kind: "crashed", resetAt: nil, now: now, calendar: Self.utc)
            == "Codex failed, so Claude answered.")
    }

    @Test func optionLabelShowsWhyAProviderCannotBePicked() {
        let now = Date(timeIntervalSince1970: 1_796_313_600)
        func status(_ s: String, signedIn: Bool = true, reset: Date? = nil) -> ProviderStatus {
            ProviderStatus(key: "codex", installed: true, version: nil, signedIn: signedIn, accountLabel: nil, status: s, resetAt: reset, message: nil)
        }
        #expect(BTLive.optionLabel(status("ready"), now: now, calendar: Self.utc) == "Codex")
        #expect(BTLive.optionLabel(status("limited", reset: now.addingTimeInterval(600)), now: now, calendar: Self.utc)
            == "Codex · limited until 4:10 PM")
        #expect(BTLive.optionLabel(status("error", signedIn: false), now: now, calendar: Self.utc) == "Codex · signed out")
    }

    @Test(arguments: [
        ("claude", "Claude is signed out on this Mac. Run `claude auth login` in Terminal."),
        ("codex", "Codex is signed out on this Mac. Sign in from BT's settings."),
    ])
    func aSignedOutTurnWithoutAMessageSaysWhereToSignIn(provider: String, shown: String) {
        let outcome = DirectTurnCoordinator.Outcome(
            sessionID: "s1", branchID: "main", status: "failed", text: "", code: "auth", message: nil, resetAt: nil, revision: nil)
        #expect(BTLive.directFailure(outcome, provider: provider, now: .now, calendar: Self.utc) == shown)
    }
}

private struct EmptyChatAPI: ChatAPI {
    func sessions(matching query: String, limit: Int) async throws -> [ChatSessionSummary] { [] }
    func history(sessionID: String, branchID: String?, limit: Int) async throws -> [ChatTurn] { [] }
    func memories() async throws -> [ServerMemory] { [] }
    func requests() async throws -> [ServerRequest] { [] }
    func answer(requestID: String, decision: String, feedback: String?) async throws {}

}
