import SwiftUI

/// The message that goes out after the reply, last in the conversation. Dashed, because it isn't sent yet.
struct QueuedMessage: View {
    let next: FollowUp
    let chat: ChatModel

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.xl, style: .continuous)
        let isEditing = chat.isEditingFollowUp
        VStack(alignment: .trailing, spacing: 4) {
            if !next.files.isEmpty { SentFileRow(files: next.files, chat: chat) }
            Text(next.text)
                .mac11(.read, weight: 500)
                .lineSpacing(4)
                .foregroundStyle(.mac11(.muted))
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .overlay { shape.strokeBorder(.mac11(isEditing ? .act : .edge), style: .temporary) }
            HStack(spacing: 4) {
                if isEditing {
                    Text("Editing in the box").mac11(.meta).foregroundStyle(.mac11(.muted))
                    Button("Cancel") { chat.cancelFollowUpEdit() }.keyboardShortcut(.cancelAction)
                } else {
                    if chat.canSendFollowUp {
                        Button { Task { await chat.sendFollowUpNow() } } label: { Label("Send now", systemImage: "arrow.up") }
                            .help("Send now (⇧⌘↩ with an empty box)")
                    }
                    Button { chat.editFollowUp() } label: { Image(systemName: "pencil") }
                        .disabled(chat.editing != nil)
                        .help("Edit in the box (⌥↑)").accessibilityLabel("Edit queued message")
                    Button { chat.removeFollowUp() } label: { Image(systemName: "xmark") }
                        .help("Remove from queue").accessibilityLabel("Remove queued message")
                }
            }
            .buttonStyle(.mac11(.ghost))
        }
        // Names the group, not the text, as in `ChatBubble`.
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Queued message, not sent")
        .frame(maxWidth: 620, alignment: .trailing)
        .frame(maxWidth: .infinity, alignment: .trailing)
    }
}

extension ComposerAction {
    var icon: String {
        switch self {
        case .send: "arrow.up"
        case .queue: "text.badge.plus"
        case .update: "checkmark"
        case .resume: "play.fill"
        }
    }

    var name: String {
        switch self {
        case .send: "Send"
        case .queue: "Queue message"
        case .update: "Update queued message"
        case .resume: "Resume"
        }
    }
}

extension ChatModel {
    /// What the empty box asks for, when that isn't just a message.
    var placeholder: String? {
        // A message then says no, and what to do instead.
        if !asks.isEmpty, !isEditingFollowUp { return ChatText.answerWithWords }
        return running != nil && !isEditingFollowUp ? "Write a follow-up…" : nil
    }

    /// Why the button beside the box does nothing now.
    var composerProblem: String? {
        switch composerAction {
        case .send: asks.isEmpty ? (busyNote ?? (isSending ? "BT is still answering." : filesProblem)) : answerProblem
        case .queue: queueProblem ?? filesProblem
        case .update: filesProblem
        case .resume: nil
        }
    }

    /// Changes when an edit takes the box or leaves it, so the box takes the keyboard.
    func boxFocus(_ id: String) -> String { isEditingFollowUp ? "\(id) queued" : id }
}
