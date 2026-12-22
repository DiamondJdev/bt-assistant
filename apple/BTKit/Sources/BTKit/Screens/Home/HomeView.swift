import SwiftUI

/// Home: the next thing on the calendar, then what matters at this time of day.
struct HomeView: View {
    let store: AppStore
    let router: Mac11Router

    var body: some View {
        let state = store.home
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 32) {
                    HStack(alignment: .top, spacing: 48) {
                        VStack(alignment: .leading, spacing: 32) {
                            HomeLead(state: state, router: router)
                            if state.period == .morning {
                                HomeBox(title: "Morning briefing", detail: "Not available yet. BT will write it on the server in a later version.")
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        .frame(width: 320, alignment: .leading)
                        VStack(alignment: .leading, spacing: 32) { sections(state) }
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    Rectangle().fill(.mac11(.line)).frame(height: 1)
                    HomeBand(store: store, router: router)
                }
                .padding(.horizontal, 48)
                .padding(.vertical, 32)
            }
            .scrollBounceBehavior(.basedOnSize)
            HomeComposer(state: store.today, router: router)
                .padding(.horizontal, 48)
                .padding(.vertical, 16)
        }
    }

    @ViewBuilder private func sections(_ state: HomeState) -> some View {
        switch state.period {
        case .morning:
            HomeTimeline(title: "Good morning. Here's today.", state: state, router: router)
            projects
        case .afternoon:
            HomeTimeline(title: "The rest of today", state: state, router: router)
        case .evening:
            projects
            HomeDeadlines(state: state, router: router)
        }
    }

    private var projects: some View {
        HomeProjects(projects: HomeProject.active(store.projects, now: store.now, calendar: store.calendar), store: store, router: router)
    }
}

private struct HomeLead: View {
    let state: HomeState
    let router: Mac11Router

    var body: some View {
        if let lead = state.lead {
            Button { router.openFromHome(lead.event) } label: {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(lead.number).mac11(.display)
                        Text(lead.unit).mac11(.title).foregroundStyle(.mac11(.muted))
                    }
                    Text("until \(HomeText.title(lead.event))").mac11(.title).lineLimit(3)
                    Text(HomeText.when(lead.event, state)).mac11(.read).foregroundStyle(.mac11(.muted)).lineLimit(2)
                }
                .multilineTextAlignment(.leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityElement(children: .combine)
            .accessibilityHint("Opens Calendar")
        } else {
            switch state.events {
            case .available:
                Text("Nothing else starts today or tomorrow.").mac11(.title)
            case .loading:
                Text("Reading your calendar…").mac11(.title).foregroundStyle(.mac11(.muted))
            case .stale:
                gap("Your calendar may be out of date")
            case .unavailable(let why), .denied(let why):
                gap(why)
            }
        }
    }

    private func gap(_ why: String) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(why).mac11(.title)
            Text("BT can't tell when you're free or what's next.").mac11(.read).foregroundStyle(.mac11(.muted))
            // Calendar explains the problem and links to System Settings.
            Button("Open Calendar") { router.select(.calendar) }.buttonStyle(.mac11()).padding(.top, 8)
        }
    }
}

/// Today's remaining events with the free time between them.
private struct HomeTimeline: View {
    let title: String
    let state: HomeState
    let router: Mac11Router

    private enum Row: Identifiable {
        case event(CalendarEvent), free(DateInterval)

        var id: String {
            switch self {
            case .event(let event): event.id
            case .free(let gap): "free-\(gap.end.timeIntervalSince1970)"
            }
        }

        var start: Date {
            switch self {
            case .event(let event): event.start
            case .free(let gap): gap.start
            }
        }
    }

    var body: some View {
        HomeSection(title: title) {
            let agenda = state.agenda
            let allDay = agenda.filter(\.isAllDay).map(Row.event)
            let timed = (agenda.filter { !$0.isAllDay }.map(Row.event) + (state.freeIntervals ?? []).map(Row.free))
                .sorted { $0.start < $1.start }
            let rows = allDay + timed
            if state.events.value == nil {
                HomeNote(text: state.events == .loading ? "Reading your calendar…" : "BT can't see today's events.")
            } else if rows.isEmpty {
                HomeNote(text: "Nothing left on your calendar today.")
            } else {
                Mac11Group {
                    ForEach(rows) { row in
                        let isFirst = row.id == rows.first?.id
                        switch row {
                        case .event(let event):
                            HomeEventRow(event: event, time: HomeText.span(event, state), isFirst: isFirst, router: router)
                        case .free(let gap):
                            Mac11Row(isFirst: isFirst) {
                                Text(HomeText.span(gap, state)).frame(width: HomeText.timeWidth, alignment: .leading)
                                Text("Free for \(BTFormat.duration(gap.duration))")
                            }
                            .foregroundStyle(.mac11(.muted))
                            .accessibilityElement(children: .combine)
                        }
                    }
                }
            }
        }
    }
}

private struct HomeProjects: View {
    let projects: [HomeProject]
    let store: AppStore
    let router: Mac11Router

    var body: some View {
        HomeSection(title: "Projects this week") {
            if projects.isEmpty {
                HomeNote(text: "BT hasn't seen any coding in the last 7 days." + (store.liveDataOnly ? " BT Dev keeps its own history." : ""))
            } else {
                Mac11Group {
                    ForEach(projects.prefix(4)) { project in
                        HomeRowButton(isFirst: project.id == projects.first?.id, hint: "Opens Projects") {
                            router.open(.projects(projectID: project.id))
                        } content: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(project.name).mac11(.head).lineLimit(1)
                                Text(milestone(project)).mac11(.meta).foregroundStyle(.mac11(.muted)).lineLimit(1)
                            }
                            Spacer(minLength: 16)
                            Text("\(BTFormat.duration(project.todaySeconds)) today · \(BTFormat.duration(project.weekSeconds)) this week")
                                .mac11(.meta)
                                .foregroundStyle(.mac11(.muted))
                                .lineLimit(1)
                        }
                    }
                }
            }
        }
    }

    private func milestone(_ project: HomeProject) -> String {
        guard let stage = project.milestone else { return "No roadmap yet" }
        guard let target = stage.targetDate else { return "Next: \(stage.name)" }
        return "Next: \(stage.name) by \(BTFormat.monthDay(target, store.calendar))"
    }
}

private struct HomeDeadlines: View {
    let state: HomeState
    let router: Mac11Router

    var body: some View {
        HomeSection(title: "Due today and tomorrow") {
            let due = state.dueSoon
            if !due.isEmpty {
                Mac11Group {
                    ForEach(due) { event in
                        HomeEventRow(
                            event: event, time: HomeText.day(event, state),
                            isFirst: event.id == due.first?.id, router: router
                        )
                    }
                }
            }
            // Nothing reads assignments yet, so an empty list would claim too much.
            HomeNote(text: state.events.value == nil
                ? "BT can't see your deadlines."
                : "BT only knows deadlines it saved to your calendar. It can't read your assignments yet, so check those yourself.")
        }
    }
}

/// Three boxes that lead somewhere: focus time, the latest conversation, and Inbox.
private struct HomeBand: View {
    let store: AppStore
    let router: Mac11Router

    var body: some View {
        HStack(alignment: .top, spacing: 16) {
            HomeBox(number: BTFormat.duration(Double(store.focusedTodaySeconds)), title: "Focused today") { router.open(.focus) }
            latest
            HomeBox(title: "Inbox isn't ready yet", detail: "This doesn't mean there is nothing waiting.") { router.open(.inbox()) }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private var latest: some View {
        let source = store.latestConversation
        let conversation = source.value ?? nil
        let detail = switch source {
        case .loading: "Loading conversations…"
        case .available: conversation == nil ? "Ask BT something below to start one." : "Latest conversation"
        case .stale: "BT's server isn't answering, so there may be a newer one."
        case .unavailable(let why), .denied(let why): why
        }
        return HomeBox(
            number: conversation.map { HomeText.age(Date(timeIntervalSince1970: $0.updatedAt), store.now, store.calendar) },
            title: conversation.map { $0.label.isEmpty ? "Untitled" : $0.label } ?? (source == .available(nil) ? "No conversations yet" : "Latest conversation"),
            detail: detail
        ) {
            router.open(.chat(sessionID: conversation?.id))
        }
    }
}

private struct HomeBox: View {
    var number: String?
    let title: String
    var detail: String?
    /// Nil when there is nothing to open yet.
    var action: (() -> Void)?
    @State private var hovering = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        if let action {
            Button(action: action) { face }
                .buttonStyle(.plain)
                .onHover { hovering = $0 }
                .animation(Mac11.animation(panel: false, reduceMotion: reduceMotion), value: hovering)
        } else {
            face.accessibilityElement(children: .combine)
        }
    }

    private var face: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.l, style: .continuous)
        return HStack(alignment: .top, spacing: 8) {
            VStack(alignment: .leading, spacing: 4) {
                if let number { Text(number).mac11(.stat).lineLimit(1) }
                Text(title).mac11(.head).lineLimit(2)
                if let detail { Text(detail).mac11(.meta).foregroundStyle(.mac11(.muted)) }
            }
            .multilineTextAlignment(.leading)
            Spacer(minLength: 0)
            if action != nil {
                Image(systemName: "arrow.up.right").foregroundStyle(.mac11(hovering ? .ink : .muted)).accessibilityHidden(true)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(.mac11(hovering ? .raise : .panel), in: shape)
        .overlay(shape.strokeBorder(.mac11(.line)))
        .contentShape(shape)
        .contentShape(.focusEffect, shape)
    }
}

/// One send starts a new conversation. While it can't, the text stays and the reason shows.
private struct HomeComposer: View {
    @Bindable var state: TodayState
    let router: Mac11Router

    var body: some View {
        let problem = router.homeSendProblem
        let shape = RoundedRectangle(cornerRadius: 14, style: .continuous)
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .bottom, spacing: 12) {
                TextField("Ask BT, or tell it what you're starting…", text: $state.draft, axis: .vertical)
                    .textFieldStyle(.plain)
                    .mac11(.read)
                    .lineLimit(1...5)
                    .onSubmit(router.sendFromHome)
                    .accessibilityLabel("Message BT")
                    .frame(minHeight: 30)
                Button(action: router.sendFromHome) { Image(systemName: "arrow.up") }
                    .buttonStyle(.mac11(.primary))
                    .disabled(problem != nil || state.draft.allSatisfy(\.isWhitespace))
                    .accessibilityLabel("Send")
            }
            .padding(12)
            .background(.mac11(.panel), in: shape)
            .overlay(shape.strokeBorder(.mac11(.edge)))
            if let problem {
                Text(problem).mac11(.meta).foregroundStyle(.mac11(.muted)).padding(.horizontal, 12)
            }
        }
    }
}

// MARK: Pieces

private struct HomeSection<Content: View>: View {
    let title: String
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(title).mac11(.title).accessibilityAddTraits(.isHeader)
            content
        }
    }
}

private struct HomeNote: View {
    let text: String

    var body: some View {
        Text(text).mac11(.body).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true)
    }
}

private struct HomeEventRow: View {
    let event: CalendarEvent
    let time: String
    let isFirst: Bool
    let router: Mac11Router

    var body: some View {
        HomeRowButton(isFirst: isFirst, hint: "Opens Calendar") { router.openFromHome(event) } content: {
            Text(time).foregroundStyle(.mac11(.muted)).frame(width: HomeText.timeWidth, alignment: .leading)
            // The name keeps its room; a long address is cut first.
            Text(HomeText.title(event)).mac11(.body, semibold: true).lineLimit(1).layoutPriority(1)
            Spacer(minLength: 16)
            if let location = event.location {
                Text(location).mac11(.meta).foregroundStyle(.mac11(.muted)).lineLimit(1)
            }
        }
    }
}

private struct HomeRowButton<Content: View>: View {
    let isFirst: Bool
    let hint: String
    let action: () -> Void
    @ViewBuilder let content: Content
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Mac11Row(isFirst: isFirst) { content }
                .background(hovering ? .mac11(.raise) : .clear)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .accessibilityHint(hint)
    }
}

private enum HomeText {
    static let timeWidth: CGFloat = 168

    static func title(_ event: CalendarEvent) -> String {
        let title = event.title.isEmpty ? "Untitled event" : event.title
        return event.kind == .deadline ? "\(title) due" : title
    }

    static func span(_ event: CalendarEvent, _ state: HomeState) -> String {
        if event.isAllDay { return "All day" }
        if event.kind == .deadline { return BTFormat.clockWithPeriod(event.start, state.calendar) }
        return span(DateInterval(start: event.start, end: max(event.start, event.end)), state)
    }

    /// "4:00 – 5:15 PM", or "Now – 5:15 PM" once it has started.
    static func span(_ interval: DateInterval, _ state: HomeState) -> String {
        let end = BTFormat.clockWithPeriod(interval.end, state.calendar)
        guard interval.start > state.now else { return "Now – \(end)" }
        let isMorning = { state.calendar.component(.hour, from: $0) < 12 }
        let start = isMorning(interval.start) == isMorning(interval.end)
            ? BTFormat.clock(interval.start, state.calendar) : BTFormat.clockWithPeriod(interval.start, state.calendar)
        return "\(start) – \(end)"
    }

    /// "10:30 AM · Room 201", with "Tomorrow" when it is.
    static func when(_ event: CalendarEvent, _ state: HomeState) -> String {
        [day(event, state), event.location].compactMap { $0 }.joined(separator: " · ")
    }

    static func day(_ event: CalendarEvent, _ state: HomeState) -> String {
        let day = state.calendar.isDate(event.start, inSameDayAs: state.now) ? "" : "Tomorrow, "
        return day + (event.isAllDay ? "all day" : BTFormat.clockWithPeriod(event.start, state.calendar))
    }

    static func age(_ date: Date, _ now: Date, _ calendar: Calendar) -> String {
        let age = now.timeIntervalSince(date)
        if age < 60 { return "Just now" }
        return age < 86_400 ? "\(BTFormat.duration(age)) ago" : BTFormat.monthDay(date, calendar)
    }
}
