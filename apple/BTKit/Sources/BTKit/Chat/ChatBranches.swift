import Foundation

/// Other versions of a conversation. Only turns that run on this Mac can start one.
extension ChatModel {
    /// The message an action on `turn` is about: itself, or the one a reply answers.
    func question(for turn: ChatTurn) -> ChatTurn? { ChatText.question(for: turn, in: turns) }

    /// Whether the server knows `turn` and the one before it, which a new version starts after.
    func canReplace(_ turn: ChatTurn) -> Bool {
        guard direct != nil, turn.role == "user", let index = turns.firstIndex(where: { $0.id == turn.id }) else { return false }
        if index == 0, hasEarlier { return false }
        return turns[max(0, index - 1)...].allSatisfy { $0.branchID != nil }
    }

    /// Opens a message for changes. Sending it starts a new version there; the draft comes back afterwards.
    func edit(_ turn: ChatTurn, as text: String? = nil, files: [ChatFile]? = nil) {
        leaveFollowUpEdit()  // one message at a time in the box
        if editing == nil { draftBeforeEdit = currentDraft }
        editing = turn
        currentDraft = ChatDraft(text: text ?? turn.text, files: files ?? turn.files)
        self.files?.markReady(turn.files)  // the server has them
    }

    /// Whether the edit would send anything new.
    var canSendEdit: Bool { editing.map { ChatText.isChanged(draft, from: $0.text) || (draftFiles != $0.files && ChatText.isChanged(draft, from: "")) } == true }

    public func cancelEdit() {
        guard editing != nil else { return }
        endEdit()
        openFollowUpEdit()
    }

    private func endEdit() {
        editing = nil
        currentDraft = draftBeforeEdit
        draftBeforeEdit = ChatDraft()
    }

    /// Whether the message being edited is still as it was sent.
    var isEditUntouched: Bool { editing.map { currentDraft == ChatDraft(text: $0.text, files: $0.files) } == true }

    /// Ends an edit whose message leaves the screen. Its new words go to the box, before the draft.
    /// The server ties a stored message's files to its conversation, so for another one they're uploaded anew.
    func leaveEdit(forAnotherChat: Bool = false) {
        guard let stored = editing?.files else { return }
        let edit = isEditUntouched ? ChatDraft() : currentDraft
        endEdit()
        currentDraft = edit.joined(with: currentDraft)
        if !forAnotherChat { openFollowUpEdit() }
        let moved = forAnotherChat ? edit.files.filter(stored.contains) : []
        guard !moved.isEmpty, let files else { return }
        moved.forEach { files.forget($0) }
        Task {
            // A new upload needs this Mac's copy, which may be gone. Without one, the chip says so.
            for file in moved { _ = try? await files.copy(of: file) }
            renewFiles(moved)
        }
    }

    /// Sends a message again as it was, for another reply. `turn` is the message or its reply.
    /// Not during an edit: the reply couldn't be stopped, and might take the edited message away.
    public func askAgain(_ turn: ChatTurn) async {
        guard !isSending, editing == nil, let question = question(for: turn) else { return }
        await replace(question, with: question.text, files: question.files, isEdit: false)
    }

    /// Sends `text` as a new branch, in place of `turn` and everything after it.
    func replace(_ turn: ChatTurn, with text: String, files: [ChatFile], isEdit: Bool) async {
        guard let direct, canReplace(turn), let index = turns.firstIndex(where: { $0.id == turn.id }) else {
            if isEdit { edit(turn, as: text, files: files) }
            errorMessage = "BT can't start a new version from that message."
            return
        }
        let replaced = SentTurn.Replaced(turn: turn, after: index == 0 ? nil : turns[index - 1].id, rest: Array(turns[index...]), isEdit: isEdit)
        turns.removeSubrange(index...)
        let local = showSending(text, files)
        await sendDirect(OutgoingMessage(text, files: files, from: self), shownAs: SentTurn(view: view, turnID: local.id, replaced: replaced), over: direct)
    }

    func isShown(_ sessionID: String, _ branch: String) -> Bool {
        selectedSessionID == sessionID && (branchID ?? branch) == branch
    }

    /// An edit from before a restart. If its place isn't on screen, only the text comes back.
    func restore(_ text: String, _ files: [ChatFile], _ change: DirectTurnCoordinator.Edit, in sessionID: String) {
        let last = change.after.map { id in turns.firstIndex { $0.id == id } } ?? -1
        guard editing == nil, isShown(sessionID, change.branchID), let last, turns.indices.contains(last + 1) else {
            takeBack(text, files, shownAs: nil)
            return uploadDraftFiles()
        }
        edit(turns[last + 1], as: text, files: files)
        uploadDraftFiles()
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
