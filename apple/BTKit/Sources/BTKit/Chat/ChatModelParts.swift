import Foundation

/// A message on its way: which view it was typed in, and its bubble there.
struct SentTurn {
    /// The turns it took the place of on screen, and the one before them.
    struct Replaced { let turn: ChatTurn, after: String?, rest: [ChatTurn], isEdit: Bool }

    let view: Int
    let turnID: String
    var replaced: Replaced?
    /// Set when it had been waiting in its chat, where it goes back to if it can't go out.
    var followUp: FollowUp?
    /// Set while nobody knows whether it arrived: how it waits in its chat, if that isn't on screen by then.
    var ifLost: FollowUp?
    var hasArrived = false

    /// No view has this number: the chat isn't on screen.
    static let nowhere = -1
}

/// What a turn on this Mac needs, taken when it's sent, so nothing is read from whichever chat is on screen then.
struct OutgoingMessage {
    let id: String
    let sessionID: String?
    let server: URL?
    let branchID: String?
    let text: String
    let files: [ChatFile]
    let provider: String
    let choice: ModelChoice?

    init(_ next: FollowUp) {
        (id, sessionID, server, branchID, text, files) = (next.id, next.sessionID, next.server, next.branchID, next.text, next.files)
        (provider, choice) = (next.provider, next.choice)
    }

    /// The same message, waiting. Nil for a new conversation, which has nowhere to keep it.
    var waiting: FollowUp? {
        sessionID.map { FollowUp(id: id, sessionID: $0, server: server, branchID: branchID ?? DirectRequest.mainBranch, text: text, files: files, provider: provider, choice: choice, isHeld: true) }
    }

    /// One for the conversation on screen.
    @MainActor init(_ text: String, files: [ChatFile], from chat: ChatModel) {
        (id, sessionID, server, branchID) = (UUID().uuidString.lowercased(), chat.selectedSessionID, chat.direct?.server, chat.branchID)
        (self.text, self.files, provider, choice) = (text, files, chat.answering, chat.choice)
    }
}

/// A tool call waiting for the owner, shown as a card in the chat pane.
public struct ToolApproval: Identifiable, Equatable {
    /// The server's call id.
    public let id: String
    public let toolName: String
    /// The tool's description, which names it in plain words.
    public let summary: String
    /// Sorted `key: value` lines.
    public let arguments: [String]
}

struct WaitingCall {
    let module: any ToolModule
    let name: String
    let args: JSONValue
    let socket: any ChatSocket
}

/// Sorted `key: value` lines for an approval card; strings print bare, anything else as JSON.
func argumentLines(_ args: JSONValue) -> [String] {
    guard case .object(let fields) = args else { return [] }
    return fields.keys.sorted().map { key in
        let value: String
        if case .string(let text) = fields[key] {
            value = text
        } else {
            value = (try? JSONEncoder().encode(fields[key])).map { String(decoding: $0, as: UTF8.self) } ?? ""
        }
        return "\(key): \(value)"
    }
}

extension ChatModel {
    /// Whether a message on screen has reached Firefly yet. Nil once it has.
    func deliveryNote(_ turnID: String) -> String? {
        if unsettled.values.contains(where: { $0.turnID == turnID }) { return "Checking whether this arrived…" }
        return replies.contains { $0.sent.turnID == turnID && !$0.sent.hasArrived } ? "Sending…" : nil
    }

    /// Turns on this Mac may only read, so a request to change a roadmap would go nowhere. Says so in the chat.
    func canChangeRoadmaps(orSay message: String) -> Bool {
        guard direct != nil else { return true }
        errorMessage = message
        return false
    }
}

extension ChatModel {
    var isCompacting: Bool { selectedSessionID.map { compacting[$0] != nil } == true }

    /// Whether the provider that answers here says it can shorten its own copy of the conversation.
    var offersCompaction: Bool {
        direct != nil && selectedSessionID != nil && capabilities(of: answering)?.controls.compaction == .supported
            && turns.contains { $0.role == "bt" && $0.compute == answering }
    }

    /// Asks the provider to shorten what it keeps of this conversation. Every message stays here and on the server.
    func compact() async {
        guard let direct, let sessionID = selectedSessionID, let choice, !isSending else { return }
        compacting[sessionID] = choice.provider
        defer {
            compacting[sessionID] = nil
            deleteWaiting()
            goOn(in: sessionID)
        }
        (errorMessage, notice) = (nil, nil)
        let (shown, branch) = (view, branchID)
        do {
            let access = permissions.ran(in: sessionID, by: choice.provider)
            try access?.check()
            let use = try await direct.compact(sessionID: sessionID, branchID: branch, choice: choice, access: access)
            note(use, from: choice, in: sessionID, branch ?? DirectRequest.mainBranch)
            if view == shown { notice = "\(BTLive.providerName(choice.provider) ?? choice.provider) now works from a summary of this conversation. Every message is still here." }
        } catch {
            if view == shown { errorMessage = error.localizedDescription }
        }
    }

    /// Reloads the list, and the selected conversation if its history never loaded.
    public func retry() async {
        await loadSessions()
        try? await direct?.reconnect()
        if errorMessage == nil, turns.isEmpty, let id = selectedSessionID {
            await select(id)
        }
    }

    /// What can't be saved in the conversation on screen, or can't be told apart from it.
    private var stuckHere: DirectTurnCoordinator.Problem? {
        stuck.first { $0.sessionID == selectedSessionID && $0.sessionID != nil } ?? stuck.first { $0.sessionID == nil }
    }
    public var stuckTurn: String? { stuckHere?.reason }

    public func discardStuckTurn() async {
        guard let stuckHere else { return }
        await direct?.discard(stuckHere.requestID)
        await reloadHistory()
    }
}

extension ChatModel {
    var currentSummary: ChatSessionSummary? { (sessions + [found.map(named)].compactMap(\.self)).first { $0.id == selectedSessionID } }

    public func select(_ id: String?) async { await open(id, branch: nil) }

    /// Shows another version of this conversation. Only sending on it makes it the one other devices continue.
    public func show(branch: String) async { await open(selectedSessionID, branch: branch) }

    /// What BT did for a finished reply.
    func steps(of turn: ChatTurn) -> [ActivityStep] { pastActivity[turn.id]?.steps ?? turn.steps?.compactMap(\.step) ?? [] }

    func readLibrary() async throws -> ServerLibrary {
        guard let endpoints else { throw URLError(.badURL) }
        return try await makeAPI(endpoints).library()
    }
}
