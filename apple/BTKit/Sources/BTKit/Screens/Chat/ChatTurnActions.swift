import SwiftUI

/// Under a message: which version of it this is, and what can be done with it.
struct ChatTurnActions: View {
    let turn: ChatTurn
    let chat: ChatModel
    let router: Mac11Router

    var body: some View {
        // Nothing until the server has the message.
        if let branch = turn.branchID, chat.direct != nil {
            HStack(spacing: 0) {
                if let pages = VersionPages(turn.alternatives ?? [], showing: branch) { pager(pages) }
                if turn.role == "user" {
                    TurnAction("Edit", icon: "pencil", isOff: !canReplace) { chat.edit(turn) }
                }
                if chat.question(for: turn) != nil {
                    TurnAction("Ask again", icon: "arrow.clockwise", isOff: !canReplace) { Task { await chat.askAgain(turn) } }
                }
                TurnAction("Copy up to here into a new chat", icon: "arrow.triangle.branch", isOff: chat.isCopying) { Task { await fork() } }
            }
            .frame(maxWidth: .infinity, alignment: turn.role == "user" ? .trailing : .leading)
        }
    }

    private var canReplace: Bool { !chat.isSending && chat.editing == nil && chat.question(for: turn).map(chat.canReplace) == true }

    private func pager(_ pages: VersionPages) -> some View {
        HStack(spacing: 0) {
            TurnAction("Previous version", icon: "chevron.left", isOff: pages.previous == nil) { show(pages.previous) }
            Text(pages.label).mac11(.small).foregroundStyle(.mac11(.muted)).monospacedDigit()
                .accessibilityLabel("Version \(pages.label)")
            TurnAction("Next version", icon: "chevron.right", isOff: pages.next == nil) { show(pages.next) }
        }
    }

    private func show(_ branch: String?) {
        guard let branch else { return }
        Task { await chat.show(branch: branch) }
    }

    private func fork() async {
        guard let copy = await chat.fork(at: turn) else { return }
        router.open(.chat(sessionID: copy))
    }
}

/// One quiet button under a message.
struct TurnAction: View {
    let name: String
    let icon: String
    let isOff: Bool
    let run: () -> Void

    init(_ name: String, icon: String, isOff: Bool, _ run: @escaping () -> Void) {
        (self.name, self.icon, self.isOff, self.run) = (name, icon, isOff, run)
    }

    var body: some View {
        Button(action: run) { Image(systemName: icon) }
            .buttonStyle(.mac11(.ghost))
            .disabled(isOff)
            .help(name)
            .accessibilityLabel(name)
    }
}

/// Where one version of a message stands among the others. Nil when there is only one.
struct VersionPages: Equatable {
    let label: String
    let previous: String?
    let next: String?

    init?(_ branches: [String], showing branch: String) {
        guard branches.count > 1, let index = branches.firstIndex(of: branch) else { return nil }
        label = "\(index + 1) of \(branches.count)"
        previous = index > 0 ? branches[index - 1] : nil
        next = index + 1 < branches.count ? branches[index + 1] : nil
    }
}
