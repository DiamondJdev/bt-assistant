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
            Label("On Firefly", systemImage: "server.rack").mac11(.small).foregroundStyle(.mac11(.muted))
            Text(job.instruction).mac11(.read, semibold: true).lineLimit(3)
            Label(status.label, systemImage: status.icon).mac11(.meta).foregroundStyle(.mac11(status.hue))
                .fixedSize(horizontal: false, vertical: true)
            if !inbox.isCurrent {
                note(InboxText.jobAge(inbox.lastHeard, now: store.minute, calendar: store.calendar))
            } else if inbox.problem?.about == job.id, let text = inbox.problem?.text {
                note(text)
            }
            HStack(spacing: 8) {
                if job.canCancel {
                    Button("Cancel job") { Task { await inbox.cancel(job) } }
                        .buttonStyle(.mac11(.secondary)).disabled(!inbox.canDecide)
                        .help(inbox.isCurrent ? "" : "Firefly has to be connected before you can cancel.")
                }
                actions
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.mac11(.panel), in: shape)
        .overlay(shape.strokeBorder(.mac11(.edge)))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Firefly job")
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

/// Beside Send: hands the draft to Firefly instead. Ordinary messages stay on this Mac.
struct SendMenu: View {
    let inbox: InboxModel
    let chat: ChatModel

    var body: some View {
        let problem = chat.delegationProblem(inbox)
        if inbox.isSending {
            ProgressView().controlSize(.small).frame(width: 30, height: 30).help(problem ?? "Sending to Firefly")
                .accessibilityLabel("Sending to Firefly")
        } else {
            menu(problem)
        }
    }

    private func menu(_ problem: String?) -> some View {
        Menu {
            Section(problem ?? "Works by itself, even while this Mac sleeps, and answers here") {
                Button { Task { await chat.delegate(to: inbox) } } label: { Label("Send to Firefly", systemImage: "server.rack") }
                    .disabled(problem != nil)
            }
        } label: { Image(systemName: "chevron.down") }
            .menuStyle(.button)
            .menuIndicator(.hidden)
            .buttonStyle(.mac11(.ghost))
            .fixedSize()
            .help("Other ways to send")
            .accessibilityLabel("Other ways to send")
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
        if draft.allSatisfy(\.isWhitespace) { return "Write what Firefly should do, then send it here." }
        if editing != nil { return "Finish editing the message first." }
        if isEditingFollowUp { return "Finish editing the queued message first." }
        // A job reads the files of the messages before it.
        if !draftFiles.isEmpty { return "Send the files in a message first. Firefly can read them after that." }
        if isSending { return "BT is still answering." }
        if selectedSessionID != nil {
            if turns.isEmpty { return "Loading this conversation…" }
            // Until the server has the last message, a job can't be told to read up to it.
            if turns.last?.branchID == nil { return "BT is still saving the last reply." }
        }
        if !inbox.isCurrent { return "Firefly isn't answering." }
        if inbox.isChecking { return "BT is checking whether your last request arrived." }
        return inbox.canDecide ? nil : "BT is still sending your last request."
    }

    /// The draft stays until Firefly has it. From a new chat, the job opens the conversation.
    func delegate(to inbox: InboxModel) async {
        guard delegationProblem(inbox) == nil else { return }
        let (written, shown) = (draft, view)
        await inbox.delegate(
            written.trimmingCharacters(in: .whitespacesAndNewlines), sessionID: selectedSessionID ?? "",
            branchID: selectedSessionID == nil ? DirectRequest.mainBranch : branchID ?? DirectRequest.mainBranch,
            turnID: selectedSessionID == nil ? "" : turns.last?.id ?? "", provider: answering
        ) { [weak self] opened in
            guard let self else { return }
            if draft == written { draft = "" }
            guard let opened, selectedSessionID == nil, view == shown else { return }
            Task {
                await self.select(opened)
                await self.loadSessions()
            }
        }
    }
}
