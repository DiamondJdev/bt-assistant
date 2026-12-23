import SwiftUI

/// A temporary chat in place of the thread. It looks different all the way down, so it's never taken for a saved one.
struct TemporaryChatPane: View {
    @Bindable var temporary: TemporaryChat
    let chat: ChatModel

    var body: some View {
        VStack(spacing: 0) {
            header
            ScrollViewReader { proxy in
                ScrollView { TemporaryThread(temporary: temporary) }
                    .onAppear { proxy.scrollTo("bottom", anchor: .bottom) }
                    .onChange(of: [temporary.turns.last?.id, temporary.streamingText, temporary.errorMessage]) {
                        proxy.scrollTo("bottom", anchor: .bottom)
                    }
            }
            .frame(maxHeight: .infinity)
            composer
        }
        .task { await chat.loadLocalProviders() }
    }

    private var header: some View {
        HStack(spacing: 12) {
            Image(systemName: "timer").foregroundStyle(.mac11(.muted)).accessibilityHidden(true)
            Text("Temporary chat").mac11(.title).accessibilityAddTraits(.isHeader)
            Text("Not saved").mac11(.meta).foregroundStyle(.mac11(.muted))
            Spacer(minLength: 0)
            Button("Close and discard") { temporary.close() }.buttonStyle(.mac11(.secondary))
        }
        .padding(.horizontal, 32)
        .padding(.vertical, 16)
        .overlay(alignment: .bottom) { DashedLine() }
    }

    private var composer: some View {
        VStack(spacing: 0) {
            if let note = temporary.problem ?? temporary.notice {
                Text(note).mac11(.meta).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 12).padding(.bottom, 8)
            }
            ConversationComposer(
                text: $temporary.draft, placeholder: "Message BT, without saving…",
                problem: temporary.problem ?? (temporary.isSending ? "BT is still answering." : nil), focusID: "temporary",
                stop: temporary.isSending ? { Task { await temporary.stop() } } : nil,
                send: { Task { await temporary.send() } }
            )
            HStack { modelMenu; Spacer() }.padding(.top, 4)
        }
        .padding(.horizontal, 32)
        .padding(.bottom, 16)
    }

    private var modelMenu: some View {
        let choice = temporary.choice
        let name = choice.map { choice in
            chat.models(of: choice.provider).value?.first { $0.id == choice.model }?.name ?? choice.model
        } ?? "No model"
        return Menu {
            ForEach(ChatModel.directProviders, id: \.self) { provider in
                Section(BTLive.providerName(provider) ?? provider) {
                    if let problem = temporary.problem(of: provider) {
                        Text(problem)
                    } else {
                        ForEach(chat.models(of: provider).value ?? [], id: \.id) { model in
                            Button(model.name) { temporary.pick(model: model.id, of: provider) }
                        }
                    }
                }
            }
        } label: {
            Text(name)
        }
        .menuStyle(.button)
        .buttonStyle(.mac11(.ghost))
        .fixedSize()
        .help("Choose a model for this chat")
        .accessibilityLabel("Model, \(name)")
    }
}

/// Apart from its scroll view, so it can be drawn offscreen.
struct TemporaryThread: View {
    let temporary: TemporaryChat

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            about
            ForEach(temporary.turns) { ChatBubble(text: $0.text, isOwner: $0.role == "user", note: nil) }
            if let text = temporary.streamingText {
                if ChatText.hasSomethingToShow(text) {
                    ChatBubble(text: text, isOwner: false, note: nil)
                } else {
                    Text("Thinking…").mac11(.meta).foregroundStyle(.mac11(.muted))
                }
            }
            if let error = temporary.errorMessage {
                Label(error, systemImage: "exclamationmark.triangle")
                    .mac11(.body).foregroundStyle(.mac11(.warn)).fixedSize(horizontal: false, vertical: true)
            }
            Color.clear.frame(height: 1).id("bottom")
        }
        .padding(.horizontal, 32)
        .padding(.vertical, 24)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var about: some View {
        let provider = temporary.choice.flatMap { BTLive.providerName($0.provider) } ?? "The provider"
        return VStack(alignment: .leading, spacing: 8) {
            Text("BT forgets this chat when you close it or quit.")
                .mac11(.body, semibold: true)
            Text("It isn't saved or remembered, and BT can't use your calendar, memories, other chats or tools here.")
            Text("\(provider) still receives your messages and may keep its own copy, under your privacy settings with them.")
        }
        .mac11(.meta)
        .foregroundStyle(.mac11(.muted))
        .fixedSize(horizontal: false, vertical: true)
        .padding(16)
        .frame(maxWidth: 620, alignment: .leading)
        .overlay(
            RoundedRectangle(cornerRadius: Mac11.Radius.decisionCard, style: .continuous)
                .strokeBorder(.mac11(.edge), style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
        )
    }
}

private struct DashedLine: View {
    var body: some View {
        GeometryReader { space in
            Path { $0.move(to: .zero); $0.addLine(to: CGPoint(x: space.size.width, y: 0)) }
                .stroke(.mac11(.edge), style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
        }
        .frame(height: 1)
    }
}
