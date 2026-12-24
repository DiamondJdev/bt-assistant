import Foundation
import SwiftUI
import Testing
@testable import BTKit

/// Finding a chat by its words, and reading further back in one.
@MainActor
@Suite struct ChatSearchTests {
    private let server = SearchServer()

    private func connected() async throws -> ChatModel {
        let server = server
        let chat = ChatModel(makeAPI: { _ in SearchAPI(server: server) })
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.hasLoadedSessions }
        return chat
    }

    @Test func addressesCarryTheSearchAndTheLimit() throws {
        let endpoints = try #require(ChatEndpoints(serverAddress: "http://127.0.0.1:8081"))
        #expect(endpoints.sessionsURL(matching: "c++ & 50%", limit: 50).absoluteString == "http://127.0.0.1:8081/sessions?limit=50&q=c%2B%2B%20%26%2050%25")
        #expect(endpoints.sessionsURL(limit: 100).absoluteString == "http://127.0.0.1:8081/sessions?limit=100")
        #expect(endpoints.historyURL(sessionID: "a", limit: 400).absoluteString == "http://127.0.0.1:8081/history?session_id=a&limit=400")
    }

    @Test func aFoundChatNamesItsMessage() throws {
        let json = #"[{"id":"a","label":"Trip","updated_at":2,"provider":null,"fallback_from":null,"match":{"turn_id":"t","text":"…zebra…","from_end":4}}]"#
        let found = try ChatJSON.decoder.decode([ChatSessionSummary].self, from: Data(json.utf8))
        #expect(found.first?.match == ChatMatch(turnID: "t", text: "…zebra…", fromEnd: 4))
    }

    @Test func theListGrowsAPageAtATime() async throws {
        server.chats = 120
        let chat = try await connected()
        #expect(chat.sessions.count == 50 && chat.hasMoreChats)
        await chat.loadMoreChats()
        #expect(chat.sessions.count == 100 && chat.hasMoreChats)
        await chat.loadSessions()  // as after every reply
        #expect(chat.sessions.count == 100)
        await chat.loadMoreChats()
        #expect(chat.sessions.count == 120 && !chat.hasMoreChats)
        await chat.loadMoreChats()
        #expect(chat.chatLimit == 150)
    }

    @Test func aPageThatFailsCanBeAskedForAgain() async throws {
        server.chats = 120
        let chat = try await connected()
        server.isDown = true
        await chat.loadMoreChats()
        #expect(chat.sessions.count == 50 && chat.hasMoreChats)
        server.isDown = false
        await chat.loadMoreChats()
        #expect(chat.sessions.count == 100)
    }

    @Test func searchAsksTheServerAndFallsBackToLoadedTitles() async throws {
        server.chats = 120
        let chat = try await connected()
        let found = await chat.search("chat 7", limit: 50)
        #expect(found?.chats.map(\.id) == ["old"] && found?.problem == nil && found?.hasMore == false)
        server.isDown = true
        let offline = await chat.search("chat 7", limit: 50)
        #expect(offline?.chats.map(\.id) == ["s-7"] && offline?.problem != nil)
    }

    @Test func aFoundMessageOpensWithEverythingAfterIt() async throws {
        server.messages = 600
        let chat = try await connected()
        let match = ChatMatch(turnID: "m-150", text: "zebra", fromEnd: 450)
        await chat.select(ChatSessionSummary(id: "old", label: "Old", updatedAt: 1, provider: "codex", match: match))
        #expect(chat.turns.contains { $0.id == "m-150" } && chat.turns.last?.id == "m-599" && chat.target == "m-150")
        // It isn't in the loaded list, so what's known about it comes from the search.
        #expect(chat.currentSummary?.label == "Old" && chat.provider == "codex")

        chat.target = nil
        let asked = server.asks
        await chat.select(ChatSessionSummary(id: "old", label: "Old", updatedAt: 1, match: ChatMatch(turnID: "m-400", text: "", fromEnd: 200)))
        #expect(chat.target == "m-400" && server.asks == asked)
    }

    @Test func earlierMessagesStayAfterAReload() async throws {
        server.messages = 450
        let chat = try await connected()
        await chat.select("old")
        #expect(chat.turns.count == 200 && chat.hasEarlier && ChatText.count(chat.turns, hasEarlier: chat.hasEarlier) == "200+ messages")
        await chat.loadEarlier()
        #expect(chat.turns.count == 400 && chat.hasEarlier && chat.target == "m-250")
        server.messages = 452
        await chat.reloadHistory()
        #expect(chat.turns.count == 400 && chat.turns.last?.id == "m-451")
        await chat.loadEarlier()
        #expect(chat.turns.first?.id == "m-0" && !chat.hasEarlier && ChatText.count(chat.turns, hasEarlier: false) == "452 messages")
        await chat.select("s-1")
        #expect(chat.turns.count == 200)
    }

    @Test func failingToLoadEarlierKeepsWhatIsShown() async throws {
        server.messages = 450
        let chat = try await connected()
        await chat.select("old")
        server.isDown = true
        await chat.loadEarlier()
        #expect(chat.turns.count == 200 && chat.hasEarlier && chat.errorMessage != nil && !chat.isLoadingEarlier)
    }

    @Test func searchWordsStandOutInTheLine() {
        let line = ChatText.marked("The Zebra crossing", "zebra")
        let marked = line.runs.filter { $0.swiftUI.foregroundColor == .mac11(.ink) }.map { String(line[$0.range].characters) }
        #expect(marked == ["Zebra"] && ChatText.marked("Nothing", "zebra").runs.count == 1)
    }
}

@MainActor
private final class SearchServer {
    var chats = 3
    var messages = 450
    var isDown = false
    private(set) var asks = 0

    func sessions(_ query: String, _ limit: Int) throws -> [ChatSessionSummary] {
        if isDown { throw URLError(.cannotConnectToHost) }
        if !query.isEmpty { return [ChatSessionSummary(id: "old", label: "Old", updatedAt: 1, match: ChatMatch(turnID: "m-1", text: query, fromEnd: messages - 1))] }
        return (0..<min(chats, limit)).map { ChatSessionSummary(id: "s-\($0)", label: "Chat \($0)", updatedAt: Double(chats - $0)) }
    }

    func history(_ limit: Int) throws -> [ChatTurn] {
        asks += 1
        if isDown { throw URLError(.cannotConnectToHost) }
        return (max(0, messages - limit)..<messages).map { ChatTurn(id: "m-\($0)", ts: 1, role: $0 % 2 == 0 ? "user" : "bt", text: "\($0)", compute: nil, branchID: "main") }
    }
}

private struct SearchAPI: ChatAPI {
    let server: SearchServer
    func sessions(matching query: String, limit: Int) async throws -> [ChatSessionSummary] { try await server.sessions(query, limit) }
    func history(sessionID: String, branchID: String?, limit: Int) async throws -> [ChatTurn] { try await server.history(limit) }
    func memories() async throws -> [ServerMemory] { [] }
    func requests() async throws -> [ServerRequest] { [] }
    func answer(requestID: String, decision: String, feedback: String?) async throws {}
}
