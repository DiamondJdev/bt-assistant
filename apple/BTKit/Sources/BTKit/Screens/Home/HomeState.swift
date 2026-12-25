import Foundation

enum HomePeriod: CaseIterable, Sendable { case morning, afternoon, evening }

/// The local hours at which Home changes.
struct HomeSchedule: Codable, Equatable, Sendable {
    static let defaultsKey = "mac11HomeSchedule"

    var isValid: Bool {
        morning >= 0 && morning < afternoon && afternoon < evening && evening <= 23
    }

    static func load(_ defaults: UserDefaults?) -> Self {
        guard let data = defaults?.data(forKey: defaultsKey),
              let schedule = try? JSONDecoder().decode(Self.self, from: data), schedule.isValid else { return Self() }
        return schedule
    }

    var morning = 5
    var afternoon = 12
    var evening = 17
}

/// What Home shows at one moment, worked out from local facts. Nothing here is kept, so a clock,
/// time zone or schedule change shows on the next tick.
struct HomeState {
    /// Free time counts up to 11 PM, as on Calendar Day, and shorter gaps aren't worth offering.
    static let lastFreeHour = CalDayRow.bedHour
    static let shortestGap: TimeInterval = 30 * 60

    let now: Date
    let calendar: Calendar
    let schedule: HomeSchedule
    /// Timed and all-day events.
    let events: SourceState<[CalendarEvent]>

    static func period(at date: Date, calendar: Calendar, schedule: HomeSchedule) -> HomePeriod {
        let hour = calendar.component(.hour, from: date)
        if hour >= schedule.morning, hour < schedule.afternoon { return .morning }
        if hour >= schedule.afternoon, hour < schedule.evening { return .afternoon }
        return .evening
    }

    var period: HomePeriod { Self.period(at: now, calendar: calendar, schedule: schedule) }

    /// The owner's own events and deadlines still to come today, all-day ones first.
    var agenda: [CalendarEvent] {
        let end = startOfDay(1)
        return (planned + deadlines).filter { $0.start < end && $0.end > now }
            .sorted { ($0.isAllDay ? 0 : 1, $0.start) < ($1.isAllDay ? 0 : 1, $1.start) }
    }

    /// Nil unless the calendar was read and is current: a gap in what BT knows is not free time.
    var freeIntervals: [DateInterval]? {
        guard case .available = events,
              let end = calendar.date(bySettingHour: Self.lastFreeHour, minute: 0, second: 0, of: now) else { return nil }
        var free: [DateInterval] = []
        var from = now
        for event in agenda where !event.isAllDay && event.kind != .deadline && event.start < end {
            if event.start.timeIntervalSince(from) >= Self.shortestGap { free.append(DateInterval(start: from, end: event.start)) }
            from = max(from, event.end)
        }
        if end.timeIntervalSince(from) >= Self.shortestGap { free.append(DateInterval(start: from, end: end)) }
        return free
    }

    /// The countdown to the next event today or tomorrow.
    struct Lead: Equatable {
        let event: CalendarEvent
        let number: String
        let unit: String
    }

    var lead: Lead? {
        let end = startOfDay(2)
        guard case .available = events,
              let next = planned.filter({ !$0.isAllDay && $0.start > now && $0.start < end }).min(by: { $0.start < $1.start })
        else { return nil }
        let minutes = Int((next.start.timeIntervalSince(now) / 60).rounded(.up))
        let (hours, rest) = (minutes / 60, minutes % 60)
        if hours == 0 { return Lead(event: next, number: "\(minutes)", unit: minutes == 1 ? "minute" : "minutes") }
        // From ten hours on, "13:30 hours" would read as a time of day; the exact time is below it anyway.
        let number = hours >= 10 ? "\(Int((Double(minutes) / 60).rounded()))" : rest == 0 ? "\(hours)" : String(format: "%d:%02d", hours, rest)
        return Lead(event: next, number: number, unit: minutes == 60 ? "hour" : "hours")
    }

    /// Still due today or tomorrow.
    var dueSoon: [CalendarEvent] {
        let end = startOfDay(2)
        return deadlines.filter { $0.end > now && $0.start < end }.sorted { $0.start < $1.start }
    }

    private var deadlines: [CalendarEvent] { (events.value ?? []).filter { $0.kind == .deadline } }

    /// Without deadlines, logged focus or BT's own drafts.
    private var planned: [CalendarEvent] {
        (events.value ?? []).filter { ![.deadline, .focusLogged, .btDraft].contains($0.kind) }
    }

    private func startOfDay(_ offset: Int) -> Date {
        let today = calendar.startOfDay(for: now)
        return calendar.date(byAdding: .day, value: offset, to: today) ?? today.addingTimeInterval(Double(offset) * 86_400)
    }
}

/// A project worked on in the last week.
struct HomeProject: Identifiable, Equatable {
    let id: String
    let name: String
    let todaySeconds: TimeInterval
    /// Since Monday, as in Projects.
    let weekSeconds: TimeInterval
    let milestone: RoadmapStage?

    /// Latest work first.
    static func active(_ projects: [Project], now: Date, calendar: Calendar) -> [HomeProject] {
        let weekAgo = now.addingTimeInterval(-7 * 86_400)
        let today = calendar.dateInterval(of: .day, for: now) ?? DateInterval(start: now, duration: 0)
        return projects
            .compactMap { project in project.activity.map(\.end).max().map { (project, $0) } }
            .filter { $0.1 > weekAgo }
            .sorted { $0.1 > $1.1 }
            .map { project, _ in
                let week = CodeWeek(activity: project.activity, now: now, calendar: calendar)
                return HomeProject(
                    id: project.id, name: project.name, todaySeconds: week.minutes(in: today) * 60,
                    weekSeconds: week.weekMinutes * 60, milestone: project.stages.first { $0.status == .current }
                )
            }
    }
}

extension AppStore {
    var home: HomeState {
        // Whole minutes, or the countdown and the free time beside it could differ by one.
        let minute = calendar.dateInterval(of: .minute, for: now)?.start ?? now
        return HomeState(now: minute, calendar: calendar, schedule: homeSchedule, events: homeEvents)
    }

    var homeEvents: SourceState<[CalendarEvent]> {
        let availability = calendarAvailability
        switch availability {
        case .missing: return .unavailable(availability.problem ?? "")
        case .denied: return .denied(availability.problem ?? "")
        // A failed save says nothing against what was read.
        case .available, .failed: return calendarWasRead ? .available(events + allDayEvents) : .loading
        }
    }

    /// The conversation used last; `available(nil)` when the server has none.
    var latestConversation: SourceState<ChatSessionSummary?> {
        guard let chat, btIsLive else { return .unavailable("No server set") }
        guard chat.hasLoadedSessions else {
            return chat.isReachable == false ? .unavailable("BT's server isn't answering") : .loading
        }
        let latest = chat.sessions.max { $0.updatedAt < $1.updatedAt }
        return chat.isReachable == false ? .stale(latest) : .available(latest)
    }
}

extension Mac11Router {
    func openFromHome(_ event: CalendarEvent) {
        open(.calendar(.day, date: event.start, eventID: event.id))
    }

    /// Why Home can't send right now. The text stays on Home until it can.
    var homeSendProblem: String? {
        guard let chat = store.chat, store.btIsLive else { return "Set the server address in Settings to send this." }
        if chat.stuckTurn != nil { return "A reply in Chat couldn't be saved. Open Chat to deal with it first." }
        if chat.isSending { return "BT is still answering in Chat." }
        return switch chat.isReachable {
        case true?: nil
        case false?: "BT's server isn't answering. Your message stays here until it's back."
        case nil: "Connecting to BT's server…"
        }
    }

    /// Starts a new conversation with Home's text and shows it.
    func sendFromHome() {
        let text = store.today.draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, homeSendProblem == nil, let chat = store.chat else { return }
        store.today.draft = ""
        store.temporary?.hide()
        chat.startNewConversation()
        open(.chat())
        Task { await chat.send(text) }
    }
}
