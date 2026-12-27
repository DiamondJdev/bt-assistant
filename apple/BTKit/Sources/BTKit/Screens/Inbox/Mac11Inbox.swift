import SwiftUI

/// Inbox: one column of BT's pitches, oldest first, each with the changes it wants to make.
struct Mac11Inbox: View {
    static let columnWidth: CGFloat = 700

    let store: AppStore
    let chat: ChatModel
    let inbox: InboxModel
    let router: Mac11Router
    @State private var filter = InboxModel.Filter.all
    @State private var query = ""
    @State private var discussing: Discussed?
    /// The pitch a link asked for, until the feed has scrolled to it.
    @State private var wanted: String?

    private struct Discussed: Identifiable { let id: String }

    var body: some View {
        VStack(spacing: 0) {
            toolbar
            if inbox.hasBeenRead || !asks.isEmpty {
                feed
            } else {
                Mac11Notice(title: "Inbox hasn't loaded", message: "\(InboxModel.neverRead) This doesn't mean there is nothing waiting.")
            }
        }
        .sheet(item: $discussing) { InboxThread(store: store, chat: chat, inbox: inbox, router: router, pitchID: $0.id) }
    }

    private func openChat(asking ask: PermissionAsk) {
        if let sessionID = chat.permissions.session(asking: ask.id) { router.open(.chat(sessionID: sessionID)) }
    }

    private var toolbar: some View {
        HStack(spacing: 12) {
            Text("Inbox").mac11(.title).accessibilityAddTraits(.isHeader)
            HStack(spacing: 4) {
                ForEach(InboxModel.Filter.allCases, id: \.self) { each in
                    Button(each.rawValue) { filter = each }
                        .buttonStyle(Mac11PillStyle(selected: filter == each))
                        .accessibilityAddTraits(filter == each ? .isSelected : [])
                }
            }
            .fixedSize()
            Spacer(minLength: 0)
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass").foregroundStyle(.mac11(.muted))
                TextField("Search Inbox", text: $query).textFieldStyle(.plain).accessibilityLabel("Search Inbox")
            }
            .padding(.horizontal, 8)
            .frame(minHeight: 30)
            .frame(maxWidth: 220)
            .background(.mac11(.panel), in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
        }
        .padding(.horizontal, 32)
        .frame(height: 64)
        .overlay(alignment: .bottom) { Rectangle().fill(.mac11(.line)).frame(height: 1) }
    }

    /// What the turns on this Mac wait for.
    private var asks: [PermissionAsk] {
        guard filter == .all || filter == .approvals else { return [] }
        return chat.permissions.asks.filter {
            query.isEmpty || $0.title.localizedCaseInsensitiveContains(query) || $0.text.localizedCaseInsensitiveContains(query)
        }
    }

    private var feed: some View {
        let shown = inbox.shown(filter, query: query)
        let blocked = filter == .all ? inbox.blockedJobs(query: query) : []
        return VStack(spacing: 0) {
            if !inbox.isCurrent {
                Mac11Warning(label: InboxText.age(inbox.lastHeard, now: store.minute, calendar: store.calendar))
                    .padding(.horizontal, 32).padding(.top, 12)
            }
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 20) {
                        ForEach(blocked) { job in
                            JobCard(job: job, inbox: inbox, store: store) {
                                Button("Open in Chat") { router.open(.chat(sessionID: job.sessionID)) }.buttonStyle(.mac11(.ghost))
                            }
                        }
                        if shown.isEmpty, blocked.isEmpty, asks.isEmpty {
                            Text(filter == .all && query.isEmpty ? "Nothing here yet." : "Nothing matches.")
                                .mac11(.read).foregroundStyle(.mac11(.muted)).frame(maxWidth: .infinity).padding(.top, 40)
                        }
                        ForEach(Array(shown.enumerated()), id: \.element.id) { index, pitch in
                            VStack(alignment: .leading, spacing: 12) {
                                if InboxText.startsNewTime(at: index, in: shown) {
                                    Text(ChatText.time(Date(timeIntervalSince1970: pitch.createdAt), now: store.minute, calendar: store.calendar))
                                        .mac11(.small).foregroundStyle(.mac11(.muted)).frame(maxWidth: .infinity)
                                }
                                InboxItem(pitch: pitch, inbox: inbox) { discussing = Discussed(id: pitch.id) }
                            }
                            .id(pitch.id)
                        }
                        ForEach(asks) { ask in
                            PermissionCard(ask: ask, chat: chat) { openChat(asking: ask) }.id(ask.id)
                        }
                    }
                    .frame(maxWidth: Self.columnWidth)
                    .frame(maxWidth: .infinity)
                    .padding(.horizontal, 32)
                    .padding(.vertical, 24)
                }
                .onAppear {
                    if let target = router.takeInboxItem() { proxy.scrollTo(target, anchor: .top) }
                    else if let newest = asks.last?.id ?? shown.last?.id { proxy.scrollTo(newest, anchor: .bottom) }
                }
                .onChange(of: router.inboxItemID) {
                    // The filter or the search could be hiding it. It's in the feed by the time `wanted` has changed.
                    if let target = router.takeInboxItem() { (filter, query, wanted) = (.all, "", target) }
                }
                .onChange(of: wanted) {
                    if let wanted { proxy.scrollTo(wanted, anchor: .top) }
                    wanted = nil
                }
            }
        }
    }
}

/// BT's bubble, with its card inside and the way to talk about it.
private struct InboxItem: View {
    let pitch: InboxPitch
    let inbox: InboxModel
    let discuss: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 12) {
                Text(pitch.text).mac11(.read).lineSpacing(4).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                InboxCard(pitch: pitch, inbox: inbox, discuss: discuss)
            }
            .padding(16)
            .background(.mac11(.bubble), in: RoundedRectangle(cornerRadius: Mac11.Radius.xl, style: .continuous))
            if pitch.replies > 0 || pitch.isResolved {
                Button(action: discuss) {
                    Label(pitch.replies == 0 ? "Reply" : pitch.replies == 1 ? "1 reply" : "\(pitch.replies) replies", systemImage: "arrowshape.turn.up.left")
                }
                .buttonStyle(.mac11(.ghost))
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(pitch.title)
    }
}

/// The changes a pitch asks for. Every button names exactly the actions on screen.
struct InboxCard: View {
    let pitch: InboxPitch
    let inbox: InboxModel
    /// Nil where the conversation is already open.
    var discuss: (() -> Void)?

    private var chosen: [InboxAction] { inbox.chosen(in: pitch) }
    private var waiting: Int { pitch.actions.count { $0.state == .proposed } }

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.decisionCard, style: .continuous)
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 2) {
                Text(pitch.isFromAgent ? "Permission" : "Proposed changes").mac11(.small).foregroundStyle(.mac11(.muted))
                Text(pitch.title).mac11(.read, semibold: true)
            }
            .padding(.horizontal, 16).padding(.top, 12).padding(.bottom, 4)
            ForEach(pitch.groups, id: \.name, content: group)
            notes
            if waiting > 0 { footer }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.mac11(.raise), in: shape)
        .overlay(shape.strokeBorder(.mac11(.edge)))
        .clipShape(shape)
    }

    @ViewBuilder private func group(_ group: InboxPitch.Group) -> some View {
        let ticked = group.actions.filter { $0.state == .proposed && inbox.isTicked($0) }
        if !group.name.isEmpty {
            HStack(spacing: 8) {
                Text(group.name).mac11(.small, semibold: true).foregroundStyle(.mac11(.muted)).accessibilityAddTraits(.isHeader)
                Spacer(minLength: 0)
                if !ticked.isEmpty, pitch.groups.count > 1 {
                    Button("Accept these \(ticked.count)") { decide(.approve, ticked) }
                        .buttonStyle(.mac11(.ghost)).disabled(!inbox.canDecide)
                        .accessibilityLabel("Accept \(ticked.count) in \(group.name)")
                }
            }
            .padding(.horizontal, 16).padding(.top, 8)
        }
        ForEach(group.actions) { action in
            row(action)
            // Open while it waits, because the owner accepts what they have read.
            if let words = pitch.unread(action) { InboxDetail(words: words, isOpen: action.state == .proposed).id("\(action.id) \(action.state)") }
            if action.id != group.actions.last?.id { Rectangle().fill(.mac11(.line)).frame(height: 1).padding(.horizontal, 16) }
        }
    }

    private func row(_ action: InboxAction) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            if let status = InboxText.status(action) {
                Image(systemName: status.icon).foregroundStyle(.mac11(status.hue)).frame(width: 18).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(action.summary).foregroundStyle(.mac11(action.isOpen || action.state == .succeeded ? .ink : .muted))
                    Text([status.label, action.outcome].compactMap { $0 }.joined(separator: ". "))
                        .mac11(.small).foregroundStyle(.mac11(status.hue == .warn ? .warn : .muted))
                }
                .textSelection(.enabled)
                Spacer(minLength: 0)
                if action.state == .failed {
                    Button("Try again") { decide(.approve, [action]) }.buttonStyle(.mac11(.ghost)).disabled(!inbox.canDecide)
                        .accessibilityLabel("Try \(action.summary) again")
                }
            } else {
                Toggle(isOn: Binding(get: { inbox.isTicked(action) }, set: { _ in inbox.toggle(action) })) {
                    Text(action.summary).padding(.leading, 6)
                }
                .toggleStyle(.checkbox)
            }
        }
        .mac11(.body)
        .fixedSize(horizontal: false, vertical: true)
        .padding(.horizontal, 16).padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private var notes: some View {
        let note = inbox.isChecking ? "Checking whether your decision arrived…" : inbox.problem?.about == pitch.id ? inbox.problem?.text : nil
        if let note, waiting > 0 || inbox.problem?.about == pitch.id {
            Text(note).mac11(.meta).foregroundStyle(.mac11(.warn)).fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 16).padding(.vertical, 8)
        }
    }

    private var footer: some View {
        let count = chosen.count
        return HStack(spacing: 8) {
            Text("\(count) of \(waiting) selected").mac11(.meta).foregroundStyle(.mac11(.muted))
            Spacer(minLength: 0)
            Button(pitch.isFromAgent ? "Deny" : "Decline") { decide(.decline, chosen) }
                .buttonStyle(.mac11(.flat)).disabled(!inbox.canDecide || count == 0)
            if let discuss { Button("Ask questions", action: discuss).buttonStyle(.mac11(.flat)) }
            Button(pitch.isFromAgent ? "Allow once" : "Accept \(count) \(count == 1 ? "change" : "changes")") { decide(.approve, chosen) }
                .buttonStyle(.mac11(.primary)).disabled(!inbox.canDecide || count == 0)
        }
        .help(inbox.isCurrent ? "" : "BT's server has to be connected before you can decide.")
        .padding(.horizontal, 16).padding(.vertical, 12)
        .background(.mac11(.panel))
        .overlay(alignment: .top) { Rectangle().fill(.mac11(.line)).frame(height: 1) }
    }

    private func decide(_ decision: InboxModel.Decision, _ actions: [InboxAction]) {
        Task { await inbox.decide(decision, actions) }
    }
}

/// Everything a change would add, under its row.
private struct InboxDetail: View {
    let words: String
    @State var isOpen: Bool

    var body: some View {
        DisclosureGroup("What it says", isExpanded: $isOpen) {
            Text(words).mac11(.body).lineSpacing(3).foregroundStyle(.mac11(.ink)).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading).padding(.top, 8)
        }
        .mac11(.small).foregroundStyle(.mac11(.muted))
        .padding(.leading, 46).padding(.trailing, 16).padding(.bottom, 12)
    }
}
