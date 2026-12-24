import SwiftUI

/// The message box on Home and in Chat, and for Inbox replies later: only text, Attach and Send.
struct ConversationComposer: View {
    @Binding var text: String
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
        HStack(alignment: .bottom, spacing: 8) {
            TextField(placeholder, text: $text, axis: .vertical)
                .textFieldStyle(.plain)
                .mac11(.read)
                .lineLimit(1...8)
                .focused($focused)
                .onSubmit(send)
                .accessibilityLabel("Message BT")
                .frame(minHeight: 30)
            Button {} label: { Image(systemName: "paperclip") }
                .buttonStyle(.mac11(.ghost))
                .disabled(true)
                .help("Attaching files isn't available yet")
                .accessibilityLabel("Attach, not available yet")
            if let stop {
                Button("Stop", action: stop).buttonStyle(.mac11(.secondary))
            }
            Button(action: send) { Image(systemName: "arrow.up") }
                .buttonStyle(.mac11(.primary))
                .disabled(problem != nil || text.allSatisfy(\.isWhitespace))
                .help(problem ?? "Send")
                .accessibilityLabel("Send")
        }
        .padding(12)
        .background(.mac11(.panel), in: shape)
        .overlay(shape.strokeBorder(.mac11(.edge)))
        .task(id: focusID) { if focusID != nil { focused = true } }
    }
}

/// Under Chat's box: who answers, how hard it thinks, and how full the conversation is.
struct ComposerTray: View {
    let chat: ChatModel
    let router: Mac11Router
    /// Set where the draft can go to Firefly instead.
    var inbox: InboxModel?

    var body: some View {
        let shape = UnevenRoundedRectangle(bottomLeadingRadius: 14, bottomTrailingRadius: 14, style: .continuous)
        HStack(spacing: 4) {
            ModelChip(chat: chat, router: router)
            if let model = chat.chosenModel, !model.efforts.isEmpty {
                Rectangle().fill(.mac11(.line)).frame(width: 1, height: 16).padding(.horizontal, 4)
                EffortChip(chat: chat, model: model)
            }
            Spacer(minLength: 8)
            if let inbox { SendToFireflyButton(inbox: inbox, chat: chat) }
            // Neither CLI says how much of the window is used, so there is no ring to fill.
            Text(chat.chosenModel?.context.map { "\($0 / 1000)k context" } ?? "Context not reported")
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
    let chat: ChatModel
    let model: RuntimeModel

    var body: some View {
        let current = chat.choice?.effort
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
        guard let choice = chat.choice else { return }
        chat.pick(ModelChoice(provider: choice.provider, model: choice.model, effort: effort))
    }
}
