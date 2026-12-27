import Foundation

// What Home's mockups show, filled only from what BT knows. The views draw these and decide nothing.

/// The sentence over the steps.
struct HomeHeadline: Equatable {
    let strong: String
    /// Muted, on the same line.
    let rest: String

    init(_ strong: String, _ rest: String) { (self.strong, self.rest) = (strong, rest) }

    init(_ state: HomeState, hasSteps: Bool) {
        let isKnown = state.freeIntervals != nil
        switch state.period {
        case .morning:
            let day = isKnown ? Self.day(state) : state.events == .loading ? "BT is reading your calendar." : "BT can't see your calendar, so check your day first."
            self.init("Good morning, Pilot.", isKnown && hasSteps ? "\(day) Start here." : day)
        case .afternoon:
            let rest = hasSteps ? "Here's how the rest of today fits around it." : "Nothing else needs you right now."
            if let lead = state.lead {
                let name = HomeText.name(lead.event)
                self.init(name.prefix(1).uppercased() + name.dropFirst() + (lead.event.kind == .deadline ? " first." : " is next."), rest)
            } else if isKnown {
                self.init("The rest of today is open.", hasSteps ? "Here's what's worth it." : "Nothing needs you right now.")
            } else {
                self.init("Good afternoon, Pilot.", "BT can't see your calendar, so check the rest of today first.")
            }
        case .evening:
            let hour = state.calendar.component(.hour, from: state.now)
            let untilLate = Double(HomeState.lastFreeHour - hour) * 3600 - Double(state.calendar.component(.minute, from: state.now) * 60)
            if hour < state.schedule.morning || untilLate < HomeState.shortestGap {
                self.init("It's late, Pilot.", hasSteps ? "Here's where to pick up next." : "Nothing needs you right now.")
            } else if let intervals = state.freeIntervals {
                let free = intervals.reduce(0) { $0 + $1.duration }
                let steps = free == 0 ? "Here's where to pick up next." : "Here's what's worth \(Int(free / 1800) == 2 ? "it" : "them")."
                self.init(Self.evening(free), hasSteps ? steps : "Nothing needs you right now.")
            } else {
                self.init("Good evening, Pilot.", "BT can't see your calendar, so check your evening first.")
            }
        }
    }

    /// "A light morning and a full afternoon."
    private static func day(_ state: HomeState) -> String {
        let at = { (hour: Int) in state.calendar.date(bySettingHour: hour, minute: 0, second: 0, of: state.now) ?? state.now }
        let (noon, evening) = (at(state.schedule.afternoon), at(state.schedule.evening))
        let words = [(state.now, noon), (noon, evening)].map { start, end in
            let length = max(1, end.timeIntervalSince(start))
            let busy = 1 - state.gaps(from: start, to: end).reduce(0) { $0 + $1.duration } / length
            return busy < 0.01 ? "clear" : busy < 0.5 ? "light" : "full"
        }
        return words[0] == words[1] ? "A \(words[0]) day." : "A \(words[0]) morning and a \(words[1]) afternoon."
    }

    private static func evening(_ free: TimeInterval) -> String {
        let minutes = Int(free / 60)
        if minutes == 0 { return "Tonight is booked up." }
        if minutes < 60 { return "You have \(minutes) free minutes tonight." }
        let numbers = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
        let hours = minutes / 60, isHalf = minutes % 60 >= 30
        if hours == 1 { return isHalf ? "You have an hour and a half free tonight." : "You have one free hour tonight." }
        let number = numbers.indices.contains(hours) ? numbers[hours] : "\(hours)"
        return "You have \(number)\(isHalf ? " and a half" : "") free hours tonight."
    }
}

/// A part of the work behind a deadline, for the bar under the countdown.
struct HomePart: Identifiable, Equatable {
    enum State { case done, next, open }

    let id: String, name: String
    let state: State

    /// The tasks of the current stage of the project the deadline belongs to. Empty when BT doesn't know any.
    static func parts(of event: CalendarEvent, _ projects: [Project]) -> [HomePart] {
        guard event.kind == .deadline, let project = projects.first(where: { $0.id == event.linkedProjectID }),
              let stage = CodeRoadmapLabels.current(in: project) else { return [] }
        let next = stage.tasks.first { $0.status != .done }?.id
        return stage.tasks.prefix(6).map { HomePart(id: $0.id, name: $0.title, state: $0.status == .done ? .done : $0.id == next ? .next : .open) }
    }
}

/// Something in Inbox that needs the owner.
struct HomeWaiting: Identifiable, Equatable {
    let id: String, title: String, detail: String
    /// An SF Symbol.
    let icon: String
    let target: Mac11Target
}

/// One of up to three things to do next.
struct HomeStep: Identifiable, Equatable {
    enum Mark: Equatable { case open, progress(Double) }
    enum Action: Equatable {
        case inProgress
        case startFocus(title: String, projectID: String?)
        case open(String, Mac11Target)
    }

    /// The session the timer is on.
    struct Focus: Equatable {
        let title: String, project: String?, clock: String
        /// 0…1.
        let progress: Double
    }

    static let most = 3

    let id: String, title: String, detail: String
    var mark = Mark.open
    let action: Action

    /// The running session, then what's due, then one project task and one thing from Inbox, then the rest.
    /// In the evening a second project comes before Inbox.
    static func next(_ state: HomeState, focus: Focus?, projects: [Project], waiting: [HomeWaiting]) -> [HomeStep] {
        let running = focus.map { focus in
            HomeStep(
                id: "focus", title: focus.title, detail: [focus.project, "\(focus.clock) left in this focus session"].compactMap { $0 }.joined(separator: " · "),
                mark: .progress(focus.progress), action: .inProgress
            )
        }
        // Starting another task would end the session that's running.
        let work = { (title: String, projectID: String?, target: Mac11Target) -> Action in
            focus == nil ? .startFocus(title: title, projectID: projectID) : .open("Open", target)
        }
        let due = state.dueSoon.filter { HomeText.name($0) != focus?.title }.map { event in
            HomeStep(
                id: event.id, title: HomeText.name(event), detail: "Due \(HomeText.day(event, state))",
                action: work(HomeText.name(event), event.linkedProjectID, .calendar(.day, date: event.start, eventID: event.id))
            )
        }
        let tasks = HomeProject.active(projects, now: state.now, calendar: state.calendar).compactMap { active -> HomeStep? in
            guard let stage = active.milestone, let task = CodeRoadmapLabels.focusTask(in: stage), task.title != focus?.title else { return nil }
            let today = active.todaySeconds >= 60 ? "\(BTFormat.duration(active.todaySeconds)) today" : nil
            return HomeStep(
                id: task.id, title: task.title, detail: [active.name, stage.name, today].compactMap { $0 }.joined(separator: " · "),
                action: work(task.title, active.id, .projects(projectID: active.id))
            )
        }
        let inbox = waiting.map { HomeStep(id: $0.id, title: $0.title, detail: $0.detail, action: .open("Review", $0.target)) }
        let events = state.agenda.filter { !$0.isAllDay && $0.kind != .deadline && $0.id != state.lead?.event.id }.map { event in
            HomeStep(
                id: event.id, title: HomeText.name(event), detail: [HomeText.span(event, state), event.location].compactMap { $0 }.joined(separator: " · "),
                action: .open("Open", .calendar(.day, date: event.start, eventID: event.id))
            )
        }
        let first = state.period == .evening ? 2 : 1
        let ordered = [running].compactMap { $0 } + due + tasks.prefix(first) + inbox.prefix(1) + events + tasks.dropFirst(first) + inbox.dropFirst()
        return Array(ordered.prefix(most))
    }
}

/// Focused time against the daily goal.
struct HomeFocus: Equatable {
    static let parts = 18

    let number: String, unit: String
    /// Lit parts of the ring.
    let filled: Int
    /// The part after them is being worked on now.
    let isLive: Bool
}

extension HomeFocus {
    init(seconds: Int, goal: Int, isRunning: Bool) {
        let filled = goal > 0 ? min(Self.parts, seconds * Self.parts / goal) : 0
        self.init(
            number: String(format: "%d:%02d", seconds / 3600, seconds % 3600 / 60),
            unit: "of " + (goal % 3600 == 0 ? "\(goal / 3600)h" : BTFormat.duration(Double(goal))),
            filled: filled, isLive: isRunning && filled < Self.parts
        )
    }
}

/// "12" and "min ago".
struct HomeAge: Equatable {
    let number: String, unit: String
}

extension HomeAge {
    init(since date: Date, now: Date) {
        let minutes = max(0, Int(now.timeIntervalSince(date) / 60))
        let (hours, days) = (minutes / 60, minutes / 1440)
        if hours == 0 {
            self.init(number: "\(minutes)", unit: "min ago")
        } else if days == 0 {
            self.init(number: "\(hours)", unit: hours == 1 ? "hour ago" : "hours ago")
        } else {
            self.init(number: "\(days)", unit: days == 1 ? "day ago" : "days ago")
        }
    }
}

/// Something BT finished while the owner was elsewhere.
struct HomeUpdate: Identifiable, Equatable {
    let id: String, title: String
    let at: Date
    let target: Mac11Target

    /// Finished jobs and approved actions that ran, newest first.
    static func since(_ start: Date, jobs: [InboxJob], pitches: [InboxPitch]) -> [HomeUpdate] {
        let finished = jobs.filter { $0.state == .completed }.map { job in
            HomeUpdate(id: job.id, title: job.instruction, at: Date(timeIntervalSince1970: job.updatedAt), target: .chat(sessionID: job.sessionID))
        }
        let ran = pitches.flatMap { pitch in
            pitch.actions.filter { $0.state == .succeeded }.map { action in
                HomeUpdate(id: action.id, title: action.summary, at: Date(timeIntervalSince1970: action.updatedAt), target: .inbox(itemID: pitch.id))
            }
        }
        return (finished + ran).filter { $0.at >= start }.sorted { $0.at > $1.at }
    }
}

/// The middle box after noon: a running job, or whatever happened last.
enum HomeLatest: Equatable {
    case job(InboxJob)
    case updates([HomeUpdate])
    /// Stale when Firefly stopped answering, so there may be a newer one.
    case chat(ChatSessionSummary, isStale: Bool)
    /// Why there is nothing to show.
    case nothing(String)

    init(chat: SourceState<ChatSessionSummary?>, jobs: [InboxJob], updates: [HomeUpdate]) {
        let latest = chat.value ?? nil
        if let job = jobs.last(where: { [.queued, .running, .settling].contains($0.state) }) {
            self = .job(job)
        // A job's answer lands in its conversation just after the job ends.
        } else if let update = updates.first, (latest?.updatedAt ?? 0) <= update.at.timeIntervalSince1970 + 60 {
            self = .updates(updates)
        } else {
            switch chat {
            case .available(let latest?): self = .chat(latest, isStale: false)
            case .stale(let latest?): self = .chat(latest, isStale: true)
            case .available(nil), .stale(nil): self = .nothing("No conversations yet")
            case .loading: self = .nothing("Loading conversations…")
            case .unavailable(let why), .denied(let why): self = .nothing(why)
            }
        }
    }
}

/// The last thing said in a conversation, for its box.
struct ChatPeek: Equatable {
    /// The owner's last message, on one line.
    let said: String?
    /// "14 messages"
    let count: String?
    let provider: String?
}

extension ChatModel {
    /// Reads a conversation without opening it. Nil when the server can't be asked.
    func peek(_ id: String) async -> ChatPeek? {
        guard let endpoints,
              let turns = try? await makeAPI(endpoints).history(sessionID: id, branchID: nil, limit: Self.historyPage) else { return nil }
        let said = turns.last { $0.role == "user" }?.text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return ChatPeek(said: said, count: ChatText.count(turns, hasEarlier: turns.count >= Self.historyPage), provider: turns.last { $0.role == "bt" }?.compute)
    }
}

extension AppStore {
    /// What needs the owner, in the order Inbox would want it: a held-up turn first.
    var homeWaiting: [HomeWaiting] {
        let asks = (chat?.permissions.waiting?.asks ?? []).map { ask in
            HomeWaiting(id: ask.id, title: PermissionNotice(ask).title, detail: ask.title, icon: "lock.shield", target: .inbox(itemID: ask.id))
        }
        let pitches = (inbox?.pitches ?? []).filter(\.needsOwner).reversed().map { pitch in
            HomeWaiting(
                id: pitch.id, title: pitch.title, detail: pitch.actions.first(where: \.needsOwner)?.summary ?? "",
                icon: pitch.isFromAgent ? "lock.shield" : "checklist", target: .inbox(itemID: pitch.id)
            )
        }
        return asks + pitches
    }

    var homeSteps: [HomeStep] {
        let state = home
        let isOn = focus.mode == .focus && (pomodoro.map { $0.state.isRunning || $0.state.isPaused } ?? false)
        let running = isOn ? HomeStep.Focus(
            title: focus.taskTitle, project: project(focus.projectID)?.name, clock: focus.clock, progress: focus.progress
        ) : nil
        return HomeStep.next(state, focus: running, projects: projects, waiting: homeWaiting)
    }

    var homeFocus: HomeFocus {
        HomeFocus(seconds: focusedTodaySeconds, goal: focusGoalSeconds, isRunning: focus.mode == .focus && pomodoro?.state.isRunning == true)
    }

    var homeUpdates: [HomeUpdate] {
        HomeUpdate.since(home.updatesSince, jobs: inbox?.jobs ?? [], pitches: inbox?.pitches ?? [])
    }

    /// Why jobs and updates may be missing or out of date. Nil while Firefly is up to date with BT.
    var homeUpdatesGap: String? {
        switch inboxWaiting {
        case .available: nil
        case .stale: "BT's server isn't answering, so there may be more."
        case .loading, .unavailable, .denied: InboxText.home(inboxWaiting).detail
        }
    }

    var homeLatest: HomeLatest { HomeLatest(chat: latestConversation, jobs: inbox?.jobs ?? [], updates: homeUpdates) }
}

enum HomeText {
    static func name(_ event: CalendarEvent) -> String { event.title.isEmpty ? "Untitled event" : event.title }

    /// "4:00 – 5:15 PM", or "Now – 5:15 PM" once it has started.
    static func span(_ event: CalendarEvent, _ state: HomeState) -> String {
        let end = BTFormat.clockWithPeriod(event.end, state.calendar)
        guard event.start > state.now else { return "Now – \(end)" }
        let isMorning = { state.calendar.component(.hour, from: $0) < 12 }
        let start = isMorning(event.start) == isMorning(event.end)
            ? BTFormat.clock(event.start, state.calendar) : BTFormat.clockWithPeriod(event.start, state.calendar)
        return "\(start) – \(end)"
    }

    /// "10:30 AM", "tomorrow, 9:00 AM", "Wednesday, 11:59 PM".
    static func day(_ event: CalendarEvent, _ state: HomeState) -> String {
        let days = state.calendar.dateComponents([.day], from: state.calendar.startOfDay(for: state.now), to: state.calendar.startOfDay(for: event.start)).day ?? 0
        var style = Date.FormatStyle.dateTime.weekday(.wide).locale(Locale(identifier: "en_US"))
        style.timeZone = state.calendar.timeZone
        let day: String? = days <= 0 ? nil : days == 1 ? "tomorrow" : event.start.formatted(style)
        let time = event.isAllDay ? (day == nil ? "today" : nil) : BTFormat.clockWithPeriod(event.start, state.calendar)
        return [day, time].compactMap { $0 }.joined(separator: ", ")
    }

    /// Under the lead: "Tomorrow, 9:00 AM · Room 201".
    static func when(_ event: CalendarEvent, _ state: HomeState) -> String {
        let day = day(event, state)
        return [day.prefix(1).uppercased() + day.dropFirst(), event.location].compactMap { $0 }.joined(separator: " · ")
    }
}
