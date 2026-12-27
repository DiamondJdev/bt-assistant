import SwiftUI

/// The briefing's place. Nothing writes one yet, so it only has what BT can count itself.
struct HomeBriefing: View {
    let store: AppStore

    private struct Cell { let icon: NSImage, count: Int?, name: String }

    private var cells: [Cell] {
        [
            Cell(icon: HomeIcon.priorities, count: nil, name: "priorities"),
            Cell(icon: HomeIcon.events, count: store.home.eventsToday, name: "events"),
            Cell(icon: HomeIcon.mail, count: nil, name: "important"),
            Cell(icon: HomeIcon.projects, count: HomeProject.active(store.projects, now: store.minute, calendar: store.calendar).count, name: "projects"),
            Cell(icon: HomeIcon.weather, count: nil, name: "weather"),
        ]
    }

    var body: some View {
        let cells = cells  // counting the projects goes through all of their activity
        let none = "BT doesn't write one yet."
        let known = cells.compactMap { cell in cell.count.map { "\($0) \(cell.name)" } }
        HomeBox(number: nil, unit: "min read", title: "Morning briefing", spoken: ([none] + known).joined(separator: ", ")) {
            VStack(alignment: .leading, spacing: 0) {
                Text(none).home(13).foregroundStyle(.mac11(.muted))
                Spacer(minLength: 8)
                HomeLine()
                HStack(spacing: 0) { ForEach(cells, id: \.name) { cell($0, isFirst: $0.name == cells[0].name) } }
            }
            .padding(.top, 4)
        }
    }

    private func cell(_ cell: Cell, isFirst: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Image(nsImage: cell.icon).homeIcon(18).foregroundStyle(.mac11(.muted))
            Text(cell.count.map(String.init) ?? "–").home(30, 700, width: 80, line: 1).foregroundStyle(.mac11(cell.count == nil ? .muted : .ink))
            Text(cell.name).home(12).foregroundStyle(.mac11(.muted)).lineLimit(1).minimumScaleFactor(0.7)
        }
        .padding(.top, 14)
        .padding(.leading, isFirst ? 0 : 15)
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(alignment: .leading) { if !isFirst { Rectangle().fill(.mac11(.line)).frame(width: 1) } }
    }
}

/// Focused time today, with the goal as a ring.
struct HomeFocused: View {
    let focus: HomeFocus
    let action: () -> Void
    @Environment(\.homeScale) private var scale

    var body: some View {
        HomeBox(number: focus.number, unit: focus.unit, title: "Focused", isBeside: true, action: action) {
            // The ring reaches past the padding, up to the arrow.
            HomeRing(focus: focus)
                .frame(maxWidth: 196 * scale.x)
                .aspectRatio(1, contentMode: .fit)
                .padding(.trailing, -6 * scale.x)
                .padding(.top, -6 * scale.x)
        }
    }
}

private struct HomeRing: View {
    let focus: HomeFocus

    var body: some View {
        ZStack {
            ForEach(0..<HomeFocus.parts, id: \.self) { index in
                if focus.isLive, index == focus.filled {
                    HomeLiveArc(index: index)
                } else {
                    HomeArc(index: index).fill(.mac11(index < focus.filled ? .ink : .line))
                }
            }
        }
        .accessibilityHidden(true)
    }
}

/// The part being filled. Its own view, so the pulse starts whenever a part becomes the live one.
private struct HomeLiveArc: View {
    let index: Int
    @State private var isDim = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        HomeArc(index: index)
            .fill(.mac11(.ink))
            .opacity(isDim ? 0.55 : 1)
            .animation(reduceMotion ? nil : .easeInOut(duration: 1).repeatForever(), value: isDim)
            .onAppear { isDim = !reduceMotion }
            .onChange(of: reduceMotion) { isDim = !reduceMotion }
    }
}

/// One of the ring's parts, clockwise from the top. In a box of 160 the ring is 20 wide with a radius of 62.
private struct HomeArc: Shape {
    let index: Int

    func path(in rect: CGRect) -> Path {
        let unit = min(rect.width, rect.height) / 160
        let step = 360 / Double(HomeFocus.parts), start = Double(index) * step - 90
        return Path {
            $0.addArc(center: CGPoint(x: rect.midX, y: rect.midY), radius: 62 * unit, startAngle: .degrees(start + 1), endAngle: .degrees(start + step - 1), clockwise: false)
        }
        .strokedPath(StrokeStyle(lineWidth: 20 * unit))
    }
}

/// After noon: a running job, what BT finished, or the last conversation.
struct HomeLatestBox: View {
    let store: AppStore
    let router: Mac11Router

    var body: some View {
        switch store.homeLatest {
        case .job(let job):
            HomeJobBox(job: job, isStale: store.homeUpdatesGap != nil) { router.open(.chat(sessionID: job.sessionID)) }
        case .updates(let updates):
            HomeUpdates(title: "Done in the background", none: "", updates: updates, gap: store.homeUpdatesGap, router: router)
        case let .chat(chat, isStale):
            HomeChatBox(chat: chat, isStale: isStale, now: store.minute, model: store.chat) { router.open(.chat(sessionID: chat.id)) }
                .id(chat.id)  // out here, or another conversation keeps what was read of the last one
        case .nothing(let why):
            HomeBox(number: nil, title: "Latest conversation", spoken: why, action: { router.open(.chat()) }) {
                HomeRows(rows: [.init(id: "why", text: why, isNote: true)])
            }
        }
    }
}

private struct HomeJobBox: View {
    let job: InboxJob
    let isStale: Bool
    let action: () -> Void

    var body: some View {
        HomeBox(number: "\(job.steps)", unit: job.steps == 1 ? "step" : "steps", title: job.instruction, titleLines: 2, spoken: meta, action: action) {
            VStack(alignment: .leading, spacing: 8) {
                HomePulse(isMoving: job.state != .queued && !isStale).frame(height: 28)
                HomeMeta(text: meta)
            }
        }
    }

    private var meta: String {
        if isStale { return "Firefly isn't answering, so this may be out of date" }
        if job.state == .queued { return "Waiting to start on Firefly" }
        return ["Running on Firefly", job.lastTool.map(ChatText.activity)].compactMap { $0 }.joined(separator: " · ")
    }
}

/// Says that something is going on, not how far along it is: BT can't tell.
private struct HomePulse: View {
    let isMoving: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private static let cells = 15, tail = 4.0, seconds = 2.4

    var body: some View {
        let moves = isMoving && !reduceMotion
        TimelineView(.animation(minimumInterval: 1 / 20, paused: !moves)) { time in
            let turn = time.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: Self.seconds) / Self.seconds
            let head = turn * (Double(Self.cells) + Self.tail)
            HStack(spacing: 4) {
                ForEach(0..<Self.cells, id: \.self) { cell in
                    let behind = head - Double(cell)
                    RoundedRectangle(cornerRadius: 3).fill(.mac11(.line))
                        .overlay { RoundedRectangle(cornerRadius: 3).fill(.mac11(.ink)).opacity(moves && behind >= 0 ? max(0, 1 - behind / Self.tail) : 0) }
                }
            }
        }
        .accessibilityHidden(true)
    }
}

private struct HomeChatBox: View {
    let chat: ChatSessionSummary
    let isStale: Bool
    let now: Date
    let model: ChatModel?
    let action: () -> Void
    @State private var peek: ChatPeek?

    var body: some View {
        let age = HomeAge(since: Date(timeIntervalSince1970: chat.updatedAt), now: now)
        let provider = peek?.provider ?? chat.provider
        let said = peek?.said.map { "You: \($0)" }
        let problem = model?.renameProblem.flatMap { $0.chatID == chat.id ? $0.text : nil }
        let meta = isStale ? "BT's server isn't answering, so there may be a newer one"
            : [BTLive.providerName(provider), peek?.count].compactMap { $0 }.joined(separator: " · ")
        HomeBox(
            number: age.number, unit: age.unit, title: chat.label.isEmpty ? "Untitled" : chat.label, titleLines: 2,
            spoken: [said, meta, problem].compactMap { $0 }.joined(separator: ", "), action: action, rename: model?.renaming(chat)
        ) {
            VStack(alignment: .leading, spacing: 0) {
                HomeLine()
                if let said {
                    HStack(spacing: 10) {
                        if let provider { ProviderMark(provider: provider) }
                        Text(said).home(15).lineLimit(1).foregroundStyle(.mac11(.muted))
                    }
                    .padding(.vertical, 10)
                    .help(said)
                }
                HomeMeta(text: meta).padding(.top, 8)
                if let problem {
                    Text(problem).home(13).lineLimit(3).foregroundStyle(.mac11(.warn)).padding(.top, 8)
                }
            }
        }
        .task(id: "\(chat.id) \(chat.updatedAt)") {
            // An answer that didn't come leaves what was known about the same conversation.
            if let read = await model?.peek(chat.id), !Task.isCancelled { peek = read }
        }
    }
}

private struct HomeMeta: View {
    let text: String

    var body: some View {
        Text(text).home(13).lineLimit(1).foregroundStyle(.mac11(.muted)).help(text)
    }
}
