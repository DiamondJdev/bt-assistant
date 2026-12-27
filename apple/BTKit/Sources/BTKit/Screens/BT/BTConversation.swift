import SwiftUI

/// Columns 2–3: the selected thread's messages over the composer.
struct BTConversation: View {
    @Bindable var store: AppStore
    @State private var reader = ReaderPlace()

    private var thread: ChatThread? { store.thread(store.selectedThreadID) }

    /// Server turns when live, else the selected sample thread.
    private var shown: [Message] {
        guard let chat = store.chat, store.btIsLive else { return thread?.messages ?? [] }
        return BTPerformance.measure(.messageTransform) {
            BTLive.messages(turns: chat.turns, streaming: chat.streamingText, now: store.minute)
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            messages
            BTComposer(store: store)
                .dashedEdges(right: false, bottom: false, top: true)
        }
    }

    private var messages: some View {
        let shown = shown
        return ScrollViewReader { proxy in
            ScrollView { messageList(shown).keeps(reader) }
                .defaultScrollAnchor(.bottom)
            // Text too, so a streaming reply keeps the bottom in view, unless the reader has scrolled up.
            .onChange(of: [
                store.selectedThreadID, store.chat?.selectedSessionID,
                shown.last?.id, shown.last?.text, store.chat?.pendingApprovals.last?.id,
            ]) { old, new in
                // Opening a chat and sending a message go to the end. A sent message brings the reply's own row at once.
                let isSent = old[2] != new[2] && (new[2] == BTLive.streamingID || !store.btIsLive)
                if isSent || old[0] != new[0] || old[1] != new[1] { reader.isAtEnd = true }
                guard reader.isAtEnd else { return }
                BTPerformance.measure(.scroll) { proxy.scrollTo("bottom", anchor: .bottom) }
            }
        }
    }

    private func messageList(_ messages: [Message]) -> some View {
        VStack(alignment: .leading, spacing: 22) {
            if messages.isEmpty { emptyState }
            ForEach(messages) { message in
                BTMessageView(store: store, message: message)
            }
            if let chat = store.chat, store.btIsLive {
                ForEach(chat.serverRequests) { BTRequestCard(request: $0, chat: chat) }
                ForEach(chat.pendingApprovals) { BTApprovalCard(approval: $0, chat: chat) }
                if let reason = chat.stuckTurn { BTStuckTurnRow(reason: reason, chat: chat) }
                if let error = chat.errorMessage { BTErrorRow(message: error, chat: chat) }
            }
            Color.clear.frame(height: 1).id("bottom")
        }
        .padding(.horizontal, 28)
        .padding(.vertical, 24)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var emptyState: some View {
        let live = store.btIsLive
        return VStack(alignment: .leading, spacing: 8) {
            if !live, let name = store.project(thread?.projectID)?.name {
                Text("Scoped to \(name)").monoLabel(color: .btAccentText)
            }
            if live, store.chat?.selectedSessionID != nil {
                // Its messages are on the way. When they don't come, the error below says so.
                if store.chat?.errorMessage == nil { Text("Loading this conversation…").foregroundStyle(Color.btMuted) }
            } else {
                Text(live ? "New conversation" : thread?.title ?? "New thread").interStyle(40, .medium, tracking: -0.045)
                Text("Start with a shortcut below, or just say what you need.").foregroundStyle(Color.btMuted)
            }
        }
        .padding(.vertical, 40)
    }
}

/// One message: a right-aligned ink bubble for the user, or BT's label, text, insight and cards.
struct BTMessageView: View {
    let store: AppStore
    let message: Message

    var body: some View {
        if message.role == .user {
            HStack {
                Spacer(minLength: 100)
                Text(message.text ?? "")
                    .font(.inter(17))
                    .lineSpacing(4)
                    .fixedSize(horizontal: false, vertical: true)
                    .foregroundStyle(Color.btInkOnDark)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 12)
                    .background(Color.btInk)
            }
        } else {
            VStack(alignment: .leading, spacing: 10) {
                Text("BT · \(BTFormat.clockWithPeriod(message.time, store.calendar))" + (message.provider.map { " · \($0)" } ?? ""))
                    .monoLabel()
                if let text = message.text {
                    Text(Self.markdown(text)).textSelection(.enabled).font(.inter(17)).lineSpacing(5).fixedSize(horizontal: false, vertical: true)
                }
                if let insight = message.insight { BTInsightCard(insight: insight, open: store.open) }
                if !message.resultCards.isEmpty {
                    LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8, alignment: .top), count: 2), alignment: .leading, spacing: 8) {
                        ForEach(message.resultCards) { BTResultCardView($0, open: store.open) }
                    }
                }
            }
            .padding(.trailing, 60)
        }
    }

    /// Markdown from the server: bold, code, links and fenced code blocks.
    static func markdown(_ text: String) -> AttributedString {
        MarkdownCache.text(text, style: "plain") {
            BTPerformance.measure(.markdown) {
                let parts = MarkdownPart.split(text).map { $0.isCode ? codeBlock($0.text) : InlineMarkdown.parse($0.text) }
                return parts.dropFirst().reduce(parts.first ?? AttributedString()) { $0 + AttributedString("\n") + $1 }
            }
        }
    }

    static func codeBlock(_ text: String) -> AttributedString {
        AttributedString(text, attributes: AttributeContainer().inlinePresentationIntent(.code))
    }
}

/// Parsed messages, so one that scrolls back into view, or is drawn again, isn't parsed again.
@MainActor
enum MarkdownCache {
    private final class Entry { let text: AttributedString; init(_ text: AttributedString) { self.text = text } }
    private static let entries: NSCache<NSString, Entry> = {
        let cache = NSCache<NSString, Entry>()
        cache.totalCostLimit = 2_000_000  // bytes of source, a few thousand messages
        return cache
    }()

    /// A chat that isn't saved mustn't outlive its closing in here.
    static func clear() { entries.removeAllObjects() }

    /// `make` must give the same answer for the same source and style.
    static func text(_ source: String, style: String, make: () -> AttributedString) -> AttributedString {
        let key = "\(style) \(source)" as NSString
        if let known = entries.object(forKey: key) { return known.text }
        let made = make()
        entries.setObject(Entry(made), forKey: key, cost: source.utf8.count)
        return made
    }
}

/// Big number, a sentence and a deep link, in a dashed box.
struct BTInsightCard: View {
    let insight: Insight
    let open: (DeepLink) -> Void

    var body: some View {
        HStack(alignment: .center, spacing: 18) {
            Text(insight.value).interStyle(44, .medium, tracking: -0.05).fixedSize()
            VStack(alignment: .leading, spacing: 6) {
                Text(insight.sentence).font(.inter(15)).lineSpacing(4).fixedSize(horizontal: false, vertical: true)
                if let link = insight.link {
                    Button(Self.label(link)) { open(link) }.buttonStyle(.monoLink)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 14)
        .overlay(Rectangle().strokeBorder(Color.btSubtle, style: StrokeStyle(lineWidth: 1, dash: BTMetrics.dash)))
    }

    static func label(_ link: DeepLink) -> String {
        switch link {
        case .code: "Open in Code →"
        case .calendar: "Open in Calendar →"
        case .focus: "Open Focus →"
        case .today: "Open Today →"
        case .bt: "Open thread →"
        }
    }
}

/// Shortcut chips and the "Tell BT…" field. Enter sends.
struct BTComposer: View {
    @Bindable var store: AppStore
    @FocusState private var focused: Bool

    static let chips = ["/block", "/remember", "/todo", "/status", "@code"]

    /// Puts `chip` in front of what was typed, in place of the chip already there.
    static func inserting(_ chip: String, in draft: String) -> String {
        let old = chips.first { draft.hasPrefix($0 + " ") }
        return chip + " " + draft.dropFirst(old.map { $0.count + 1 } ?? 0)
    }

    var body: some View {
        @Bindable var state = store.btScreen
        let draft = store.chat.flatMap { chat in store.btIsLive ? Bindable(chat).draft : nil } ?? $state.draft
        VStack(alignment: .leading, spacing: 10) {
            if let notice = liveChat?.notice {
                Text(notice).font(.mono(11)).foregroundStyle(Color.btMuted).accessibilityAddTraits(.isStaticText)
            }
            HStack(spacing: 6) {
                ForEach(Self.chips, id: \.self) { chip in
                    Button {
                        draft.wrappedValue = Self.inserting(chip, in: draft.wrappedValue)
                        focused = true
                    } label: {
                        Text(chip).font(.mono(11)).padding(.horizontal, 10).frame(height: 28)
                            .overlay(Rectangle().strokeBorder(Color.btLine, lineWidth: 1))
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Insert \(chip)")
                }
                if let chat = liveChat, let options = chat.switchOptions {
                    Spacer()
                    BTProviderMenu(chat: chat, options: options)
                }
            }
            HStack(spacing: 10) {
                TextField("Tell BT… try “/remember the lab is in room 210”", text: draft)
                    .textFieldStyle(.plain)
                    .interStyle(24, tracking: -0.02)
                    .focused($focused)
                    .onSubmit(send)
                    .accessibilityLabel("Message BT")
                if let chat = liveChat, chat.canStop {
                    Button("Stop") { Task { await chat.stop() } }.buttonStyle(.pill(.secondary))
                }
                Button(action: send) {
                    Image(systemName: "arrow.right")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(Color.btInkOnDark)
                        .frame(width: 44, height: 44)
                        .background(Circle().fill(Color.btInk))
                        .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .disabled(store.chat?.isSending == true && store.btIsLive)
                .accessibilityLabel("Send")
            }
            .padding(.bottom, 8)
            .overlay(alignment: .bottom) { Rectangle().fill(Color.btInk).frame(height: 1.5) }
        }
        .padding(.horizontal, 28)
        .padding(.top, 16)
        .padding(.bottom, 20)
        .task { await liveChat?.loadLocalProviders() }
    }

    private var liveChat: ChatModel? { store.btIsLive ? store.chat : nil }

    private func send() {
        if let chat = store.chat, store.btIsLive {
            Task { await chat.send() }
            return
        }
        let text = store.btScreen.draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        store.btScreen.draft = ""
        store.selectedThreadID = store.sendToBT(text, threadID: store.selectedThreadID)
    }
}

/// The composer's provider switch. A provider that isn't ready is greyed, except the current one.
struct BTProviderMenu: View {
    let chat: ChatModel
    let options: [ProviderStatus]

    var body: some View {
        let current = chat.provider
        Menu {
            ForEach(options, id: \.key) { status in
                Button {
                    chat.choose(status.key)
                } label: {
                    if status.key == current {
                        Label(BTLive.optionLabel(status, now: Date(), calendar: .current), systemImage: "checkmark")
                    } else {
                        Text(BTLive.optionLabel(status, now: Date(), calendar: .current))
                    }
                }
                .disabled(status.status != "ready" && status.key != current)
            }
        } label: {
            Text(current.map { BTLive.switchLabel(provider: $0, fallbackFrom: chat.fallbackFrom) } ?? "Default")
                .font(.mono(11)).padding(.horizontal, 10).frame(height: 28)
                .overlay(Rectangle().strokeBorder(Color.btLine, lineWidth: 1))
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
        .foregroundStyle(Color.btInk)
        .fixedSize()
        .disabled(chat.isSending)
        .accessibilityLabel("Who answers")
    }
}
