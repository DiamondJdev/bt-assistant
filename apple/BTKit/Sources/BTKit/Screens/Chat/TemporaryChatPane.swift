import SwiftUI

/// A temporary chat in place of the thread, made of the same parts. Its title, its box and its row in the list say what it is.
struct TemporaryChatPane: View {
    @Bindable var temporary: TemporaryChat
    let store: AppStore
    let chat: ChatModel
    let router: Mac11Router

    var body: some View {
        VStack(spacing: 0) {
            ChatTitleBar(title: "Temporary chat", note: ["Not saved", ChatText.count(temporary.turns)].compactMap(\.self).joined(separator: " · ")) {
                Button("Close and discard") { temporary.close() }.buttonStyle(.mac11(.ghost))
                    .alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + 5 }
            }
            ScrollViewReader { proxy in
                ScrollView { TemporaryThread(temporary: temporary, store: store) }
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
            ComposerTray(chat: chat, router: router, temporary: temporary)
        }
        .padding(.horizontal, 32)
        .padding(.bottom, 16)
    }
}

/// Apart from its scroll view, so it can be drawn offscreen.
struct TemporaryThread: View {
    let temporary: TemporaryChat
    let store: AppStore

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            let turns = temporary.turns
            if turns.isEmpty { about }
            ForEach(Array(turns.enumerated()), id: \.element.id) { index, turn in
                if let time = ChatText.timeLabel(before: index, in: turns, now: store.now, calendar: store.calendar) {
                    Text(time).mac11(.small).foregroundStyle(.mac11(.muted)).frame(maxWidth: .infinity)
                }
                ChatBubble(text: turn.text, isOwner: turn.role == "user", note: nil)
            }
            if let text = temporary.streamingText {
                let shows = ChatText.hasSomethingToShow(text)
                ChatActivityView(steps: [], isThinking: !shows)
                if shows { ChatBubble(text: text, isOwner: false, note: nil) }
            }
            if let error = temporary.errorMessage { ChatProblem(text: error) {} }
            Color.clear.frame(height: 1).id("bottom")
        }
        .padding(.horizontal, 32)
        .padding(.vertical, 24)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private var about: some View {
        let provider = BTLive.providerName(temporary.answering) ?? temporary.answering
        Text("Ask BT anything. It forgets this chat when you close it or quit.").mac11(.read).foregroundStyle(.mac11(.muted))
        Text("BT can't use your calendar, memories, other chats or tools here. \(provider) still receives your messages and may keep its own copy, under your privacy settings with them.")
            .mac11(.body).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: 620, alignment: .leading)
    }
}
