import Foundation

/// Other versions of a conversation. Only turns that run on this Mac can start one.
extension ChatModel {
    /// The server sends at most this many turns, so the first of them may have others before it.
    static let historyLimit = 200

    /// The message an action on `turn` is about: itself, or the one a reply answers.
    func question(for turn: ChatTurn) -> ChatTurn? {
        guard turn.role != "user" else { return turn }
        guard let index = turns.firstIndex(where: { $0.id == turn.id }), index > 0, turns[index - 1].role == "user" else { return nil }
        return turns[index - 1]
    }

    /// Whether the server knows `turn` and the one before it, which a new version starts after.
    func canReplace(_ turn: ChatTurn) -> Bool {
        guard direct != nil, turn.role == "user", let index = turns.firstIndex(where: { $0.id == turn.id }) else { return false }
        if index == 0, turns.count >= Self.historyLimit { return false }
        return turns[max(0, index - 1)...].allSatisfy { $0.branchID != nil }
    }

    /// Puts a message in the box. Sending it starts a new version there; the draft comes back afterwards.
    public func edit(_ turn: ChatTurn, as text: String? = nil) {
        if editing == nil { draftBeforeEdit = draft }
        editing = turn
        draft = text ?? turn.text
    }

    public func cancelEdit() {
        guard editing != nil else { return }
        editing = nil
        draft = draftBeforeEdit
        draftBeforeEdit = ""
    }

    /// Sends a message again as it was, for another reply. `turn` is the message or its reply.
    public func askAgain(_ turn: ChatTurn) async {
        guard !isSending, let question = question(for: turn) else { return }
        await replace(question, with: question.text, isEdit: false)
    }

    /// Sends `text` as a new branch, in place of `turn` and everything after it.
    func replace(_ turn: ChatTurn, with text: String, isEdit: Bool) async {
        guard let direct, canReplace(turn), let index = turns.firstIndex(where: { $0.id == turn.id }) else {
            if isEdit { edit(turn, as: text) }
            errorMessage = "BT can't start a new version from that message."
            return
        }
        let replaced = SentTurn.Replaced(turn: turn, after: index == 0 ? nil : turns[index - 1].id, rest: Array(turns[index...]), isEdit: isEdit)
        turns.removeSubrange(index...)
        let local = showSending(text)
        await sendDirect(text, shownAs: SentTurn(view: view, turnID: local.id, replaced: replaced), over: direct)
    }

    /// An edit from before a restart. If its place isn't on screen, only the text comes back.
    func restore(_ text: String, _ change: DirectTurnCoordinator.Edit, in sessionID: String) {
        let last = change.after.map { id in turns.firstIndex { $0.id == id } } ?? -1
        guard editing == nil, isShown(sessionID, change.branchID), let last, turns.indices.contains(last + 1) else {
            return takeBack(text, shownAs: nil)
        }
        edit(turns[last + 1], as: text)
    }

    /// Copies the conversation up to `turn` into a new one and returns its id. This one stays as it is.
    public func fork(at turn: ChatTurn) async -> String? {
        guard let direct, let sessionID = selectedSessionID, let branchID, !isCopying else { return nil }
        isCopying = true
        defer { isCopying = false }
        do {
            let result = try await direct.command("fork_conversation", [
                "session_id": .string(sessionID), "branch_id": .string(branchID), "turn_id": .string(turn.id),
            ])
            guard case .string(let copy)? = result["session_id"] else { return nil }
            await loadSessions()
            return copy
        } catch {
            errorMessage = error.localizedDescription
            return nil
        }
    }
}
