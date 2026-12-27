import SwiftUI

/// The message box in Chat and for Inbox replies: only the message, Attach and Send.
struct ConversationComposer: View {
    @Binding var text: String
    /// Whose draft takes the files. Nil in a temporary chat, which takes none.
    var chat: ChatModel?
    var placeholder = "Message BT…"
    /// Why nothing can be sent now. The text stays.
    var problem: String?
    /// The box takes the keyboard whenever this changes. Nil leaves the keyboard alone.
    var focusID: String?
    var action = ComposerAction.send
    var stop: (() -> Void)?
    /// Set where the message can go to Firefly instead.
    var inbox: InboxModel?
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
                // While BT answers, an empty box has nothing to queue.
                if stop == nil || chat == nil || action == .update || !text.allSatisfy(\.isWhitespace) {
                    Button(action: send) { Image(systemName: action.icon) }
                        .buttonStyle(.mac11(.primary))
                        .disabled(problem != nil || (action != .resume && text.allSatisfy(\.isWhitespace)))
                        .help(problem ?? action.name)
                        .accessibilityLabel(action.name)
                }
                if let inbox, let chat { SendMenu(inbox: inbox, chat: chat) }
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

/// Under Chat's box: who answers, how hard it thinks, what it may do with files, and how full the conversation is.
struct ComposerTray: View {
    let chat: ChatModel
    let router: Mac11Router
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
            if temporary == nil {
                Rectangle().fill(.mac11(.line)).frame(width: 1, height: 16).padding(.horizontal, 4)
                PermissionChip(chat: chat, router: router)
            }
            Spacer(minLength: 8)
            if temporary == nil, chat.offersCompaction {
                Button { Task { await chat.compact() } } label: { Label("Compact", systemImage: "arrow.down.right.and.arrow.up.left") }
                    .buttonStyle(.mac11(.ghost))
                    .disabled(chat.isSending)
                    .help("Have \(BTLive.providerName(chat.answering) ?? chat.answering) work from a summary of this conversation. Every message stays here.")
            }
            if let use = picks.contextUse { ContextRing(use: use, model: model?.name) }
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
            Picker("Reasoning", selection: Binding(get: { current }, set: picks.pick(effort:))) {
                Text(ChatText.defaultEffort(of: model)).tag(String?.none)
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
}

/// Fills as the conversation nears what the model can hold. Clicking it gives the numbers.
private struct ContextRing: View {
    let use: ContextUse
    let model: String?
    @State private var isOpen = false

    var body: some View {
        let share = use.fraction.formatted(.percent.precision(.fractionLength(0)))
        let hue: Mac11.Hue = use.fraction >= 0.8 ? .warn : .ink
        Button { isOpen.toggle() } label: {
            ZStack {
                Circle().stroke(.mac11(.edge), lineWidth: 2)
                Circle().trim(from: 0, to: use.fraction).stroke(.mac11(hue), style: StrokeStyle(lineWidth: 2, lineCap: .round)).rotationEffect(.degrees(-90))
            }
            .frame(width: 14, height: 14)
        }
        .buttonStyle(.mac11(.ghost))
        .help("Context: \(share) full")
        .accessibilityLabel("Context, \(share) full")
        .popover(isPresented: $isOpen, arrowEdge: .top) {
            VStack(alignment: .leading, spacing: 8) {
                Text("Context").mac11(.body, semibold: true)
                Text("\(ContextUse.tokens(use.used)) of \(ContextUse.tokens(use.window)) tokens · \(share) full").monospacedDigit()
                Capsule().fill(.mac11(.edge)).frame(height: 4).overlay(alignment: .leading) {
                    GeometryReader { space in Capsule().fill(.mac11(hue)).frame(width: space.size.width * use.fraction) }
                }
                Text("What \(model ?? "the model") holds of this conversation, as of the last reply.")
                    .foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true)
            }
            .mac11(.meta)
            .foregroundStyle(.mac11(.ink))
            .frame(width: 260, alignment: .leading)
            .padding(16)
            .background(.mac11(.raise))
            .preferredColorScheme(.dark)
        }
    }
}
