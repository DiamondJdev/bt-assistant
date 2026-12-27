import SwiftUI

/// A message and what can be done with it, which shows only while the pointer or the keyboard is on them.
struct ChatMessageRow<Content: View, Actions: View>: View {
    @ViewBuilder let content: Content
    @ViewBuilder let actions: (_ isPointedAt: Bool) -> Actions
    @State private var isHovering = false
    @FocusState private var isFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            content
            actions(isHovering || isFocused).focused($isFocused)
        }
        .onHover { isHovering = $0 }
    }
}

extension View {
    /// Not quite invisible, which would also hide it from VoiceOver.
    func shows(_ isShown: Bool) -> some View { opacity(isShown ? 1 : 0.011) }
}

/// Under a message: which version of it this is, and what can be done with it.
struct ChatTurnActions: View {
    let turn: ChatTurn
    let chat: ChatModel
    let router: Mac11Router
    /// The version's number shows either way.
    let isPointedAt: Bool

    var body: some View {
        // Nothing until the server has the message.
        if let branch = turn.branchID, chat.direct != nil {
            HStack(spacing: 0) {
                if let pages = VersionPages(turn.alternatives ?? [], showing: branch) { pager(pages) }
                HStack(spacing: 0) {
                    if turn.role == "user" {
                        TurnAction("Edit", icon: "pencil", isOff: !canReplace) { chat.edit(turn) }
                    }
                    if chat.question(for: turn) != nil {
                        TurnAction("Ask again", icon: "arrow.clockwise", isOff: !canReplace) { Task { await chat.askAgain(turn) } }
                    }
                    TurnAction("Copy up to here into a new chat", icon: "arrow.triangle.branch", isOff: chat.isCopying) { Task { await fork() } }
                }
                .shows(isPointedAt)
            }
            .frame(maxWidth: .infinity, alignment: turn.role == "user" ? .trailing : .leading)
        }
    }

    private var canReplace: Bool { !chat.isSending && chat.editing == nil && !chat.isEditingFollowUp && chat.question(for: turn).map(chat.canReplace) == true }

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
