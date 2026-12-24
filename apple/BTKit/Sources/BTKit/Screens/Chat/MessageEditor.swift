import SwiftUI

/// A message being changed where it stands, in place of its bubble.
struct MessageEditor: View {
    @Binding var text: String
    /// Whose files it has. Nil where a message can't have any.
    var chat: ChatModel?
    /// What sending does to the rest of the conversation: in short, and behind the info button.
    let note: String
    let details: String
    /// Why it can't be sent now. Nil when it can.
    let problem: String?
    let cancel: () -> Void
    let send: () -> Void
    @State private var isExplaining = false
    @FocusState private var focused: Bool

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.xl, style: .continuous)
        VStack(alignment: .leading, spacing: 12) {
            if let chat { ComposerFileRow(chat: chat) }
            TextField("Message BT…", text: $text, axis: .vertical)
                .textFieldStyle(.plain)
                .mac11(.read)
                .lineSpacing(4)
                .lineLimit(1...12)
                .focused($focused)
                .onSubmit { if problem == nil { send() } }
                .accessibilityLabel("Edit message")
            HStack(spacing: 8) {
                Text(note).mac11(.meta).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if let chat { AttachButton(chat: chat) }
                Button { isExplaining = true } label: { Image(systemName: "info.circle") }
                    .buttonStyle(.mac11(.ghost))
                    .accessibilityLabel("What sending this edit does")
                    .popover(isPresented: $isExplaining, arrowEdge: .bottom) {
                        Text(details).mac11(.body).fixedSize(horizontal: false, vertical: true).frame(width: 280).padding(16)
                    }
                Button("Cancel", action: cancel).buttonStyle(.mac11(.secondary)).keyboardShortcut(.cancelAction)
                Button("Send", action: send).buttonStyle(.mac11(.primary)).disabled(problem != nil).help(problem ?? "Send this edit")
            }
            if let chat { FilesProblem(chat: chat) }
        }
        .padding(16)
        .background(.mac11(.raise), in: shape)
        .overlay(shape.strokeBorder(.mac11(.edge)))
        .modifier(TakesFiles(chat: chat, isFocused: focused))
        .accessibilityElement(children: .contain)
        .frame(maxWidth: 620)
        .frame(maxWidth: .infinity, alignment: .trailing)
        .takesKeyboard($focused, id: "edit")
    }

    static let unchanged = "Change the message first."
}

/// Chat's editor, apart from the thread so that typing redraws only this.
struct ChatMessageEditor: View {
    let chat: ChatModel

    var body: some View {
        MessageEditor(
            text: Bindable(chat).draft, chat: chat,
            note: "Sending this edit starts a new version from here. The old one stays.",
            details: "Your old message, its reply and everything after them stay in the old version. The arrows under the message switch between versions. "
                + "Anything BT already did, such as a change you accepted, stays done.",
            problem: chat.isSending ? "BT is still answering." : chat.filesProblem ?? (chat.canSendEdit ? nil : MessageEditor.unchanged),
            cancel: chat.cancelEdit, send: { Task { await chat.send() } }
        )
    }
}

/// In place of the main box during an edit: what was typed there, until it's needed again.
struct WaitingDraft: View {
    let text: String

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 14, style: .continuous)
        Text(text.isEmpty ? "Send or cancel your edit first" : text)
            .mac11(.read).foregroundStyle(.mac11(.muted)).lineLimit(8)
            .frame(maxWidth: .infinity, minHeight: 30, alignment: .leading)
            .padding(12)
            .background(.mac11(.panel), in: shape)
            .overlay(shape.strokeBorder(.mac11(.edge)))
            .accessibilityElement()
            .accessibilityLabel(text.isEmpty ? "Send or cancel your edit first" : "Your draft, waiting for the edit: \(text)")
    }
}
