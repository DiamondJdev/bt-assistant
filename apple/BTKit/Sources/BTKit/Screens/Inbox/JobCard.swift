import SwiftUI

/// One job: what was asked, how far it is, and the way to stop it. Chat and Inbox both show it.
struct JobCard<Actions: View>: View {
    let job: InboxJob
    let inbox: InboxModel
    let store: AppStore
    @ViewBuilder let actions: Actions

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.decisionCard, style: .continuous)
        let status = InboxText.status(job)
        VStack(alignment: .leading, spacing: 8) {
            Text("In the background").mac11(.small).foregroundStyle(.mac11(.muted))
            Text(job.instruction).mac11(.read, semibold: true).lineLimit(3)
            Label(status.label, systemImage: status.icon).mac11(.meta).foregroundStyle(.mac11(status.hue))
                .fixedSize(horizontal: false, vertical: true)
            if !inbox.isCurrent {
                note(InboxText.jobAge(inbox.lastHeard, now: store.now, calendar: store.calendar))
            } else if inbox.problem?.about == job.id, let text = inbox.problem?.text {
                note(text)
            }
            HStack(spacing: 8) {
                if job.canCancel {
                    Button("Cancel job") { Task { await inbox.cancel(job) } }
                        .buttonStyle(.mac11(.secondary)).disabled(!inbox.canDecide)
                        .help(inbox.isCurrent ? "" : "BT's server has to be connected before you can cancel.")
                }
                actions
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.mac11(.panel), in: shape)
        .overlay(shape.strokeBorder(.mac11(.edge)))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Background job")
    }

    private func note(_ text: String) -> some View {
        Text(text).mac11(.small).foregroundStyle(.mac11(.warn)).fixedSize(horizontal: false, vertical: true)
    }
}

/// A conversation's jobs until their results are in it, each with whatever it asks.
struct ChatJobs: View {
    let store: AppStore
    let inbox: InboxModel
    let chat: ChatModel

    var body: some View {
        let jobs = inbox.jobs.filter { $0.sessionID == chat.selectedSessionID }
        VStack(alignment: .leading, spacing: 12) {
            ForEach(jobs.filter { $0.resultTurnID == nil }) { job in
                JobCard(job: job, inbox: inbox, store: store) {
                    if let shown = chat.branchID, shown != job.branchID {
                        Button("Show its version") { Task { await chat.show(branch: job.branchID) } }.buttonStyle(.mac11(.ghost))
                    }
                }
                ForEach(inbox.questions(of: job)) { InboxCard(pitch: $0, inbox: inbox) }
            }
        }
        .frame(maxWidth: 620, alignment: .leading)
        // The feed says that a result is there. The conversation itself still has to be read.
        .task(id: Arrived(ids: chat.missing(from: jobs), isSending: chat.isSending)) {
            // A few tries: the request can fail, and a very old result is past what the server returns.
            for wait in [2, 10, 60] {
                guard !Task.isCancelled, !chat.isSending, !chat.missing(from: jobs).isEmpty else { return }
                await chat.reloadHistory()
                if !chat.missing(from: jobs).isEmpty { try? await Task.sleep(for: .seconds(wait)) }
            }
        }
    }

    private struct Arrived: Equatable { let ids: [String], isSending: Bool }
}

/// Hands the draft to Firefly. Ordinary messages stay on this Mac.
struct DelegateButton: View {
    let inbox: InboxModel
    let chat: ChatModel

    var body: some View {
        let problem = chat.delegationProblem(inbox)
        let note = inbox.problem?.about == chat.selectedSessionID ? inbox.problem?.text : nil
        HStack(spacing: 8) {
            if let note { Text(note).mac11(.meta).foregroundStyle(.mac11(.warn)) }
            Spacer(minLength: 0)
            Button { Task { await chat.delegate(to: inbox) } } label: {
                Label(inbox.isChecking ? "Checking…" : "Run in background", systemImage: "arrow.up.forward.app")
            }
            .buttonStyle(.mac11(.ghost))
            .disabled(problem != nil)
            .help(problem ?? "BT's server works on this apart from the conversation and adds the answer here")
        }
    }
}

extension ChatModel {
    /// Results the feed mentions that aren't on screen yet.
    func missing(from jobs: [InboxJob]) -> [String] {
        guard !turns.isEmpty else { return [] }  // still loading
        let shown = Set(turns.map(\.id))
        return jobs.filter { $0.branchID == branchID }.compactMap(\.resultTurnID).filter { !shown.contains($0) }
    }

    /// Why the draft can't be delegated now.
    func delegationProblem(_ inbox: InboxModel) -> String? {
        if draft.allSatisfy(\.isWhitespace) { return "Write what BT should do first." }
        if selectedSessionID == nil || turns.isEmpty { return "Start the conversation first, so the job has something to read." }
        if editing != nil { return "Finish editing the message first." }
        // Until the server has the last message, a job can't be told to read up to it.
        if isSending || turns.last?.branchID == nil { return "BT is still answering." }
        if !inbox.isCurrent { return "BT's server isn't answering." }
        return inbox.canDecide ? nil : "BT is still sending your last decision."
    }

    /// The draft stays until Firefly has it.
    func delegate(to inbox: InboxModel) async {
        guard delegationProblem(inbox) == nil, let sessionID = selectedSessionID, let branchID, let turn = turns.last else { return }
        let written = draft
        await inbox.delegate(
            written.trimmingCharacters(in: .whitespacesAndNewlines), sessionID: sessionID, branchID: branchID, turnID: turn.id, provider: answering
        ) { [weak self] in
            if self?.draft == written { self?.draft = "" }
        }
    }
}
