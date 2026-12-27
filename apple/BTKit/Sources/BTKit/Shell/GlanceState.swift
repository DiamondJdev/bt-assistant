import Foundation

enum GlanceItem: Equatable {
    case focus(title: String, endsAt: Date, duration: TimeInterval, isBreak: Bool)
    case paused(title: String, remaining: TimeInterval, duration: TimeInterval, isBreak: Bool)
    case event(CalendarEvent)
    case pitch(id: String, title: String, count: Int)
    case coding(projectID: String, name: String, since: Date)
    case deadline(CalendarEvent)

    var target: Mac11Target {
        switch self {
        case .focus, .paused: .focus
        case let .event(event), let .deadline(event): .calendar(.day, date: event.start, eventID: event.id)
        case let .pitch(id, _, _): .inbox(itemID: id)
        case let .coding(projectID, _, _): .projects(projectID: projectID)
        }
    }
}

struct GlanceState {
    struct Row: Identifiable {
        let id: String
        let icon: String
        let title: String
        var detail: String? = nil
        let target: Mac11Target
    }

    let hero: GlanceItem?
    let rows: [Row]
    let warnings: [Row]
    let nextEvent: CalendarEvent?

    static func select(at now: Date, candidates: [GlanceItem]) -> GlanceItem? {
        candidates.enumerated().compactMap { index, item -> (Int, Date, Int, GlanceItem)? in
            switch item {
            case let .focus(_, end, _, _) where end > now: (0, end, index, item)
            // Ahead of an event, because only this menu shows it while the window is closed.
            case .paused: (0, now, index, item)
            case let .event(event) where !event.isAllDay && (0...900).contains(event.start.timeIntervalSince(now)):
                (1, event.start, index, item)
            case let .pitch(_, _, count) where count > 0: (2, now, index, item)
            case let .coding(_, _, start) where start <= now: (3, start, index, item)
            case let .deadline(event) where (event.isAllDay ? event.end : event.start) > now:
                (4, event.isAllDay ? event.end : event.start, index, item)
            default: nil
            }
        }
        .min { ($0.0, $0.1, $0.2) < ($1.0, $1.1, $1.2) }?.3
    }

    init(at now: Date, calendar: Calendar, events: SourceState<[CalendarEvent]>,
         inbox: SourceState<Int> = .unavailable("Inbox is unavailable"), candidates: [GlanceItem] = [],
         hub: Mac11StatusFacts.Hub = .none) {
        let dayEnd = calendar.dateInterval(of: .day, for: now)?.end ?? now
        let read: [CalendarEvent]?
        if case let .available(events) = events { read = events } else { read = nil }
        let future = read?.filter { $0.start >= now }.sorted { ($0.start, $0.id) < ($1.start, $1.id) } ?? []
        let nextEvent = future.first { !$0.isAllDay && ![.deadline, .focusLogged, .btDraft].contains($0.kind) }
        let eventToday = nextEvent.flatMap { $0.start < dayEnd ? $0 : nil }
        let due = read?.filter { $0.kind == .deadline && ($0.isAllDay ? $0.end : $0.start) > now }
            .min { ($0.isAllDay ? $0.end : $0.start, $0.id) < ($1.isAllDay ? $1.end : $1.start, $1.id) }
        self.nextEvent = nextEvent
        hero = Self.select(at: now, candidates: candidates + [nextEvent.map(GlanceItem.event), due.map(GlanceItem.deadline)].compactMap { $0 })

        let inboxTitle: String = switch inbox {
        case .available(0): "Inbox is clear"
        case let .available(count): "\(count) waiting in Inbox"
        case .loading: "Checking Inbox…"
        case .stale: "Inbox count is out of date"
        case .unavailable, .denied: "Inbox unavailable"
        }
        rows = [
            Row(id: "inbox", icon: "tray", title: inboxTitle, target: .inbox()),
            Row(id: "event", icon: "calendar", title: eventToday?.title ??
                (read == nil ? "Next event unknown" : "Nothing else on your calendar today"),
                detail: eventToday.map { BTFormat.clockWithPeriod($0.start, calendar) },
                target: eventToday.map { GlanceItem.event($0).target } ?? .calendar(.day, date: now)),
            Row(id: "deadline", icon: "doc.text", title: due?.title ??
                (read == nil ? "Next deadline unknown" : "Nothing due on your calendar"),
                detail: due.map { $0.start.formatted($0.isAllDay ? .dateTime.weekday(.abbreviated) : .dateTime.weekday(.abbreviated).hour().minute()) },
                target: due.map { GlanceItem.deadline($0).target } ?? .calendar(.day, date: now)),
        ]

        let calendarProblem: String? = switch events {
        case let .unavailable(message), let .denied(message): message
        case .stale: "Calendar may be out of date"
        case .available, .loading: nil
        }
        var warnings: [Row] = []
        if let calendarProblem {
            warnings.append(Row(id: "calendar-problem", icon: "exclamationmark.triangle", title: calendarProblem,
                                target: .settings(.integrations)))
        }
        if case let .offline(name) = hub {
            warnings.append(Row(id: "hub-problem", icon: "exclamationmark.triangle", title: "\(name) offline",
                                target: .settings(.general)))
        }
        self.warnings = warnings
    }

    @MainActor init(store: AppStore, at now: Date) {
        var candidates: [GlanceItem] = []
        if let timer = store.pomodoro {
            let state = timer.state, title = timer.label ?? "Focus"
            if let end = state.endsAt {
                candidates.append(.focus(title: title, endsAt: end, duration: state.phaseDuration, isBreak: state.phase != .work))
            } else if let remaining = state.pausedRemaining {
                candidates.append(.paused(title: title, remaining: remaining, duration: state.phaseDuration, isBreak: state.phase != .work))
            }
        }
        if let session = (store.codeSource as? CodingModule)?.openSession,
           let project = store.project(session.project.lowercased()) {
            candidates.append(.coding(projectID: project.id, name: project.name, since: session.start))
        }
        if let count = store.inboxWaiting.value, let ask = store.chat?.permissions.waiting?.asks.first {
            candidates.append(.pitch(id: ask.id, title: PermissionNotice(ask).title, count: count))  // a turn is held up
        } else if case .available(let count) = store.inboxWaiting, let pitch = store.inbox?.pitches.first(where: \.needsOwner) {
            candidates.append(.pitch(id: pitch.id, title: pitch.title, count: count))
        }
        self.init(at: now, calendar: store.calendar, events: store.homeEvents,
                  inbox: store.inboxWaiting, candidates: candidates,
                  hub: Mac11StatusFacts(store: store, calendar: store.calendarAvailability).hub)
    }
}
