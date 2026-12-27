import Foundation
import Observation

/// One reply that runs on this Mac, from Send until its outcome is in the conversation.
@MainActor
@Observable
final class Reply: Identifiable {
    /// The request that carries it.
    let id: String
    /// Nil until a new conversation has an id.
    fileprivate(set) var sessionID: String?
    /// Where it was sent, and once Firefly has taken it, where it is.
    fileprivate(set) var branchID: String?
    fileprivate(set) var text = ""
    fileprivate(set) var steps: [ActivityStep] = []
    /// False once its outcome is known. The conversation stays busy until that is on screen.
    fileprivate(set) var isArriving = true
    fileprivate(set) var sent: SentTurn
    /// The message until it's recorded, so a crash in between can't lose it.
    @ObservationIgnored fileprivate(set) var outgoing: ChatDraft?
    @ObservationIgnored fileprivate(set) var stopRequested = false
    /// Whether it was completed and Firefly has it, so that the next message may follow.
    @ObservationIgnored fileprivate(set) var isSaved = false
    /// A message before it was settled meanwhile, so the conversation has to be read again.
    @ObservationIgnored fileprivate var historyIsStale = false
    #if BT_DIAGNOSTICS
    @ObservationIgnored fileprivate var diagnosticTurnID: String?
    #endif

    fileprivate init(_ message: OutgoingMessage, sent: SentTurn, outgoing: ChatDraft?) {
        (id, sessionID, branchID, self.sent, self.outgoing) = (message.id, message.sessionID, message.branchID, sent, outgoing)
    }
}

/// How a reply ended while another chat was open, and what its own chat says about it.
struct EndedReply {
    let status: ChatStatus
    /// Where it says so. Nil for whichever version opens.
    var branchID: String?
    var problem: String?
    /// Set when a usage limit is why, for the offer to ask the other provider.
    var limited: (provider: String, text: String, files: [ChatFile])?
}

/// What the chat list says instead of the time.
enum ChatStatus: Equatable { case working, approval, done, failed }

extension ChatModel {
    /// The reply that shows in the conversation and version on screen.
    var reply: Reply? {
        replies.first { reply in
            reply.sent.view == view || reply.sessionID.map { isShown($0, reply.branchID ?? branchID ?? DirectRequest.mainBranch) } == true
        }
    }

    /// The reply that keeps the conversation on screen busy, whichever version it's in.
    var running: Reply? {
        replies.first { $0.sent.view == view || ($0.sessionID != nil && $0.sessionID == selectedSessionID) }
    }

    /// What keeps the conversation busy, when the thread doesn't show it.
    var busyNote: String? {
        if let provider = selectedSessionID.flatMap({ compacting[$0] }) { return "\(BTLive.providerName(provider) ?? provider) is compacting this conversation…" }
        return running?.isArriving == true && reply == nil ? ChatText.answeringInAnotherVersion : nil
    }

    public var canStop: Bool { running != nil }

    func isBusy(_ sessionID: String) -> Bool { compacting[sessionID] != nil || replies.contains { $0.sessionID == sessionID } }

    func status(of sessionID: String) -> ChatStatus? {
        if permissions.waiting.contains(where: { $0.sessionID == sessionID }) { return .approval }
        return isBusy(sessionID) ? .working : ended[sessionID]?.status
    }

    /// Says in a chat that was just opened what it missed.
    func showEnding(of sessionID: String) {
        guard let ending = ended[sessionID], ending.branchID.map({ isShown(sessionID, $0) }) != false else { return }
        ended[sessionID] = nil
        (errorMessage, limited) = (ending.problem, ending.limited)
    }

    func follow(_ direct: DirectTurnCoordinator) {
        direct.onConnection = { [weak self] isUp in
            guard let self else { return }
            let isBack = isUp && isReachable == false
            isReachable = isUp
            if isUp { uploadDraftFiles(); deleteWaiting() }
            if isBack { Task { await self.loadSessions() } }
        }
        direct.onRecorded = { [weak self] requestID in
            let reply = self?.replies.first { $0.id == requestID }
            reply?.outgoing = nil
            // Its record has the message from here on.
            if let next = reply?.sent.followUp { self?.dropFollowUp(in: next.sessionID, id: next.id) }
            self?.saveDraft()
        }
        stuck = direct.problems
        direct.onProblems = { [weak self] in self?.stuck = $0 }
        direct.onModels = { [weak self] in
            // Before the first load, that load brings them.
            guard let self, providerLoads > 0 else { return }
            Task { await self.loadLocalProviders() }
        }
        direct.onActivity = { [weak self] in self?.show($0) }
        direct.onSettled = { [weak self] requestID, settled in
            let lost = self?.unsettled.removeValue(forKey: requestID)
            self?.place(settled, lost: lost)
            Task { await self?.reload(after: settled, lost: lost) }
        }
    }

    /// The permission for servers that aren't on this Mac can change without the address changing.
    func connectDirect() { direct?.use(server: endpoints?.directURL) }

    func keepInDraft(_ reply: Reply) {
        reply.outgoing = reply.sent.followUp.map { ChatDraft(text: $0.text, files: $0.files) }
        saveDraft()
    }

    /// Stops the reply in the conversation on screen. What BT had said is not kept there.
    public func stop() async {
        if let running { await stop(running) }
    }

    func stop(_ reply: Reply) async {
        reply.stopRequested = true
        await direct?.cancel(reply.id)
    }

    func sendDirect(_ message: OutgoingMessage, shownAs sending: SentTurn, over direct: DirectTurnCoordinator) async {
        let (text, files) = (message.text, message.files)
        // Asking again repeats a message that's already stored, and a queued one is on disk by itself.
        let isStored = sending.replaced?.isEdit == false || sending.followUp != nil
        let reply = Reply(message, sent: sending, outgoing: isStored ? nil : ChatDraft(text: text, files: files))
        replies.append(reply)
        if let sessionID = message.sessionID { ended[sessionID] = nil }
        releaseFollowUp(in: message.sessionID)
        saveDraft()
        defer {
            permissions.end(reply.id)
            replies.removeAll { $0 === reply }
            deleteWaiting()
            followUp(after: reply)
        }
        var (sessionID, branch) = (message.sessionID ?? "", message.branchID)
        dropModeModelCannotRun(message.choice, in: message.sessionID)
        let access = permissions.access(in: message.sessionID)
        let fragments = modules.map(\.snapshot)
        let context = contextSnapshot(fragments)
        permissions.send(access, to: message.provider, isNew: sessionID.isEmpty, for: reply.id)
        #if BT_DIAGNOSTICS
        if diagnosticsRequested, DiagnosticsRecorder.shared.enabled {
            let turnID = UUID().uuidString.lowercased()
            reply.diagnosticTurnID = turnID
            DiagnosticsRecorder.shared.begin(
                turnID: turnID, contextChars: context?.unicodeScalars.count ?? 0, omittedSnapshots: omittedSnapshotCount(fragments)
            )
        }
        #endif
        do {
            try access?.check()
            let choice = try await direct.choice(for: message.provider, wanted: message.choice)
            // A file from an earlier message may not be on this Mac yet.
            for file in files { _ = try await self.files?.copy(of: file) }
            // Connecting may have settled the message before this one, which names their conversation.
            if sending.view == view { (sessionID, branch) = (selectedSessionID ?? "", branchID) }
            let place = sessionID.isEmpty ? (branchID: DirectRequest.mainBranch, revision: 0, actions: nil)
                : try await direct.place(in: sessionID, branchID: branch)
            guard !reply.stopRequested else { throw CancellationError() }
            let outcome = try await direct.send(
                requestID: reply.id, sessionID: sessionID, branchID: place.branchID, revision: place.revision - (sending.replaced?.rest.count ?? 0),
                choice: choice, text: text, files: files, context: context, fork: sending.replaced.map { DirectFork(turnID: $0.after) }, actions: place.actions,
                access: access.map { FileAccess(folder: $0.folder, mode: $0.mode, rules: permissions.rules.applying(to: choice.provider, in: $0.folder)) }
            )
            await finish(reply, outcome, choice: choice, text: text, files: files)
        } catch {
            await fail(reply, error, message)
        }
    }

    /// The message didn't go out, or nobody knows whether it did.
    private func fail(_ reply: Reply, _ error: any Error, _ message: OutgoingMessage) async {
        #if BT_DIAGNOSTICS
        finishDiagnosticTurn(of: reply, error is CancellationError ? .cancelled : .failed)
        #endif
        let isShown = reply.sent.view == view
        reply.isArriving = false
        reply.outgoing = nil
        let failure = error as? DirectTurnCoordinator.Failure
        // Not in the box when that belongs to another chat by now.
        if failure != .unsure, let next = reply.sent.followUp ?? (isShown || reply.sent.replaced != nil ? nil : message.waiting) {
            let isOpen = selectedSessionID == next.sessionID
            reply.outgoing = nil
            takeBack(next, shownAs: reply.sent)
            if failure == .attachmentMissing { renewFollowUpFiles(in: next.sessionID) }
            if !(error is CancellationError) {
                if isOpen { errorMessage = error.localizedDescription } else { ended[next.sessionID] = EndedReply(status: .failed, problem: error.localizedDescription) }
            }
            saveDraft()
            if isOpen { await reloadHistory() }
            if case .refused? = failure { Task { await loadLocalProviders() } }
            return
        }
        // Before anything waits, so an error that comes meanwhile isn't replaced.
        if !isShown, failure == .unsure, let sessionID = reply.sessionID, sessionID != selectedSessionID {
            ended[sessionID] = EndedReply(status: .failed, problem: error.localizedDescription)
        } else if isShown || !(error is CancellationError) {
            errorMessage = error is CancellationError ? nil : error.localizedDescription
        }
        if failure == .unsure {
            reply.sent.ifLost = message.waiting
            unsettled[reply.id] = reply.sent
        } else {
            takeBack(message.text, message.files, shownAs: reply.sent)
            if failure == .attachmentMissing { renewFiles(message.files) }
            saveDraft()
            if isShown { await reloadHistory() }
        }
        // The pick may be gone, or its provider signed out; the composer should show that.
        if case .refused? = failure { Task { await loadLocalProviders() } }
    }

    private func finish(_ reply: Reply, _ outcome: DirectTurnCoordinator.Outcome, choice: ModelChoice, text: String, files: [ChatFile]) async {
        let provider = choice.provider
        permissions.end(reply.id)
        if let use = outcome.context { note(use, from: choice, in: outcome.sessionID, outcome.branchID) }
        #if BT_DIAGNOSTICS
        finishDiagnosticTurn(of: reply, outcome.status == "completed" ? .completed : outcome.status == "interrupted" ? .cancelled : .failed)
        #endif
        // The server's own id, so what's kept about the reply is still found after a reload.
        let id = outcome.replyID ?? UUID().uuidString
        if outcome.status == "completed", !outcome.steps.isEmpty { pastActivity[id] = (outcome.sessionID, outcome.steps) }
        let isShown = { self.isShown(outcome.sessionID, outcome.branchID) }
        if isShown() {
            framed = (provider, nil)
            // Another pick made since is for the next message.
            if picked == provider { picked = nil }
            if outcome.status == "completed" {
                turns.append(ChatTurn(id: id, ts: Date().timeIntervalSince1970, role: "bt", text: outcome.text, compute: provider))
            }
        }
        reply.isArriving = false
        reply.isSaved = outcome.status == "completed" && outcome.revision != nil
        let ending = ending(of: outcome, provider: provider, text: text, files: files)
        if !isShown() { ended[outcome.sessionID] = ending }
        // Without a receipt Firefly doesn't have the reply yet, and its history would hide it.
        if outcome.revision != nil || reply.historyIsStale {
            await loadSessions(clearsError: isShown())
            if isShown() { await reloadHistory() }
        }
        // Settings shows this too, whichever conversation is open. Claude reports its usage only while a turn runs.
        Task { await loadLocalProviders() }
        guard isShown() else { return }
        if let ending {
            // Opened meanwhile, it may have said so already.
            ended[outcome.sessionID] = nil
            if ending.status == .failed { (errorMessage, limited) = (ending.problem, ending.limited) }
            if ending.status == .done, outcome.revision == nil, stuckTurn == nil { notice = "This reply is on your Mac. BT will save it when the server is back." }
        } else {
            notice = "You stopped this reply."
        }
    }

    /// Nil when the owner stopped it.
    private func ending(of outcome: DirectTurnCoordinator.Outcome, provider: String, text: String, files: [ChatFile]) -> EndedReply? {
        switch outcome.status {
        case "completed": EndedReply(status: .done, branchID: outcome.branchID)
        case "interrupted": nil
        default: EndedReply(
            status: .failed, branchID: outcome.branchID, problem: BTLive.directFailure(outcome, provider: provider, now: Date(), calendar: .current),
            limited: outcome.code == "usage_limit" ? (provider, text, files) : nil
        )
        }
    }

    private func show(_ active: DirectTurnCoordinator.Active) {
        guard let reply = replies.first(where: { $0.id == active.requestID }) else { return }
        let isInView = reply.sent.view == view
        // A new conversation gets its id from the ticket.
        let isNew = selectedSessionID == nil && isInView
        permissions.show(active, isOnScreen: isNew)
        if reply.sessionID != active.sessionID {
            reply.sessionID = active.sessionID
            if isNew { selectedSessionID = active.sessionID }
            Task { await loadSessions(clearsError: isInView) }
        }
        if !reply.sent.hasArrived {
            reply.sent.hasArrived = true
            reply.branchID = active.branchID
            if isInView { branchID = active.branchID }
            // The server's copy says where the other versions are, and has the message if this chat was left and opened again.
            if reply.sent.replaced != nil || !isInView || !turns.contains(where: { $0.id == reply.sent.turnID }) { Task { await reloadHistory(onlyWhileAnswering: true) } }
        }
        #if BT_DIAGNOSTICS
        // The recorder keeps the first time and counts the rest. Text only grows.
        if active.text.utf8.count > reply.text.utf8.count, let id = reply.diagnosticTurnID { DiagnosticsRecorder.shared.event(.firstText, turnID: id) }
        #endif
        if reply.text != active.text { reply.text = active.text }
        if reply.steps != active.steps { reply.steps = active.steps }
    }

    /// How a message that didn't arrive waits in its chat. Nil when it goes back in the box.
    private func queued(_ lost: SentTurn) -> FollowUp? { lost.followUp ?? (lost.view == view || lost.replaced != nil ? nil : lost.ifLost) }

    /// Puts a turn that a lost connection or a restart left open where it belongs, before anything else is sent.
    private func place(_ settled: DirectTurnCoordinator.Settled, lost: SentTurn?) {
        switch settled {
        case .neverSent where lost.flatMap(queued) != nil: if let lost, let next = queued(lost) { takeBack(next, shownAs: lost) }
        case .neverSent(_, _, _, .some) where lost == nil: break  // `reload` finds what it was to replace
        case .neverSent(_, let text, let files, _):
            takeBack(text, files, shownAs: lost)
            uploadDraftFiles()
        case .saved(let sessionID), .closed(let sessionID):
            if lost?.view == view {
                if selectedSessionID == nil { selectedSessionID = sessionID }
                branchID = nil  // the message made its branch the active one
            }
        }
    }

    private func reload(after settled: DirectTurnCoordinator.Settled, lost: SentTurn?) async {
        switch settled {
        case .neverSent(let sessionID, _, _, _) where lost.flatMap(queued) != nil:
            let problem = "Your message didn't reach BT, so it's waiting here."
            if selectedSessionID == sessionID { errorMessage = problem } else { ended[sessionID] = EndedReply(status: .failed, problem: problem) }
        case .neverSent(let sessionID, let text, let files, let change):
            if !sessionID.isEmpty, selectedSessionID == nil, !isSending { await open(sessionID, branch: change?.branchID) }
            if let change, lost == nil { restore(text, files, change, in: sessionID) }
            let isRepeat = lost?.replaced?.isEdit == false
            errorMessage = "Your last message didn't reach BT\(isRepeat ? ". Ask again if you still want another reply." : ", so it's back in the box.")"
        case .saved(let sessionID), .closed(let sessionID):
            let cutOff = "BT was cut off before it could answer. Send the message again if you still need it."
            // A new chat without an id yet is this one only if both messages were sent in it.
            if let running, running.sessionID == sessionID || running.sessionID == nil && lost?.view == running.sent.view { return running.historyIsStale = true }
            await loadSessions(clearsError: selectedSessionID ?? sessionID == sessionID)
            // Nothing is open after a restart. A message already being typed keeps its place.
            if selectedSessionID == nil, draft.isEmpty, !isSending { await select(sessionID) }
            guard selectedSessionID == sessionID else {
                if case .closed = settled { ended[sessionID] = EndedReply(status: .failed, problem: cutOff) }
                return
            }
            await reloadHistory()
            notice = nil
            if case .closed = settled { errorMessage = cutOff }
        }
    }

    #if BT_DIAGNOSTICS
    private func finishDiagnosticTurn(of reply: Reply, _ status: DiagnosticTurnStatus) {
        guard let id = reply.diagnosticTurnID else { return }
        DiagnosticsRecorder.shared.finish(turnID: id, status: status)
        reply.diagnosticTurnID = nil
    }
    #endif
}
