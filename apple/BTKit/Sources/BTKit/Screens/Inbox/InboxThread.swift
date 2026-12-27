import SwiftUI

/// The conversation about one pitch. It's an ordinary chat, so the first reply also puts it in Chat.
struct InboxThread: View {
    let store: AppStore
    let chat: ChatModel
    let inbox: InboxModel
    let router: Mac11Router
    let pitchID: String
    @State private var visit: InboxVisit?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let pitch = inbox.pitches.first { $0.id == pitchID }
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Text(pitch?.title ?? "Conversation").mac11(.head).lineLimit(1).accessibilityAddTraits(.isHeader)
                if let pitch {
                    Text(pitch.needsOwner ? "Waiting on you" : pitch.isResolved ? "Done" : "Working")
                        .mac11(.meta).foregroundStyle(.mac11(pitch.needsOwner ? .warn : .muted))
                }
                Spacer(minLength: 0)
                if hasReply {
                    Button("Open in Chat") {
                        dismiss()
                        router.open(.chat(sessionID: pitchID))
                    }
                    .buttonStyle(.mac11(.ghost))
                }
                Button { dismiss() } label: { Image(systemName: "xmark") }
                    .buttonStyle(.mac11(.ghost)).keyboardShortcut(.cancelAction).accessibilityLabel("Close")
            }
            .padding(.leading, 24).padding(.trailing, 12)
            .frame(height: 60)
            .overlay(alignment: .bottom) { Rectangle().fill(.mac11(.line)).frame(height: 1) }
            if chat.selectedSessionID == pitchID { ChatMessages(store: store, chat: chat, router: nil) } else { Spacer() }
            composer
        }
        .frame(width: 860, height: 620)
        .background(.mac11(.panel))
        .foregroundStyle(.mac11(.ink))
        .mac11(.body)
        .tint(.mac11(.act))
        .preferredColorScheme(.dark)
        .task {
            let visit = InboxVisit(chat: chat, pitchID: pitchID)
            self.visit = visit
            await visit.begin()
            await chat.loadLocalProviders()
        }
        .onDisappear {
            router.pickerOwnsDigits = false
            Task { [visit] in await visit?.end() }
        }
    }

    private var hasReply: Bool { chat.selectedSessionID == pitchID && chat.turns.contains { $0.role == "user" } }

    private var composer: some View {
        let isElsewhere = chat.isSending && chat.streamingText == nil
        return VStack(alignment: .leading, spacing: 8) {
            if let note = isElsewhere ? "BT is still answering in another conversation." : hasReply ? chat.notice : "Your first reply adds this conversation to Chat." {
                Text(note).mac11(.meta).foregroundStyle(.mac11(.muted))
            }
            VStack(spacing: 0) {
                ConversationComposer(
                    text: Bindable(chat).draft, chat: chat, placeholder: chat.asks.isEmpty ? "Reply to BT…" : ChatText.answerWithWords,
                    problem: !chat.asks.isEmpty ? chat.answerProblem : chat.isSending ? "BT is still answering." : chat.selectedSessionID == pitchID ? chat.filesProblem : "Loading this conversation…",
                    focusID: pitchID, stop: chat.canStop ? { Task { await chat.stop() } } : nil, send: send
                )
                ComposerTray(chat: chat, router: router)
            }
        }
        .padding(.horizontal, 32).padding(.bottom, 16)
    }

    // Return in the box sends too, so check here that it goes to this conversation.
    private func send() {
        guard chat.selectedSessionID == pitchID else { return }
        Task { await chat.send() }
    }
}

/// Chat has one conversation and one draft at a time. This borrows it for a pitch and puts back what was there.
@MainActor
final class InboxVisit {
    private let chat: ChatModel
    private let pitchID: String
    private let before: String?
    private let draft: ChatDraft

    init(chat: ChatModel, pitchID: String) {
        (self.chat, self.pitchID) = (chat, pitchID)
        chat.leaveEdit(forAnotherChat: true)
        (before, draft) = (chat.selectedSessionID, chat.currentDraft)
    }

    func begin() async {
        guard before != pitchID else { return }
        chat.draftBeforeVisit = draft
        chat.currentDraft = ChatDraft()
        await chat.select(pitchID)
    }

    /// Without a reply the pitch isn't a chat yet, so Chat goes back to what it was showing.
    func end() async {
        chat.leaveEdit(forAnotherChat: true)
        let draft = chat.draftBeforeVisit ?? draft  // a message that failed meanwhile is in it
        chat.draftBeforeVisit = nil  // first, or it's saved twice when it goes back in the box
        guard before != pitchID else { return }
        // Another chat was opened over this one, or the pitch is one now: the box keeps what's in it, with the draft.
        if chat.selectedSessionID != pitchID || chat.isSending || chat.turns.contains(where: { $0.role == "user" }) {
            chat.currentDraft = chat.currentDraft.joined(with: draft)
            return
        }
        chat.currentDraft = draft
        await chat.select(before)
    }
}
