import SwiftUI

/// Chat: the conversations on the left, and the open one with the composer under it.
struct Mac11Chat: View {
    static let listWidths: ClosedRange<Double> = 240...360

    let store: AppStore
    let chat: ChatModel
    let router: Mac11Router
    @AppStorage("mac11ChatListWidth") private var listWidth = 280.0
    @State private var widthAtDragStart: Double?
    @State private var showsResizeCursor = false

    var body: some View {
        HStack(spacing: 0) {
            if router.showsSideList {
                ChatSideList(store: store, chat: chat, router: router)
                    .frame(width: listWidth)
                divider
            }
            VStack(spacing: 0) {
                if let temporary = store.temporary, temporary.isShown {
                    TemporaryChatPane(temporary: temporary, store: store, chat: chat, router: router)
                } else {
                    ChatHeader(chat: chat)
                    ChatMessages(store: store, chat: chat, router: router)
                    composer
                }
            }
            .frame(maxWidth: .infinity)
        }
        .task(id: router.loadsProvidersOnChatEntry) {
            if router.loadsProvidersOnChatEntry { await chat.loadLocalProviders() }
        }
        .onDisappear { router.pickerOwnsDigits = false }
    }

    private var divider: some View {
        Rectangle().fill(.mac11(.line)).frame(width: 1)
            .overlay {
                Color.clear.frame(width: 9).contentShape(Rectangle())
                    .onHover { showResizeCursor($0) }
                    // The list can be hidden, or the tab left, with the pointer still here.
                    .onDisappear { showResizeCursor(false) }
                    // Global, because the divider moves with the drag.
                    .gesture(DragGesture(minimumDistance: 1, coordinateSpace: .global)
                        .onChanged { drag in
                            let start = widthAtDragStart ?? listWidth
                            widthAtDragStart = start
                            resize(to: start + drag.translation.width)
                        }
                        .onEnded { _ in widthAtDragStart = nil })
            }
            .zIndex(1)
            .accessibilityElement()
            .accessibilityLabel("Side list width")
            .accessibilityValue("\(Int(listWidth)) points")
            .accessibilityAdjustableAction { resize(to: listWidth + ($0 == .increment ? 20 : -20)) }
    }

    private func showResizeCursor(_ shows: Bool) {
        guard shows != showsResizeCursor else { return }
        showsResizeCursor = shows
        if shows { NSCursor.resizeLeftRight.push() } else { NSCursor.pop() }
    }

    private func resize(to width: Double) {
        listWidth = min(max(width, Self.listWidths.lowerBound), Self.listWidths.upperBound)
    }

    private var composer: some View {
        VStack(spacing: 0) {
            if let note = chat.busyNote ?? chat.notice {
                Text(note).mac11(.meta).foregroundStyle(.mac11(.muted))
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 12).padding(.bottom, 8)
            }
            // The side list says it when it shows.
            if !router.showsSideList, let problem = chat.renameProblem {
                RefusedNote(text: problem.text) { chat.renameProblem = nil }.padding(.horizontal, 12).padding(.bottom, 8)
            }
            if store.inbox?.isChecking == true {
                Text("BT is checking whether Firefly got your last request.").mac11(.meta).foregroundStyle(.mac11(.muted))
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 12).padding(.bottom, 8)
            }
            // A pitch's card says it itself.
            if let inbox = store.inbox, let refusal = inbox.problem, refusal.about == chat.selectedSessionID ?? "",
               !inbox.pitches.contains(where: { $0.id == refusal.about }) {
                Text(refusal.text).mac11(.meta).foregroundStyle(.mac11(.warn))
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 12).padding(.bottom, 8)
            }
            if chat.editing != nil {
                WaitingDraft(text: chat.draftBeforeEdit.text)
            } else {
                ConversationComposer(
                    text: Bindable(chat).draft, chat: chat, placeholder: chat.placeholder ?? "Message BT…", problem: chat.composerProblem,
                    focusID: chat.boxFocus(chat.selectedSessionID ?? "new"), action: chat.composerAction,
                    stop: chat.canStop ? { Task { await chat.stop() } } : nil, inbox: store.inbox,
                    send: { Task { await chat.send() } }
                )
            }
            ComposerTray(chat: chat, router: router)
        }
        .padding(.horizontal, 32)
        .padding(.bottom, 16)
    }
}

// MARK: Side list

private struct ChatSideList: View {
    let store: AppStore
    let chat: ChatModel
    let router: Mac11Router
    @State private var query = ""
    @State private var limit = ChatModel.chatPage
    @State private var result: ChatSearchResult?
    @State private var deleting: ChatSessionSummary?
    @FocusState private var isSearching: Bool

    private struct Search: Equatable { let words: String, limit: Int, isReachable: Bool? }

    private var words: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }
    /// Nil until the answer for these words is here.
    private var answer: ChatSearchResult? { result?.query == words ? result : nil }
    private var shown: [ChatSessionSummary] { words.isEmpty ? chat.sessions : answer?.chats.filter { !chat.isDeleted($0.id) }.map(chat.named) ?? chat.titled(words) }
    private var hasMore: Bool { words.isEmpty ? chat.hasMoreChats : answer?.hasMore == true }

    var body: some View {
        VStack(spacing: 0) {
            VStack(spacing: 8) {
                HStack(spacing: 8) {
                    Button { router.newChat() } label: { Label("New chat", systemImage: "square.and.pencil").frame(maxWidth: .infinity) }
                        .buttonStyle(.mac11(.secondary))
                    Button { router.newTemporaryChat() } label: { Image(systemName: "timer") }
                        .buttonStyle(.mac11(.ghost))
                        .disabled(store.temporary == nil)
                        .help("Temporary chat (⇧⌘N)")
                        .accessibilityLabel("Temporary chat")
                    unavailable("New project", icon: "folder.badge.plus")
                }
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass").foregroundStyle(.mac11(.muted))
                    TextField("Search chats", text: $query).textFieldStyle(.plain)
                        .focused($isSearching)
                        .onExitCommand { query = "" }
                        .accessibilityLabel("Search chats by title and message")
                    if !query.isEmpty {
                        Button { query = "" } label: { Image(systemName: "xmark.circle.fill") }
                            .buttonStyle(.plain).foregroundStyle(.mac11(.muted))
                            .help("Clear search").accessibilityLabel("Clear search")
                    }
                }
                .padding(.horizontal, 8)
                .frame(minHeight: 30)
                .background(.mac11(.panel), in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
            }
            .padding(12)
            list
            ChatUsage(chat: chat, router: router)
        }
        .background(.mac11(.bar))
        .confirmationDialog("Delete this chat?", isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }), presenting: deleting) { session in
            Button("Delete", role: .destructive) { Task { await chat.delete(session) } }
        } message: { session in
            Text("“\(session.label.isEmpty ? "Untitled" : session.label)” goes for good, with its files. Anything BT is still doing in it stops. Memories stay.")
        }
        .onChange(of: words) { limit = ChatModel.chatPage }
        .task(id: Search(words: words, limit: limit, isReachable: chat.isReachable)) {
            guard !words.isEmpty else { return result = nil }
            // Not for every letter.
            try? await Task.sleep(for: .milliseconds(200))
            guard !Task.isCancelled, let found = await chat.search(words, limit: limit) else { return }
            result = found
        }
        .task(id: router.searchesChats) {
            guard router.searchesChats else { return }
            (isSearching, router.searchesChats) = (true, false)
        }
    }

    private func unavailable(_ name: String, icon: String) -> some View {
        Button {} label: { Image(systemName: icon) }
            .buttonStyle(.mac11(.ghost))
            .disabled(true)
            .help("\(name) isn't available yet")
            .accessibilityLabel("\(name), not available yet")
    }

    private var list: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 4) {
                let shown = shown
                if let problem = chat.direct?.deletions.problem { RefusedNote(text: problem) { chat.direct?.deletions.dismissProblem() }.padding(8) }
                if let problem = chat.renameProblem { RefusedNote(text: problem.text) { chat.renameProblem = nil }.padding(8) }
                if let note = note(isEmpty: shown.isEmpty) {
                    Text(note).mac11(.meta).foregroundStyle(.mac11(.muted)).padding(8)
                }
                if let temporary = store.temporary, temporary.isOpen { temporaryRow(temporary) }
                ForEach(shown) { row($0) }
                if hasMore {
                    // Loads by itself on scroll. The button is for when that failed.
                    Button("Show more chats") { showMore() }
                        .buttonStyle(.mac11(.ghost))
                        .task(id: shown.count) { showMore() }
                }
            }
            .padding(.horizontal, 8)
        }
    }

    private func showMore() {
        if words.isEmpty { Task { await chat.loadMoreChats() } } else { limit = shown.count + ChatModel.chatPage }
    }

    /// Only a list the server sent may be called empty, and an old one says it's old.
    private func note(isEmpty: Bool) -> String? {
        if !words.isEmpty {
            guard let answer else { return "Searching…" }
            return answer.problem ?? (isEmpty ? "No chats match." : nil)
        }
        if chat.isReachable == false { return "BT's server isn't answering, so this list may be out of date.\(deletionNote)" }
        if !chat.hasLoadedSessions { return "Loading conversations…" }
        return isEmpty ? "No conversations yet." : nil
    }

    private var deletionNote: String {
        let count = chat.direct?.deletions.waiting.count ?? 0
        return count == 0 ? "" : " \(count == 1 ? "The chat" : "The \(count) chats") you deleted will be removed there once it's back."
    }

    private func temporaryRow(_ temporary: TemporaryChat) -> some View {
        Button { router.newTemporaryChat() } label: {
            Label("Temporary chat", systemImage: "timer")
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(temporary.isShown ? .mac11(.raise) : .clear, in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(temporary.isShown ? .isSelected : [])
    }

    private func row(_ session: ChatSessionSummary) -> some View {
        ChatSideRow(
            session: session, words: words, time: ChatText.time(Date(timeIntervalSince1970: session.updatedAt), now: store.minute, calendar: store.calendar),
            status: chat.status(of: session.id), isSelected: session.id == chat.selectedSessionID && store.temporary?.isShown != true,
            open: { router.open(session) }, rename: chat.renaming(session), delete: chat.direct == nil ? nil : { deleting = session }
        )
    }
}

/// Why something the owner did to a chat didn't happen.
private struct RefusedNote: View {
    let text: String
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(text).mac11(.meta).foregroundStyle(.mac11(.warn)).fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            Button(action: dismiss) { Image(systemName: "xmark") }
                .buttonStyle(.plain).foregroundStyle(.mac11(.muted)).help("Dismiss").accessibilityLabel("Dismiss")
        }
    }
}

/// A chat in the list. The trash shows while the pointer or the keyboard is on the row.
private struct ChatSideRow: View {
    let session: ChatSessionSummary
    /// What was searched for.
    let words: String
    let time: String
    /// Takes the time's place.
    let status: ChatStatus?
    let isSelected: Bool
    let open: () -> Void
    /// Nil where chats can't be renamed or deleted.
    let rename: ((String) -> Void)?
    let delete: (() -> Void)?
    @State private var isRenaming = false
    @State private var isOnTitle = false
    @State private var isHovering = false
    @State private var isOnTrash = false
    @FocusState private var isFocused: Bool

    private var showsTrash: Bool { delete != nil && (isHovering || isFocused) }
    /// A hovered row is a little lighter than it was, selected or not.
    private var tint: Color { isSelected ? .mac11(isHovering ? .bubble : .raise) : isHovering ? .mac11(.raise).opacity(0.75) : .clear }
    private var title: String { session.label.isEmpty ? "Untitled" : session.label }

    var body: some View {
        if isRenaming {
            face
        } else {
            Button(action: press) { face }
                .buttonStyle(.plain)
                .accessibilityAddTraits(isSelected ? .isSelected : [])
                .overlay(alignment: .topTrailing) { if let delete { trash(delete) } }
                .focused($isFocused)
                .onHover { isHovering = $0 }
                .contextMenu {
                    if rename != nil { Button("Rename…", action: startRenaming) }
                    if let delete { Button("Delete chat…", role: .destructive, action: delete) }
                }
        }
    }

    private var face: some View {
        VStack(alignment: .leading, spacing: 4) {
            if isRenaming {
                TitleField(title: session.label) { name in
                    isRenaming = false
                    if let name { rename?(name) }
                }
            } else {
                Text(title).lineLimit(1).onHover { isOnTitle = $0 }.padding(.trailing, showsTrash ? 24 : 0)
            }
            if let match = session.match {
                Text(ChatText.marked(match.text, words)).lineLimit(2).mac11(.small).foregroundStyle(.mac11(.muted))
            }
            if let status { ChatStatusLabel(status: status) } else { Text(time).mac11(.small).foregroundStyle(.mac11(.muted)) }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tint, in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
        .contentShape(Rectangle())
    }

    /// Opens the chat on the first click. A tap gesture for the second would hold the first one back.
    private func press() {
        let event = NSApp.currentEvent
        if rename != nil, isOnTitle, event?.type == .leftMouseUp, event?.clickCount == 2 { startRenaming() } else { open() }
    }

    /// The button that knows about the pointer goes away, so it can't say when that leaves.
    private func startRenaming() { (isHovering, isOnTitle, isRenaming) = (false, false, true) }

    private func trash(_ delete: @escaping () -> Void) -> some View {
        Button(action: delete) {
            Image(systemName: "trash").mac11(.small).foregroundStyle(.mac11(isOnTrash ? .danger : .muted)).frame(width: 24, height: 24)
                .overlay { if isOnTrash { RoundedRectangle(cornerRadius: Mac11.Radius.s).strokeBorder(.mac11(.danger)) } }
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { isOnTrash = $0 }
        .padding(4)
        .help("Delete chat")
        .accessibilityLabel("Delete “\(title)”")
        .shows(showsTrash)
    }
}

/// What a chat is doing, or how its reply ended while another chat was open.
private struct ChatStatusLabel: View {
    let status: ChatStatus

    private var look: (word: String, icon: String, hue: Mac11.Hue) {
        switch status {
        case .working: ("Working", "circle.dotted", .ink)
        case .approval: ("Approval", "exclamationmark.shield", .warn)
        case .failed: ("Failed", "exclamationmark.circle", .warn)
        case .done: ("Done", "checkmark.circle", .ok)
        }
    }

    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: look.icon).accessibilityHidden(true)
            Text(look.word)
        }
        .mac11(.small, semibold: true)
        .foregroundStyle(.mac11(look.hue))
        .accessibilityElement(children: .combine)
    }
}

/// Each subscription's use, as far as it's reported. Opens Settings.
private struct ChatUsage: View {
    let chat: ChatModel
    let router: Mac11Router

    var body: some View {
        Button { router.open(.settings(.providers)) } label: {
            // Readings go out of date while they're on screen.
            TimelineView(.everyMinute) { _ in
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(ChatModel.directProviders, id: \.self) { block($0, now: Date()) }
                }
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Open Settings")
        .overlay(alignment: .top) { Rectangle().fill(.mac11(.line)).frame(height: 1) }
    }

    private func block(_ provider: String, now: Date) -> some View {
        let record = chat.capabilities(of: provider)
        let levels = [("Five-hour", record?.session), ("Week", record?.week)].map { ($0, UsageLevel($1, now: now, calendar: .current)) }
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                ProviderMark(provider: provider, size: 12)
                Text(title(provider)).lineLimit(1)
            }
            if record?.usage.isEmpty ?? true {
                Text("Usage not reported").foregroundStyle(.mac11(.muted))
            } else {
                ForEach(levels, id: \.0) { name, level in
                    HStack(spacing: 8) {
                        Text(name).frame(width: 64, alignment: .leading)
                        if let fraction = level.fraction { bar(fraction, isHigh: level.isHigh) }
                        // Without a bar, the text has the room to wrap.
                        Text(level.label).fixedSize(horizontal: level.fraction != nil, vertical: true)
                            .frame(minWidth: 40, alignment: level.fraction == nil ? .leading : .trailing)
                    }
                    .foregroundStyle(.mac11(.muted))
                }
            }
        }
        .modifier(RefreshAfterReset(resetAt: record?.session?.resetsAt) { await chat.loadLocalProviders() })
        .modifier(RefreshAfterReset(resetAt: record?.week?.resetsAt) { await chat.loadLocalProviders() })
        .mac11(.small)
    }

    private func title(_ provider: String) -> String {
        guard let status = chat.runtimes[provider]?.value?.status else { return BTLive.providerName(provider) ?? provider }
        return BTLive.optionLabel(status, now: Date(), calendar: .current)
    }

    private func bar(_ fraction: Double, isHigh: Bool) -> some View {
        Capsule().fill(.mac11(.edge)).frame(height: 4).overlay {
            GeometryReader { space in
                Capsule().fill(.mac11(isHigh ? .warn : .ink)).frame(width: space.size.width * fraction)
            }
        }
    }
}

// MARK: Thread

private struct ChatHeader: View {
    let chat: ChatModel

    var body: some View {
        let session = chat.currentSummary
        ChatTitleBar(
            title: session?.label ?? (chat.selectedSessionID == nil ? "New chat" : "Chat"), note: ChatText.count(chat.turns, hasEarlier: chat.hasEarlier),
            rename: session.flatMap(chat.renaming)
        ) {}
        .id(session?.id)  // or an edit would go on in the next chat
    }
}

/// Over a conversation, temporary or not.
struct ChatTitleBar<Actions: View>: View {
    let title: String
    let note: String?
    var isTemporary = false
    /// Nil where the title isn't the owner's to change.
    var rename: ((String) -> Void)?
    @ViewBuilder let actions: Actions
    @State private var isRenaming = false

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            if isTemporary { Image(systemName: "timer").mac11(.title).accessibilityHidden(true) }
            if isRenaming {
                TitleField(title: title) { name in
                    isRenaming = false
                    if let name { rename?(name) }
                }
                .mac11(.title).frame(maxWidth: 480)
            } else if rename != nil {
                heading.onTapGesture(count: 2) { isRenaming = true }.accessibilityAction(named: "Rename") { isRenaming = true }
            } else {
                heading
            }
            if let note { Text(note).mac11(.meta).foregroundStyle(.mac11(.muted)).fixedSize() }
            Spacer(minLength: 0)
            actions
        }
        .padding(.horizontal, 32)
        .padding(.vertical, 16)
        .overlay(alignment: .bottom) {
            if isTemporary { DashedLine().stroke(.mac11(.muted), style: .temporary).frame(height: 1) } else { Rectangle().fill(.mac11(.line)).frame(height: 1) }
        }
    }

    private var heading: some View { Text(title).mac11(.title).lineLimit(1).accessibilityAddTraits(.isHeader) }
}

extension StrokeStyle {
    /// Everything about a chat that isn't kept is drawn with it.
    static let temporary = StrokeStyle(lineWidth: 1, dash: [5, 4])
}

private struct DashedLine: Shape {
    func path(in rect: CGRect) -> Path { Path { $0.addLines([CGPoint(x: rect.minX, y: rect.midY), CGPoint(x: rect.maxX, y: rect.midY)]) } }
}

struct ChatMessages: View {
    let store: AppStore
    let chat: ChatModel
    let router: Mac11Router?

    @State private var drawn = ThreadWindow()
    @State private var reader = ReaderPlace()

    /// What BT proposed here, which can be decided under the newest message.
    private var pitch: InboxPitch? { store.inbox?.pitches.first { $0.id == chat.selectedSessionID } }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView { thread.keeps(reader).background { KeepsPlace(drawn: drawn) } }
                .modifier(FollowsThread(store: store, chat: chat, proxy: proxy, reader: reader, drawn: $drawn))
                // A smaller window, or a taller composer, would otherwise cover the newest message.
                .onGeometryChange(for: CGSize.self) { $0.size } action: { _ in
                    if reader.isAtEnd { proxy.scrollTo("bottom", anchor: .bottom) }
                }
                .onChange(of: chat.turns.first?.id, initial: true) { drawn = drawn.pinned(in: chat.turns) }
                .task(id: chat.turns.first?.id) {
                    // Long enough for the scroll above to be on screen.
                    try? await Task.sleep(for: .milliseconds(200))
                    if !Task.isCancelled, !chat.turns.isEmpty { drawn = drawn.opened() }
                }
                .onChange(of: chat.editing?.id) { if let id = chat.editing?.id { proxy.scrollTo(id) } }
        }
        .frame(maxHeight: .infinity)
    }

    private var thread: some View {
        VStack(alignment: .leading, spacing: 20) {
            let turns = chat.turns
            let start = drawn.start(in: turns)
            if turns.isEmpty, !chat.isStreaming, chat.errorMessage == nil {
                Text(chat.selectedSessionID == nil ? "Ask BT anything. It can read your calendar, focus and projects." : "Loading this conversation…")
                    .mac11(.read).foregroundStyle(.mac11(.muted))
                if chat.selectedSessionID == nil, store.inbox != nil {
                    Text("For longer work, write it below and choose Send to Firefly from the arrow beside Send. It keeps going while this Mac sleeps, and the answer comes back here.")
                        .mac11(.body).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true)
                }
            }
            if chat.hasEarlier, start == 0 {
                Button(chat.isLoadingEarlier ? "Loading…" : "Show earlier messages") { Task { await chat.loadEarlier() } }
                    .buttonStyle(.mac11(.ghost))
                    .disabled(chat.isLoadingEarlier || chat.isSending)
                    .frame(maxWidth: .infinity)
            }
            ForEach(Array(zip(turns.indices, turns).dropFirst(start)), id: \.1.id) { index, turn in
                if let time = ChatText.timeLabel(before: index, in: turns, now: store.minute, calendar: store.calendar) {
                    Text(time).mac11(.small).foregroundStyle(.mac11(.muted)).frame(maxWidth: .infinity)
                }
                if turn.id == chat.editing?.id { ChatMessageEditor(chat: chat) } else {
                    message(turn).modifier(DrawsEarlier(isWatched: drawn.hasOpened && index == start && start > 0) {
                        drawn = drawn.earlier(in: chat.turns)
                    })
                }
            }
            if chat.isStreaming { ArrivingReply(text: { chat.streamingText }, activity: { chat.activity }) }
            ForEach(chat.asks) { PermissionCard(ask: $0, chat: chat) }
            ForEach(chat.serverRequests.filter { store.inbox?.holds($0.id) != true }) { ChatRequestCard(request: $0, chat: chat) }
            if let inbox = store.inbox {
                ChatJobs(store: store, inbox: inbox, chat: chat)
                if let pitch { InboxCard(pitch: pitch, inbox: inbox).frame(maxWidth: 620, alignment: .leading) }
            }
            problems
            if let next = chat.followUp { QueuedMessage(next: next, chat: chat) }
            Color.clear.frame(height: 1).id("bottom")
        }
        .padding(.horizontal, 32)
        .padding(.vertical, 24)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func message(_ turn: ChatTurn) -> some View {
        ChatMessageRow {
            let steps = chat.steps(of: turn)
            if !steps.isEmpty { ChatActivityView(steps: steps, isThinking: false).padding(.bottom, 8) }
            if !turn.files.isEmpty { SentFileRow(files: turn.files, chat: chat) }
            ChatBubble(text: turn.text, isOwner: turn.role == "user", note: chat.deliveryNote(turn.id))
        } actions: { isPointedAt in
            if let router { ChatTurnActions(turn: turn, chat: chat, router: router, isPointedAt: isPointedAt) }
        }
    }

    @ViewBuilder private var problems: some View {
        if let reason = chat.stuckTurn {
            ChatProblem(text: reason) {
                Button("Try again") { Task { await chat.retry() } }
                Button("Discard reply") { Task { await chat.discardStuckTurn() } }
            }
        }
        let offer = chat.switchOffer
        if let text = chat.errorMessage ?? offer.map({ "\(BTLive.providerName($0.from) ?? $0.from)'s usage limit was reached." }) {
            ChatProblem(text: text) {
                if let offer {
                    Button("Ask \(BTLive.providerName(offer.to) ?? offer.to) instead") { Task { await chat.acceptSwitch() } }
                        .disabled(offer.problem != nil || chat.isSending)
                    if let problem = offer.problem { Text(problem).mac11(.meta).foregroundStyle(.mac11(.muted)) }
                } else {
                    Button("Reload") { Task { await chat.retry() } }
                }
            }
        }
    }
}

/// Scrolls to what's new, unless the reader has scrolled up. A modifier, so the reply arriving doesn't draw the thread again.
private struct FollowsThread: ViewModifier {
    let store: AppStore
    let chat: ChatModel
    let proxy: ScrollViewProxy
    let reader: ReaderPlace
    @Binding var drawn: ThreadWindow

    func body(content: Content) -> some View {
        // Not a bottom scroll anchor, which would also push a short thread down. One handler, because a chat
        // and the message to show in it can arrive together.
        content.onChange(of: [
            chat.target, chat.selectedSessionID, chat.streamingText,
            store.inbox?.jobs.last { $0.sessionID == chat.selectedSessionID }?.id,
            chat.turns.last?.id, chat.errorMessage, chat.activity.last.map(ChatText.step),
            store.inbox?.pitches.first { $0.id == chat.selectedSessionID }?.actions.last?.id,
            chat.asks.last?.id, chat.followUp?.id,
        ], initial: true) { old, new in
            if let target = chat.target {
                drawn = drawn.showing(target, in: chat.turns)
                // Once it is drawn. Until then there is nothing to scroll to.
                DispatchQueue.main.async { proxy.scrollTo(target, anchor: .top) }
                reader.isAtEnd = false
                chat.target = nil
            } else if old == new || old.dropFirst() != new.dropFirst() {
                // Opening a chat, sending a message and handing over a job all go to the end.
                if old == new || old[1] != new[1] || (old[2] == nil && new[2] != nil) || old[3] != new[3] || (new.last != old.last && chat.followUp != nil) { reader.isAtEnd = true }
                guard reader.isAtEnd else { return }
                BTPerformance.measure(.scroll) { proxy.scrollTo("bottom", anchor: .bottom) }
            }
        }
    }
}

/// Apart from the thread, so a new piece of the reply draws only this again.
struct ArrivingReply: View {
    let text: () -> String?
    var activity: () -> [ActivityStep] = { [] }

    var body: some View {
        if let text = text() {
            let shows = ChatText.hasSomethingToShow(text)
            VStack(alignment: .leading, spacing: 20) {
                ChatActivityView(steps: activity(), isThinking: !shows)
                if shows { ChatBubble(text: text, isOwner: false, note: nil, isArriving: true) }
            }
        }
    }
}

struct ChatBubble: View {
    let text: String
    let isOwner: Bool
    let note: String?
    /// The owner's words are only outlined, as nothing keeps them.
    var isTemporary = false
    /// Still being written. Its paragraphs are then drawn apart, so new words lay out only the last one.
    var isArriving = false
    @ScaledMetric(relativeTo: .body) private var size = Mac11.TypeRole.read.size

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.xl, style: .continuous)
        let isOutlined = isOwner && isTemporary
        VStack(alignment: isOwner ? .trailing : .leading, spacing: 4) {
            words
                .mac11(.read, weight: isOwner ? 500 : 400)
                .lineSpacing(4)
                .foregroundStyle(.mac11(isOwner && !isOutlined ? .ground : .ink))
                .tint(.mac11(.ink))
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .background(isOutlined ? .clear : .mac11(isOwner ? .ink : .bubble), in: shape)
                .overlay { if isOutlined { shape.strokeBorder(.mac11(.muted), style: .temporary) } }
            if let note { Text(note).mac11(.small).foregroundStyle(.mac11(.muted)) }
        }
        // Names the group, not the text: a label on selectable text makes SwiftUI recurse until BT crashes.
        .accessibilityElement(children: .contain)
        .accessibilityLabel(isOwner ? "You" : "BT")
        .frame(maxWidth: 620, alignment: isOwner ? .trailing : .leading)
        .frame(maxWidth: .infinity, alignment: isOwner ? .trailing : .leading)
    }

    @ViewBuilder private var words: some View {
        if isArriving {
            // As far apart as lines are, so nothing moves when the finished reply becomes one text.
            VStack(alignment: .leading, spacing: 4) {
                ForEach(Array(MarkdownPart.paragraphs(text).enumerated()), id: \.offset) { _, part in
                    Text(part.isCode ? BTMessageView.codeBlock(part.text) : Self.markdown(part.text, size: size))
                }
            }
        } else {
            Text(isOwner ? AttributedString(text) : Self.markdown(text, size: size))
        }
    }

    /// Links are underlined, because cobalt is too faint for text.
    static func markdown(_ text: String, size: CGFloat) -> AttributedString {
        MarkdownCache.text(text, style: "mac11 \(size)") {
            var styled = BTMessageView.markdown(text)
            for run in styled.runs where run.link != nil { styled[run.range].underlineStyle = .single }
            // The variable font has no bold for the system to switch to.
            for run in styled.runs where run.inlinePresentationIntent?.contains(.stronglyEmphasized) == true {
                styled[run.range].font = Mac11.font(.read, weight: 700, size: size)
            }
            return styled
        }
    }
}

struct ChatProblem<Actions: View>: View {
    let text: String
    @ViewBuilder let actions: Actions

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(text, systemImage: "exclamationmark.triangle")
                .mac11(.body).foregroundStyle(.mac11(.warn)).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) { actions }.buttonStyle(.mac11(.secondary))
        }
    }
}

/// An agent on the server waiting for a yes or no.
private struct ChatRequestCard: View {
    let request: ServerRequest
    let chat: ChatModel

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.decisionCard, style: .continuous)
        VStack(alignment: .leading, spacing: 12) {
            Text(BTLive.requestLabel(request)).mac11(.body, semibold: true)
            Text(request.summary).mac11(.meta).foregroundStyle(.mac11(.muted)).textSelection(.enabled)
            HStack(spacing: 8) {
                answer("Allow", "accept", .primary)
                if request.conversationID != nil { answer("Allow for this chat", "accept_for_session", .secondary) }
                answer("Deny", "decline", .secondary)
            }
        }
        .padding(16)
        .frame(maxWidth: 460, alignment: .leading)
        .background(.mac11(.panel), in: shape)
        .overlay(shape.strokeBorder(.mac11(.edge)))
    }

    private func answer(_ label: String, _ decision: String, _ kind: Mac11ButtonStyle.Kind) -> some View {
        Button(label) { Task { await chat.answer(request.id, decision) } }.buttonStyle(.mac11(kind))
    }
}
