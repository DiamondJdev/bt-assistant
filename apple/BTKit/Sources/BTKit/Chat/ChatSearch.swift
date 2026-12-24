import SwiftUI

/// Where a search found its words: the last message with them.
public struct ChatMatch: Decodable, Equatable, Sendable {
    public let turnID: String
    /// The words around them, on one line.
    public let text: String
    /// Counted back from the newest message, which is 1.
    public let fromEnd: Int

    private enum CodingKeys: String, CodingKey { case turnID = "turnId", text, fromEnd }
}

struct ChatSearchResult: Equatable {
    let query: String
    let chats: [ChatSessionSummary]
    let hasMore: Bool
    /// Why this isn't every chat.
    var problem: String?
}

/// Finding a chat, and reading further back. Each part asks for a longer list instead of a next page, so what is
/// already on screen can move or grow between two loads.
extension ChatModel {
    static let chatPage = 50
    static let historyPage = 200
    /// Shown above a message that a search opens.
    private static let lead = 20

    var hasMoreChats: Bool { sessions.count >= chatLimit }

    func loadMoreChats() async {
        guard hasMoreChats, !isLoadingChats, let endpoints else { return }
        isLoadingChats = true
        defer { isLoadingChats = false }
        let longer = chatLimit + Self.chatPage
        guard let fetched = try? await makeAPI(endpoints).sessions(matching: "", limit: longer), self.endpoints == endpoints else { return }
        (chatLimit, sessions) = (longer, fetched)
    }

    /// Chats with `query` in their title or messages, newest first. Nil when a newer search took over.
    func search(_ query: String, limit: Int) async -> ChatSearchResult? {
        do {
            guard let endpoints else { throw URLError(.badURL) }
            let found = try await makeAPI(endpoints).sessions(matching: query, limit: limit)
            return Task.isCancelled ? nil : ChatSearchResult(query: query, chats: found, hasMore: found.count >= limit)
        } catch {
            guard !Task.isCancelled else { return nil }
            return ChatSearchResult(
                query: query, chats: titled(query), hasMore: false,
                problem: "BT couldn't search your messages, so these are only the loaded chats whose title matches."
            )
        }
    }

    func titled(_ query: String) -> [ChatSessionSummary] { sessions.filter { $0.label.localizedCaseInsensitiveContains(query) } }

    /// Opens a chat from a search, at the message it found.
    func select(_ chat: ChatSessionSummary) async {
        found = chat
        let match = chat.match
        if selectedSessionID != chat.id || match.map({ match in !turns.contains { $0.id == match.turnID } }) == true {
            await open(chat.id, branch: nil, limit: max(Self.historyPage, (match?.fromEnd ?? 0) + Self.lead))
        }
        if selectedSessionID == chat.id, let match, turns.contains(where: { $0.id == match.turnID }) { target = match.turnID }
    }

    /// Not while BT answers: the server may not have the message on screen yet.
    func loadEarlier() async {
        guard hasEarlier, !isLoadingEarlier, !isSending, let id = selectedSessionID, let endpoints else { return }
        isLoadingEarlier = true
        defer { isLoadingEarlier = false }
        let (shown, first, limit) = (view, turns.first?.id, turns.count + Self.historyPage)
        do {
            let history = try await makeAPI(endpoints).history(sessionID: id, branchID: branchID, limit: limit)
            guard view == shown, !isSending else { return }
            put(history, limit: limit)
            target = first
        } catch {
            if view == shown { errorMessage = error.localizedDescription }
        }
    }

    func reloadHistory(onlyWhileAnswering: Bool = false) async {
        let (shown, branch) = (view, branchID)
        // With everything loaded, there must be room for what's new.
        let limit = max(Self.historyPage, turns.count + (hasEarlier ? 0 : Self.historyPage))
        guard let id = selectedSessionID, let endpoints,
              let history = try? await makeAPI(endpoints).history(sessionID: id, branchID: branch, limit: limit),
              view == shown, selectedSessionID == id, branchID == branch, !onlyWhileAnswering || streamingText != nil else { return }
        put(history, limit: limit)
    }

    /// A branch always ends with a turn of its own.
    func put(_ history: [ChatTurn], limit: Int) {
        turns = history
        hasEarlier = history.count >= limit
        branchID = history.last?.branchID ?? branchID
        if let editing, !history.contains(where: { $0.id == editing.id }) { leaveEdit() }
    }
}

extension ChatText {
    /// `text` with the words searched for in ink, to stand out in a muted line.
    static func marked(_ text: String, _ query: String) -> AttributedString {
        var line = AttributedString(text)
        if let range = line.range(of: query, options: [.caseInsensitive]) { line[range].swiftUI.foregroundColor = .mac11(.ink) }
        return line
    }
}
