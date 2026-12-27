import Foundation
import Observation

/// The one message that waits in a chat until its reply is saved.
struct FollowUp: Codable, Equatable, Identifiable {
    /// Becomes the request that carries it, so a quit while it goes out can't send it twice.
    var id = UUID().uuidString.lowercased()
    let sessionID: String
    /// The server that has the conversation. No other one gets the message or its files.
    let server: URL?
    /// The version it goes to: the one with the last reply.
    var branchID: String
    var text: String
    var files: [ChatFile]
    /// Who was picked when it was queued.
    let provider: String
    let choice: ModelChoice?
    /// Paused by Stop, a failure or a restart, until the owner goes on.
    var isHeld = false
    /// The owner's changes so far. It waits while this is set.
    var edit: ChatDraft?

    var allFiles: [ChatFile] { files + (edit?.files ?? []) }
}

/// Every chat's queued message, kept on this Mac.
@MainActor
@Observable
final class FollowUps {
    @ObservationIgnored private let file: URL
    /// By conversation.
    private(set) var all: [String: FollowUp] = [:]
    /// Why there are none, when BT couldn't read them. The files that went with them are kept too.
    @ObservationIgnored private(set) var problem: String?

    /// `sent` are the requests that already have a record of their own.
    init(root: URL, sent: Set<String>) {
        file = PrivateFile.directFolder(root).appendingPathComponent("follow-ups.json")
        guard FileManager.default.fileExists(atPath: file.path) else { return }
        let kept: [FollowUp]
        do { kept = try JSONDecoder().decode([FollowUp].self, from: Data(contentsOf: file)) } catch {
            // Aside, so the next queued message doesn't write over it.
            let aside = file.deletingLastPathComponent().appendingPathComponent("follow-ups-unread-\(Int(Date().timeIntervalSince1970)).json")
            try? FileManager.default.moveItem(at: file, to: aside)
            problem = "BT couldn't read your queued messages: \(error.localizedDescription) The file is still at \(aside.path)."
            return
        }
        // Nothing goes out by itself after a restart.
        for var next in kept where !sent.contains(next.id) {
            next.isHeld = true
            all[next.sessionID] = next
        }
    }

    subscript(sessionID: String) -> FollowUp? { all[sessionID] }

    /// The files that have to stay on this Mac.
    var files: [ChatFile] { all.values.flatMap(\.allFiles) }
    func files(on server: URL?) -> [ChatFile] { all.values.filter { $0.server == server }.flatMap(\.allFiles) }

    /// Changes one, or removes it. Throws when that couldn't be saved; what's in memory is then newer than the file.
    func set(_ next: FollowUp?, in sessionID: String) throws {
        guard all[sessionID] != next else { return }
        all[sessionID] = next
        try PrivateFile.write(JSONEncoder().encode(all.values.sorted { $0.id < $1.id }), to: file)
    }
}

/// What the button beside the box does.
enum ComposerAction: Equatable { case send, queue, update, resume }

extension ChatModel {
    /// What waits in the conversation on screen. Nil while it's on its way: the thread then shows it as sent.
    var followUp: FollowUp? {
        selectedSessionID.flatMap { followUps?[$0] }.flatMap { next in
            next.server != direct?.server || replies.contains { $0.id == next.id } ? nil : next
        }
    }

    /// Whether the box holds the queued message's words.
    var isEditingFollowUp: Bool { draftBeforeFollowUp != nil }

    var composerAction: ComposerAction {
        if isEditingFollowUp { return .update }
        // The box then holds a sent message that's being changed.
        guard asks.isEmpty, editing == nil else { return .send }
        if running != nil { return .queue }
        return followUp?.isHeld == true && isBoxEmpty ? .resume : .send
    }

    var isBoxEmpty: Bool { draft.allSatisfy(\.isWhitespace) && draftFiles.isEmpty && readingFiles == 0 }

    /// Why nothing can be queued now.
    var queueProblem: String? {
        guard let running, let sessionID = running.sessionID else { return "BT is still sending your message." }
        if reply == nil { return ChatText.answeringInAnotherVersion }
        return followUps?[sessionID] == nil ? nil : "One message is already queued. Edit or remove it first."
    }

    /// Whether the queued message can go out as soon as the owner says so.
    var canSendFollowUp: Bool { followUp.map { $0.edit == nil } == true && !isSending && editing == nil }

    /// What the box does with Return, apart from sending a message. False when it's an ordinary one.
    func sendsFromBox(_ text: String) async -> Bool {
        switch composerAction {
        case .send: return false
        case .update: updateFollowUp(text)
        case .resume: await sendFollowUpNow()
        case .queue: queue(text)
        }
        return true
    }

    private func queue(_ text: String) {
        guard !text.isEmpty, queueProblem == nil, let running, let sessionID = running.sessionID else { return }
        let next = FollowUp(
            sessionID: sessionID, server: direct?.server, branchID: running.branchID ?? branchID ?? DirectRequest.mainBranch, text: text, files: draftFiles, provider: answering, choice: choice
        )
        do { try followUps?.set(next, in: sessionID) } catch {
            try? followUps?.set(nil, in: sessionID)
            attachProblem = "BT couldn't queue that on this Mac: \(error.localizedDescription)"
            return
        }
        currentDraft = ChatDraft()
        attachProblem = nil
    }

    // MARK: Changing it

    /// Moves the queued message into the box. What was there comes back afterwards.
    func editFollowUp() {
        guard let sessionID = selectedSessionID, let next = followUp, editing == nil, !isEditingFollowUp else { return }
        if next.edit == nil { keep(sessionID) { $0.edit = ChatDraft(text: next.text, files: next.files) } }
        openFollowUpEdit()
    }

    func cancelFollowUpEdit() {
        guard isEditingFollowUp, let sessionID = selectedSessionID, let next = followUp else { return }
        endFollowUpEdit()
        forget(next.edit?.files ?? [], except: next.files)
        keep(sessionID) { $0.edit = nil }
        goOn(in: sessionID)
    }

    private func updateFollowUp(_ text: String) {
        guard !text.isEmpty, let sessionID = selectedSessionID, let next = followUp else { return }
        let files = draftFiles
        endFollowUpEdit()
        forget(next.allFiles, except: files)
        keep(sessionID) { ($0.text, $0.files, $0.edit) = (text, files, nil) }
        goOn(in: sessionID)
    }

    func removeFollowUp() {
        guard let sessionID = selectedSessionID, let next = followUp else { return }
        endFollowUpEdit()
        dropFollowUp(in: sessionID)
        forget(next.allFiles, except: [])
    }

    /// Takes the words out of the box without ending the edit, which goes on when this chat is opened again.
    func leaveFollowUpEdit() {
        guard isEditingFollowUp else { return }
        saveFollowUpEdit()
        endFollowUpEdit()
    }

    /// Puts an edit that was left open back in the box.
    func openFollowUpEdit() {
        guard editing == nil, !isEditingFollowUp, let edit = followUp?.edit else { return }
        draftBeforeFollowUp = currentDraft
        currentDraft = edit
    }

    private func endFollowUpEdit() {
        guard let draft = draftBeforeFollowUp else { return }
        draftBeforeFollowUp = nil
        currentDraft = draft
    }

    func saveFollowUpEdit() {
        guard isEditingFollowUp, let sessionID = selectedSessionID else { return }
        let edit = currentDraft
        keep(sessionID) { $0.edit = edit }
    }

    private func forget(_ files: [ChatFile], except kept: [ChatFile]) {
        for file in files where !kept.contains(file) { self.files?.forget(file, deletingCopy: !turns.contains { $0.files.contains(file) }) }
    }

    private func keep(_ sessionID: String, _ change: (inout FollowUp) -> Void) {
        guard var next = followUps?[sessionID] else { return }
        change(&next)
        save(next, in: sessionID)
    }

    private func save(_ next: FollowUp?, in sessionID: String) {
        do { try followUps?.set(next, in: sessionID) } catch { attachProblem = "BT couldn't save your queued message on this Mac: \(error.localizedDescription)" }
    }

    /// With an `id`, only that one: another message may have come back to the chat meanwhile.
    func dropFollowUp(in sessionID: String, id: String? = nil) {
        if id == nil || followUps?[sessionID]?.id == id { save(nil, in: sessionID) }
    }

    // MARK: Sending it

    /// Send now, and Resume.
    func sendFollowUpNow() async {
        guard canSendFollowUp, let sessionID = selectedSessionID, let next = followUp else { return }
        if let problem = filesProblem(of: next.files, for: next.choice) {
            files?.upload(next.files)
            return errorMessage = problem
        }
        keep(sessionID) {
            $0.isHeld = false
            $0.branchID = branchID ?? $0.branchID
        }
        await sendFollowUp(in: sessionID)
    }

    /// A message the owner sends goes first, and then the queued one follows it.
    func releaseFollowUp(in sessionID: String?) {
        if let sessionID { keep(sessionID) { $0.isHeld = false } }
    }

    /// After every reply. Only one that's saved lets the next message go.
    func followUp(after reply: Reply) {
        guard let sessionID = reply.sessionID else { return }
        keep(sessionID) {
            // Stop can come just after the reply ended.
            if reply.isSaved, !reply.stopRequested { $0.branchID = reply.branchID ?? $0.branchID } else { $0.isHeld = true }
        }
        goOn(in: sessionID)
    }

    /// Sends what waits in a conversation, unless something still holds it.
    func goOn(in sessionID: String) {
        guard let next = followUps?[sessionID], !next.isHeld else { return }
        Task { await sendFollowUp(in: sessionID) }
    }

    private func sendFollowUp(in sessionID: String) async {
        guard let direct, let next = followUps?[sessionID], next.server == direct.server, !next.isHeld, next.edit == nil, !isBusy(sessionID), !isDeleted(sessionID) else { return }
        let isOnScreen = isShown(sessionID, next.branchID)
        let sending = SentTurn(view: isOnScreen ? view : SentTurn.nowhere, turnID: isOnScreen ? showSending(next.text, next.files).id : "", followUp: next)
        await sendDirect(OutgoingMessage(next), shownAs: sending, over: direct)
    }

    /// A message that didn't reach Firefly waits in its chat. A new id: the server may remember the old one.
    func takeBack(_ next: FollowUp, shownAs sending: SentTurn) {
        if sending.view == view { turns.removeAll { $0.id == sending.turnID } }
        var back = next
        (back.id, back.isHeld) = (UUID().uuidString.lowercased(), true)
        guard let newer = followUps?[next.sessionID], newer.id != next.id else { return save(back, in: next.sessionID) }
        // Only one can wait, and neither may be lost.
        if let sent = replies.first(where: { $0.id == newer.id }) {
            // That one is on its way. Until it has a record, the saved draft keeps it.
            keepInDraft(sent)
            return save(back, in: next.sessionID)
        }
        saveFollowUpEdit()
        let words = ChatDraft(text: next.text, files: next.files)
        let both = words.joined(with: ChatDraft(text: newer.text, files: newer.files))
        (back.text, back.files, back.edit) = (both.text, both.files, followUps?[next.sessionID]?.edit.map { words.joined(with: $0) })
        save(back, in: next.sessionID)
        if isEditingFollowUp, selectedSessionID == next.sessionID, let edit = back.edit { currentDraft = edit }
    }

    /// For files the server no longer has.
    func renewFollowUpFiles(in sessionID: String) {
        guard let files, let next = followUps?[sessionID] else { return }
        let new = files.renew(next.files)
        keep(sessionID) { $0.files = new }
        files.upload(new)
    }
}
