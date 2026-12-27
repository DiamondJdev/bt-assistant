import SwiftUI

/// A temporary chat in place of the thread, made of the same parts. Its title, its box and its row in the list say what it is.
struct TemporaryChatPane: View {
    @Bindable var temporary: TemporaryChat
    let store: AppStore
    let chat: ChatModel
    let router: Mac11Router
    @State private var reader = ReaderPlace()

    var body: some View {
        VStack(spacing: 0) {
            ChatTitleBar(title: "Temporary chat", note: ["Not saved", ChatText.count(temporary.turns)].compactMap(\.self).joined(separator: " · "), isTemporary: true) {
                Button("Close and discard") { temporary.close() }.buttonStyle(.mac11(.ghost))
                    .alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + 5 }
            }
            ScrollViewReader { proxy in
                ScrollView { TemporaryThread(temporary: temporary, store: store).keeps(reader) }
                    .modifier(FollowsTemporaryThread(temporary: temporary, proxy: proxy, reader: reader))
                    .onChange(of: temporary.editing?.id) { if let id = temporary.editing?.id { proxy.scrollTo(id) } }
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
            if temporary.editing != nil {
                WaitingDraft(text: temporary.draft)
            } else {
                ConversationComposer(
                    text: $temporary.draft, placeholder: "Message BT, without saving…",
                    problem: temporary.problem ?? (temporary.isSending ? "BT is still answering." : nil), focusID: "temporary",
                    stop: temporary.isSending ? { Task { await temporary.stop() } } : nil,
                    send: { Task { await temporary.send() } }
                )
            }
            ComposerTray(chat: chat, router: router, temporary: temporary)
        }
        .padding(.horizontal, 32)
        .padding(.bottom, 16)
    }
}

/// A modifier, so the reply arriving doesn't draw the thread again.
private struct FollowsTemporaryThread: ViewModifier {
    let temporary: TemporaryChat
    let proxy: ScrollViewProxy
    let reader: ReaderPlace

    func body(content: Content) -> some View {
        content.onChange(of: [temporary.streamingText, temporary.turns.last?.id, temporary.errorMessage], initial: true) { old, new in
            // Opening the chat and sending a message go to the end, wherever the reader was.
            if old == new || (old[0] == nil && new[0] != nil) { reader.isAtEnd = true }
            guard reader.isAtEnd else { return }
            proxy.scrollTo("bottom", anchor: .bottom)
        }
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
                if let time = ChatText.timeLabel(before: index, in: turns, now: store.minute, calendar: store.calendar) {
                    Text(time).mac11(.small).foregroundStyle(.mac11(.muted)).frame(maxWidth: .infinity)
                }
                if turn.id == temporary.editing?.id {
                    editor
                } else {
                    ChatMessageRow {
                        ChatBubble(text: turn.text, isOwner: turn.role == "user", note: nil, isTemporary: true)
                    } actions: { actions(turn).shows($0) }
                }
            }
            if temporary.isSending { ArrivingReply(text: { temporary.streamingText }) }
            if let error = temporary.errorMessage { ChatProblem(text: error) {} }
            Color.clear.frame(height: 1).id("bottom")
        }
        .padding(.horizontal, 32)
        .padding(.vertical, 24)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var editor: some View {
        MessageEditor(
            text: Bindable(temporary).edited,
            note: "Sending this edit replaces the reply and removes later messages from this chat.",
            problem: temporary.isSending ? "BT is still answering." : temporary.canSendEdit ? nil : MessageEditor.unchanged,
            cancel: temporary.cancelEdit, send: { Task { await temporary.sendEdit() } }
        )
    }

    /// As in a saved chat, without versions and copies.
    private func actions(_ turn: ChatTurn) -> some View {
        HStack(spacing: 0) {
            if turn.role == "user" { TurnAction("Edit", icon: "pencil", isOff: !temporary.canAct) { temporary.edit(turn) } }
            TurnAction("Ask again", icon: "arrow.clockwise", isOff: !temporary.canAct) { Task { await temporary.askAgain(turn) } }
        }
        .frame(maxWidth: .infinity, alignment: turn.role == "user" ? .trailing : .leading)
    }

    private var about: some View {
        let provider = BTLive.providerName(temporary.answering) ?? temporary.answering
        return VStack(spacing: 12) {
            Image(systemName: "timer")
                .font(.system(size: 32))
                .frame(width: 80, height: 80)
                .overlay(Circle().strokeBorder(.mac11(.muted), style: .temporary))
                .padding(.bottom, 12)
                .accessibilityHidden(true)
            Text("This chat won't be saved").mac11(.head).accessibilityAddTraits(.isHeader)
            Text("BT forgets it when you close it or quit. It can't use your calendar, memories, other chats or tools here.")
                .mac11(.read).fixedSize(horizontal: false, vertical: true)
            Text("\(provider) still receives your messages and may keep its own copy, under your privacy settings with them.")
                .mac11(.body).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true)
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: 460)
        .frame(maxWidth: .infinity)
        .padding(.top, 80)
    }
}
