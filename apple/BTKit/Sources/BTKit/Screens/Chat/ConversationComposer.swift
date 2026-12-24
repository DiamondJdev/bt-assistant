import SwiftUI

/// The message box on Home, in Chat and for Inbox replies: only the message, Attach and Send.
struct ConversationComposer: View {
    @Binding var text: String
    /// Whose draft takes the files. Nil on Home, where the message isn't Chat's yet.
    var chat: ChatModel?
    var placeholder = "Message BT…"
    /// Why nothing can be sent now. The text stays.
    var problem: String?
    /// The box takes the keyboard whenever this changes. Nil leaves the keyboard alone.
    var focusID: String?
    var stop: (() -> Void)?
    let send: () -> Void
    @FocusState private var focused: Bool

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 14, style: .continuous)
        VStack(alignment: .leading, spacing: 8) {
            if let chat { ComposerFileRow(chat: chat) }
            HStack(alignment: .bottom, spacing: 8) {
                TextField(placeholder, text: $text, axis: .vertical)
                    .textFieldStyle(.plain)
                    .mac11(.read)
                    .lineLimit(1...8)
                    .focused($focused)
                    .onSubmit(send)
                    .accessibilityLabel("Message BT")
                    .frame(minHeight: 30)
                AttachButton(chat: chat)
                if let stop {
                    Button("Stop", action: stop).buttonStyle(.mac11(.secondary))
                }
                Button(action: send) { Image(systemName: "arrow.up") }
                    .buttonStyle(.mac11(.primary))
                    .disabled(problem != nil || text.allSatisfy(\.isWhitespace))
                    .help(problem ?? "Send")
                    .accessibilityLabel("Send")
            }
            if let chat { FilesProblem(chat: chat) }
        }
        .padding(12)
        .background(.mac11(.panel), in: shape)
        .overlay(shape.strokeBorder(.mac11(.edge)))
        .modifier(TakesFiles(chat: chat, isFocused: focused))
        .takesKeyboard($focused, id: focusID)
    }
}

extension View {
    /// Gives a field the keyboard when it appears and whenever `id` changes. Nil leaves the keyboard alone.
    func takesKeyboard(_ focused: FocusState<Bool>.Binding, id: String?) -> some View {
        task(id: id) {
            guard id != nil else { return }
            focused.wrappedValue = true
            // When it takes the place of a field in use, macOS hands the keyboard to the next field only after this. Ask again.
            try? await Task.sleep(for: .milliseconds(100))
            guard !Task.isCancelled else { return }
            focused.wrappedValue = true
            // It selects all of its text then, and one key would replace a whole message.
            try? await Task.sleep(for: .milliseconds(50))
            guard !Task.isCancelled, focused.wrappedValue else { return }
            (NSApp.keyWindow?.firstResponder as? NSTextView)?.moveToEndOfDocument(nil)
        }
    }
}

/// Under Chat's box: who answers, how hard it thinks, and how full the conversation is.
struct ComposerTray: View {
    let chat: ChatModel
    let router: Mac11Router
    /// Set where the draft can go to Firefly instead.
    var inbox: InboxModel?
    /// Set for a temporary chat, which has its own pick and nothing to compact.
    var temporary: TemporaryChat?

    private var picks: any PicksModel { temporary ?? chat }

    var body: some View {
        let model = chat.model(for: picks.choice)
        let shape = UnevenRoundedRectangle(bottomLeadingRadius: 14, bottomTrailingRadius: 14, style: .continuous)
        HStack(spacing: 4) {
            ModelChip(chat: chat, picks: picks, router: router)
            if let model, !model.efforts.isEmpty {
                Rectangle().fill(.mac11(.line)).frame(width: 1, height: 16).padding(.horizontal, 4)
                EffortChip(picks: picks, model: model)
            }
            Spacer(minLength: 8)
            if let inbox { SendToFireflyButton(inbox: inbox, chat: chat) }
            if temporary == nil, chat.offersCompaction {
                Button { Task { await chat.compact() } } label: { Label("Compact", systemImage: "arrow.down.right.and.arrow.up.left") }
                    .buttonStyle(.mac11(.ghost))
                    .disabled(chat.isSending)
                    .help("Have \(BTLive.providerName(chat.answering) ?? chat.answering) work from a summary of this conversation. Every message stays here.")
            }
            // Neither CLI says how much of the window is used, so there is no ring to fill.
            Text(model?.context.map { "\($0 / 1000)k context" } ?? "Context not reported")
                .mac11(.meta)
                .foregroundStyle(.mac11(.muted))
                .lineLimit(1)
                .padding(.trailing, 8)
        }
        .padding(4)
        .background(.mac11(.bar), in: shape)
        .overlay(shape.strokeBorder(.mac11(.line)))
        .padding(.horizontal, 16)
    }
}

private struct EffortChip: View {
    let picks: any PicksModel
    let model: RuntimeModel

    var body: some View {
        let current = picks.choice?.effort
        Menu {
            Picker("Reasoning", selection: Binding(get: { current }, set: pick)) {
                Text(model.defaultEffort.map { "Model default (\(ChatText.effort($0)))" } ?? "Model default").tag(String?.none)
                ForEach(model.efforts, id: \.self) { Text(ChatText.effort($0)).tag(Optional($0)) }
            }
            .pickerStyle(.inline)
        } label: {
            Label(current.map(ChatText.effort) ?? "Default", systemImage: "gauge.with.dots.needle.50percent")
        }
        .menuStyle(.button)
        .menuIndicator(.hidden)
        .buttonStyle(.mac11(.ghost))
        .fixedSize()
        .help("Reasoning effort")
        .accessibilityLabel("Reasoning effort, \(current.map(ChatText.effort) ?? "model default")")
    }

    private func pick(_ effort: String?) {
        guard let choice = picks.choice else { return }
        picks.pick(ModelChoice(provider: choice.provider, model: choice.model, effort: effort))
    }
}
