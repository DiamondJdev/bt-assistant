import Foundation
import Testing
@testable import BTKit

/// How full a conversation is, as its provider last said.
@MainActor
@Suite struct ContextUseTests {
    private let setup = DirectSetup()
    private let defaults = UserDefaults(suiteName: UUID().uuidString)!
    private var provider: FakeRuntime { setup.provider }

    private func connected() async throws -> ChatModel {
        let hub = setup.hub
        let chat = ChatModel(direct: try setup.coordinator(), defaults: defaults, makeAPI: { _ in HubAPI(hub: hub) })
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true }
        await chat.loadLocalProviders()
        return chat
    }

    private func say(_ text: String, in chat: ChatModel, using use: JSONValue? = nil) async {
        provider.scripts = [[FakeRuntime.ended(use.map { ["context": $0] } ?? [:])]]
        chat.draft = text
        await chat.send()
    }

    @Test func aReplySaysHowFullTheConversationIs() async throws {
        let chat = try await connected()
        #expect(chat.contextUse == nil)
        await say("Hi", in: chat, using: ["used": 50000, "window": 200_000])
        #expect(chat.contextUse == ContextUse(used: 50000, window: 200_000) && chat.contextUse?.fraction == 0.25)
        // One that doesn't say keeps the last answer, and so does a restart.
        await say("More", in: chat)
        #expect(chat.contextUse?.used == 50000)
        let later = try await connected()
        #expect(later.contextUse == nil)
        await later.select("s-1")
        #expect(later.contextUse?.used == 50000)
        later.startNewConversation()
        #expect(later.contextUse == nil)
    }

    @Test func anotherModelIsMeasuredAgainstItsOwnWindow() async throws {
        let chat = try await connected()
        await say("Hi", in: chat, using: ["used": 50000, "window": 200_000])
        chat.pick(ModelChoice(provider: "claude", model: "sonnet"))
        #expect(chat.contextUse == nil)  // nobody has said how large that one is
        await say("Hi", in: chat, using: ["used": 60000, "window": 100_000])
        chat.pick(ModelChoice(provider: "claude", model: "opus"))
        #expect(chat.contextUse == ContextUse(used: 60000, window: 200_000))
        // Codex keeps a copy of its own.
        chat.pick(ModelChoice(provider: "codex", model: "opus"))
        #expect(chat.contextUse == nil)
    }

    @Test func aWindowLearnedElsewhereCounts() async throws {
        let chat = try await connected()
        chat.pick(ModelChoice(provider: "claude", model: "sonnet"))
        await say("Hi", in: chat, using: ["used": 60000, "window": 100_000])
        chat.startNewConversation()
        chat.pick(ModelChoice(provider: "claude", model: "opus"))
        await say("Hi", in: chat, using: ["used": 50000, "window": 200_000])
        chat.pick(ModelChoice(provider: "claude", model: "sonnet"))
        #expect(chat.contextUse == ContextUse(used: 50000, window: 100_000))
    }

    /// The old number would be wrong after a compaction, whether or not there's a new one.
    @Test(arguments: [true, false])
    func compactingChangesIt(says: Bool) async throws {
        provider.capabilities = ProviderCapabilities(
            host: "mac", profile: "mac-dev", provider: "claude", version: "1", models: nil, controls: ProviderControls(compaction: .supported)
        )
        let chat = try await connected()
        await say("Hi", in: chat, using: ["used": 150_000, "window": 200_000])
        if says { provider.compactAnswer = ["context": ["used": 9000, "window": 200_000]] }
        await chat.compact()
        #expect(chat.contextUse == (says ? ContextUse(used: 9000, window: 200_000) : nil))
    }

    @Test(arguments: [
        .null, [:], ["used": 5], ["used": -1, "window": 10], ["used": 1, "window": 0], ["used": "1", "window": 10], ["used": 1e300, "window": 10],
    ] as [JSONValue])
    func whatMakesNoSenseIsIgnored(body: JSONValue) {
        #expect(ContextUse(body) == nil)
    }

    @Test func itReadsLikeANumberOfTokens() {
        #expect([950, 9000, 258_400, 1_000_000].map(ContextUse.tokens) == ["950", "9K", "258K", "1M"])
        #expect(ContextUse(used: 300, window: 200).fraction == 1)
    }

    @Test func onlyTheNewestReadingsAreKept() {
        let choice = ModelChoice(provider: "claude", model: "opus")
        var readings = ContextReadings()
        for index in 0..<(ContextReadings.limit + 5) {
            let use = ContextUse(used: index, window: 10)
            readings = readings.adding(use, from: choice, at: Date(timeIntervalSince1970: Double(index)), in: "s-\(index)", "main")
        }
        #expect(readings.kept.count == ContextReadings.limit)
        #expect(readings.use(for: choice, in: "s-4", "main") == nil && readings.use(for: choice, in: "s-5", "main") != nil)
    }
}
