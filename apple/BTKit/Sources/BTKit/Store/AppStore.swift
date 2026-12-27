import Foundation
import Observation

/// The one store every screen reads. A block booked on Today shows up in Calendar, Focus and BT.
/// Screen-only UI state lives in the per-screen state objects (`today`, `focusScreen`, ...).
@MainActor
@Observable
public final class AppStore {
    // MARK: Clock and navigation

    public private(set) var now: Date
    /// `now` when its minute began. For clock times, ages and dates, so the views that show them aren't drawn every second.
    public private(set) var minute: Date
    public var calendar: Calendar
    public var route: AppRoute = .today {
        didSet { onRoute?(route) }
    }
    /// Called on every navigation, even to the same route, so the Mac 11 router can follow it.
    @ObservationIgnored var onRoute: ((AppRoute) -> Void)?
    public var calendarMode: CalendarMode = .week
    /// The day Calendar Day/Week/Month is showing.
    public var calendarDate: Date {
        didSet { reloadEventsIfNeeded() }
    }
    public var selectedEventID: String?
    public var selectedProjectID: String?
    public var selectedThreadID: String?

    // MARK: Shared data

    /// Timed events. All-day ones live in `allDayEvents` so they never count as busy time.
    public var events: [CalendarEvent]
    public var allDayEvents: [CalendarEvent]
    public var focus: ActiveFocusSession {
        didSet { savePlans() }
    }
    public var focusedTodaySeconds: Int
    public var focusGoalSeconds = 2 * 3600
    public var doNotDisturb = true
    public var projects: [Project] {
        didSet { savePlans() }
    }
    /// Projects removed from Code. Heartbeat reloads skip them until the repo is tracked again.
    public var hiddenProjectIDs: Set<String> {
        didSet { savePlans() }
    }
    public var memories: [Memory]
    public var todos: [TodoItem]
    public var threads: [ChatThread]
    /// Newest first.
    public var ledger: [LedgerEntry]
    public let nowPlaying: (any NowPlayingSource)?
    /// The BT server connection. BT shows sample threads while it has no address.
    public let chat: ChatModel?
    /// Set by the app after this exists. Nil where turns run on the server.
    @ObservationIgnored public var temporary: TemporaryChat?
    /// Nil in the installed BT, which has no Inbox yet.
    public let inbox: InboxModel?
    /// EventKit. Without one, `events` are sample data kept in memory.
    public let calendarSource: (any CalendarSource)?
    /// The last calendar write that failed, until one works or Calendar changes.
    public private(set) var calendarError: String?
    public private(set) var calendarSyncedAt: Date?
    /// False until events were read with access on. EventKit returns none, not an error, while it's off.
    private(set) var calendarWasRead = false
    /// The real timer the menu bar shares. Without one, `focus` is a sample session counted down here.
    public let pomodoro: PomodoroModule?
    /// VS Code sessions. Without one, `projects` are sample data.
    public let codeSource: (any CodeActivitySource)?

    /// BT Dev: no sample records, no local canned replies, and gaps are named instead of left empty.
    public let liveDataOnly: Bool

    /// When Home changes with the time of day. Says nothing about when a briefing is made.
    private(set) var homeSchedule: HomeSchedule

    func setHomeHour(_ hour: Int, for period: HomePeriod) {
        var changed = homeSchedule
        switch period {
        case .morning: changed.morning = hour
        case .afternoon: changed.afternoon = hour
        case .evening: changed.evening = hour
        }
        guard changed.isValid else { return }
        homeSchedule = changed
        savedPlans?.set(try? JSONEncoder().encode(changed), forKey: HomeSchedule.defaultsKey)
    }

    // MARK: Per-screen state

    public let today = TodayState()
    public let focusScreen = FocusScreenState()
    public let calendarScreen: CalendarScreenState
    public let code = CodeScreenState()
    public let btScreen = BTScreenState()

    private let clock: () -> Date
    private var loadedWindow: DateInterval?
    private var loadedTokens: [Int]?
    var loadedCode: (token: Int, day: Date, focusBlocks: [CalendarEvent])?
    /// Where `SavedPlans` live. Nil in tests and previews, which keep everything in memory.
    private let savedPlans: UserDefaults?
    private var lastSavedPlans: SavedPlans?

    public init(
        clock: @escaping () -> Date = { .now },
        calendar: Calendar = .bt,
        sample: SampleData? = nil,
        nowPlaying: (any NowPlayingSource)? = nil,
        chat: ChatModel? = nil,
        inbox: InboxModel? = nil,
        calendarSource: (any CalendarSource)? = nil,
        pomodoro: PomodoroModule? = nil,
        codeSource: (any CodeActivitySource)? = nil,
        savedPlans: UserDefaults? = nil,
        liveDataOnly: Bool = false
    ) {
        let start = clock()
        let sample = liveDataOnly ? SampleData.none(now: start) : sample ?? SampleData(now: start, calendar: calendar)
        self.liveDataOnly = liveDataOnly
        self.clock = clock
        self.now = start
        self.minute = Self.minute(of: start)
        self.calendar = calendar
        self.calendarDate = start
        let saved = savedPlans.flatMap(SavedPlans.load)
        homeSchedule = HomeSchedule.load(savedPlans)
        self.savedPlans = savedPlans
        self.lastSavedPlans = saved
        self.calendarScreen = CalendarScreenState(defaults: savedPlans)
        self.events = calendarSource == nil ? sample.events : []
        self.allDayEvents = calendarSource == nil ? sample.allDayEvents : []
        self.focus = pomodoro == nil ? sample.focus : ActiveFocusSession(
            taskTitle: saved?.focus.taskTitle ?? "Focus", projectID: saved?.focus.projectID,
            goals: saved?.focus.goals ?? [], startedAt: start
        )
        self.focusedTodaySeconds = pomodoro == nil ? sample.focusedTodaySeconds : 0
        self.projects = codeSource == nil ? sample.projects : saved?.savedProjects ?? []
        self.hiddenProjectIDs = Set(saved?.hiddenProjectIDs ?? [])
        self.memories = sample.memories
        self.todos = sample.todos
        self.threads = sample.threads
        self.ledger = sample.ledger
        self.nowPlaying = nowPlaying
        self.chat = chat
        self.inbox = inbox
        self.calendarSource = calendarSource
        self.pomodoro = pomodoro
        self.codeSource = codeSource
        if let pomodoro, let title = saved?.focus.taskTitle { pomodoro.label = title }
        self.selectedThreadID = sample.threads.first?.id
        if liveDataOnly { calendarScreen.nlInput = "" }
        syncFocus()
        reloadEventsIfNeeded()
        reloadProjectsIfNeeded()
        self.selectedProjectID = projects.first?.id
    }

    // MARK: Navigation

    public func open(_ link: DeepLink) {
        switch link {
        case .today:
            route = .today
        case .focus:
            route = .focus
        case let .calendar(mode, date, eventID):
            calendarMode = mode
            if let date { calendarDate = date }
            if let eventID {
                calSelect(eventID)
                if let event = event(eventID) { calendarDate = event.start }
            }
            route = .calendar
        case let .code(projectID):
            if let projectID { selectedProjectID = projectID }
            route = .code
        case let .bt(threadID, projectID):
            if let threadID {
                selectedThreadID = threadID
            } else if let projectID, !liveDataOnly {
                selectedThreadID = thread(forProject: projectID)
            }
            route = .bt
        }
    }

    // MARK: Clock

    /// Called once a second by the app shell.
    public func tick() {
        now = clock()
        let minute = Self.minute(of: now)
        if minute != self.minute { self.minute = minute }
        if let pomodoro {
            pomodoro.tick()
            syncFocus()
            reloadEventsIfNeeded()
            reloadProjectsIfNeeded()
            return
        }
        reloadEventsIfNeeded()
        reloadProjectsIfNeeded()
        guard !focus.isPaused, focus.remainingSeconds > 0 else { return }
        focus.remainingSeconds -= 1
        if focus.mode == .focus {
            focusedTodaySeconds += 1
            if focus.remainingSeconds == 0 { endFocusSegment() }
        }
    }

    private static func minute(of date: Date) -> Date {
        Date(timeIntervalSinceReferenceDate: (date.timeIntervalSinceReferenceDate / 60).rounded(.down) * 60)
    }

    // MARK: Focus

    public func toggleFocusPause() {
        guard let pomodoro else { return focus.isPaused.toggle() }
        if pomodoro.state.isRunning { pomodoro.pause() } else { pomodoro.start() }
        syncFocus()
    }

    /// +5 min adds 300s to both the time left and the total.
    public func addFiveMinutes() {
        guard let pomodoro else {
            focus.remainingSeconds += 300
            focus.plannedSeconds += 300
            return
        }
        pomodoro.extend(by: 300)
        syncFocus()
    }

    /// "End session" in focus mode, "Start session N" from a break.
    public func endOrStartNext() {
        if let pomodoro {
            // Skipping a work phase nobody started would count it and start its break.
            let state = pomodoro.state
            if state.phase == .work, !state.isRunning, !state.isPaused { return }
            pomodoro.skip()
            pomodoro.start()
            syncFocus()
            reloadEventsIfNeeded()
            return
        }
        switch focus.mode {
        case .focus: endFocusSegment()
        case .break: startNextSession()
        }
    }

    /// Starts focus from a calendar block, pre-filled with its task and plan.
    public func startFocus(from event: CalendarEvent) {
        let minutes = event.focusPlan.flatMap(Self.sessionMinutes) ?? ActiveFocusSession.focusLength / 60
        startFocus(
            on: event.title, projectID: event.linkedProjectID, seconds: minutes * 60,
            plannedCount: max(1, Int(event.duration) / (minutes * 60))
        )
    }

    /// Starts focus on a task, for as long as a work phase lasts unless `seconds` says otherwise.
    func startFocus(on title: String, projectID: String?, seconds: Int? = nil, plannedCount: Int = 4) {
        let seconds = seconds ?? pomodoro.map { Int($0.durations.work) } ?? ActiveFocusSession.focusLength
        focus = ActiveFocusSession(taskTitle: title, projectID: projectID, plannedCount: plannedCount, plannedSeconds: seconds, startedAt: now)
        if let pomodoro {
            pomodoro.startWork(length: Double(seconds), label: title)
            syncFocus()
        }
        route = .focus
    }

    /// "Add a goal" on Focus. Ignores blank text.
    public func addFocusGoal(_ title: String) {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        focus.goals.append(SessionGoal(title: trimmed))
    }

    /// Writes `SavedPlans` when the hand-set parts changed; the timer ticking alone writes nothing.
    private func savePlans() {
        guard let savedPlans else { return }
        let plans = SavedPlans(focus: focus, projects: projects, hiddenProjectIDs: hiddenProjectIDs)
        guard plans != lastSavedPlans else { return }
        plans.save(to: savedPlans)
        lastSavedPlans = plans
    }

    /// Copies the Pomodoro timer into `focus`, keeping the task, project and goals.
    private func syncFocus() {
        guard let pomodoro else { return }
        let state = pomodoro.state
        let active = state.isRunning || state.isPaused
        let planned = active ? state.phaseDuration : pomodoro.durations.duration(of: state.phase)
        let remaining = pomodoro.remaining() ?? planned
        let done = state.completedWorkPhases
        var synced = focus
        synced.mode = state.phase == .work ? .focus : .break
        synced.plannedSeconds = Int(planned)
        synced.remainingSeconds = Int(remaining.rounded(.up))
        synced.isPaused = !state.isRunning
        synced.isIdle = !active
        synced.number = state.phase == .work ? done + 1 : max(1, done)
        synced.plannedCount = max(pomodoro.durations.longBreakEvery, synced.number)
        synced.startedAt = state.startedAt ?? minute
        // Only when something changed: an idle timer would otherwise redraw every view that shows it each second.
        if synced != focus { focus = synced }
        let running = state.phase == .work ? planned - remaining : 0
        // ponytail: reads the focus log every tick; cache per day if it shows up in profiles.
        let focused = Int(pomodoro.todayFocused + running)
        if focused != focusedTodaySeconds { focusedTodaySeconds = focused }
    }

    /// Writes the focus time so far to Calendar and switches to a break.
    private func endFocusSegment() {
        let worked = focus.plannedSeconds - focus.remainingSeconds
        if worked >= 60 {
            events.append(CalendarEvent(
                title: focus.taskTitle,
                start: now.addingTimeInterval(-Double(worked)), end: now,
                kind: .focusLogged, source: .focus,
                focusPlan: "\(worked / 60) min", linkedProjectID: focus.projectID
            ))
        }
        focus.mode = .break
        focus.plannedSeconds = ActiveFocusSession.breakLength
        focus.remainingSeconds = ActiveFocusSession.breakLength
        focus.isPaused = false
    }

    private func startNextSession() {
        focus.mode = .focus
        focus.number += 1
        focus.plannedSeconds = ActiveFocusSession.focusLength
        focus.remainingSeconds = ActiveFocusSession.focusLength
        focus.isPaused = false
        focus.startedAt = now
    }

    /// "50/10" → 50, "2×25" → 25.
    static func sessionMinutes(_ plan: String) -> Int? {
        let parts = plan.split(whereSeparator: { $0 == "/" || $0 == "×" || $0 == "x" })
        // The plan comes from an event's URL, so it can say anything.
        guard parts.count == 2, let minutes = Int(plan.contains("/") ? parts[0] : parts[1]), (1...24 * 60).contains(minutes) else { return nil }
        return minutes
    }

    // MARK: Calendar

    public func event(_ id: String) -> CalendarEvent? {
        events.first { $0.id == id }
    }

    public func events(on day: Date) -> [CalendarEvent] {
        CalDates.events(on: day, in: events, calendar)
    }

    /// All-day events covering any part of `day`, multi-day ones on each day they span.
    public func allDayEvents(on day: Date) -> [CalendarEvent] {
        guard let d = calendar.dateInterval(of: .day, for: day) else { return [] }
        return allDayEvents.filter { $0.start < d.end && $0.end > d.start }.sorted { $0.title < $1.title }
    }

    @discardableResult
    public func addEvent(_ event: CalendarEvent) -> CalendarEvent? {
        guard let saved = written(event, isNew: true) else { return nil }
        events.append(saved)
        return saved
    }

    @discardableResult
    public func updateEvent(_ event: CalendarEvent) -> CalendarEvent? {
        guard let i = events.firstIndex(where: { $0.id == event.id }), let saved = written(event, isNew: false) else { return nil }
        events[i] = saved
        if selectedEventID == event.id { selectedEventID = saved.id }
        return saved
    }

    @discardableResult
    public func deleteEvent(_ id: String) -> CalendarEvent? {
        guard let i = events.firstIndex(where: { $0.id == id }) else { return nil }
        if let calendarSource, !Self.localKinds.contains(events[i].kind) {
            do {
                try calendarSource.delete(events[i])
                calendarError = nil
            } catch {
                return calendarWriteFailed(error)
            }
        }
        if selectedEventID == id { selectedEventID = nil }
        return events.remove(at: i)
    }

    /// Drafts and logged focus never go to EventKit; they live in memory.
    static let localKinds: Set<EventKind> = [.btDraft, .focusLogged]

    /// The event as the source stored it, or nil when the write failed.
    private func written(_ event: CalendarEvent, isNew: Bool) -> CalendarEvent? {
        guard let calendarSource, !Self.localKinds.contains(event.kind) else { return event }
        do {
            let saved = try isNew ? calendarSource.save(event) : calendarSource.update(event)
            calendarError = nil
            return saved
        } catch {
            return calendarWriteFailed(error)
        }
    }

    private func calendarWriteFailed(_ error: any Error) -> CalendarEvent? {
        calendarError = "Calendar couldn’t save: \(error.localizedDescription)"
        loadedTokens = nil
        reloadEventsIfNeeded()
        return nil
    }

    /// Re-reads EventKit when it changed or the window no longer covers now and the shown date.
    /// ponytail: six weeks either side; a bigger jump reloads on the next tick.
    func reloadEventsIfNeeded() {
        guard calendarSource != nil || pomodoro != nil else { return }
        let tokens = [calendarSource?.changeToken ?? 0, pomodoro?.logToken ?? 0]
        if tokens == loadedTokens, let window = loadedWindow, window.contains(now), window.contains(calendarDate) { return }
        let margin: TimeInterval = 42 * 24 * 3600
        let window = DateInterval(start: min(now, calendarDate) - margin, end: max(now, calendarDate) + margin)
        let fetched = calendarSource?.events(in: window)
        let shared = fetched?.filter { !$0.isAllDay } ?? events.filter { !Self.localKinds.contains($0.kind) }
        if let fetched { allDayEvents = fetched.filter(\.isAllDay) }
        let focusLog = pomodoro.map { loggedFocusEvents($0, in: window) } ?? events.filter { $0.kind == .focusLogged }
        events = shared + events.filter { $0.kind == .btDraft } + focusLog
        if tokens.first != loadedTokens?.first, loadedTokens != nil { calendarError = nil }
        loadedTokens = tokens
        loadedWindow = window
        calendarSyncedAt = now
        calendarWasRead = calendarSource?.hasAccess == true
        if let id = selectedEventID, event(id) == nil, !allDayEvents.contains(where: { $0.id == id }) { selectedEventID = nil }
    }

    private func loggedFocusEvents(_ pomodoro: PomodoroModule, in window: DateInterval) -> [CalendarEvent] {
        pomodoro.loggedSessions(in: window).map { interval, label in
            CalendarEvent(
                id: "focus-\(interval.start.timeIntervalSince1970)", title: label ?? "Focus",
                start: interval.start, end: interval.end, kind: .focusLogged, source: .focus,
                focusPlan: "\(Int(interval.end.timeIntervalSince(interval.start)) / 60) min"
            )
        }
    }

    /// The Calendar header: where events come from and when they last synced.
    public var calendarStatus: String {
        guard let calendarSource else { return "Sample data" }
        if let calendarError { return calendarError }
        guard calendarSource.hasAccess else { return "Calendar access is off" }
        return "Calendar — synced " + (calendarSyncedAt.map { BTFormat.clock($0, calendar) } ?? "never")
    }

    /// The next event that starts after now today (for "hard stop").
    public var nextEventToday: CalendarEvent? {
        events(on: now).first { $0.start > now && $0.kind != .deadline && $0.kind != .focusLogged }
    }

    // MARK: Projects

    public func project(_ id: String?) -> Project? {
        guard let id else { return nil }
        return projects.first { $0.id == id }
    }

    /// Re-reads coding activity when it changed or the day rolled over. Goals, roadmaps and
    /// tracked repos live here, so they carry over; `SavedPlans` keeps them for the next launch.
    func reloadProjectsIfNeeded() {
        guard let codeSource else { return }
        let day = calendar.startOfDay(for: now)
        let focusBlocks = events.filter { $0.kind == .focusLogged }
        if let loadedCode, loadedCode.token == codeSource.changeToken, loadedCode.day == day,
           loadedCode.focusBlocks == focusBlocks { return }
        // Five weeks covers this week plus the three-week average.
        let since = calendar.date(byAdding: .day, value: -35, to: day) ?? day
        let fresh = codeSource.projects(since: since).filter { !hiddenProjectIDs.contains($0.id) }.map { p in
            var p = p
            if let old = project(p.id) {
                p.name = old.name
                p.weeklyGoalHours = old.weeklyGoalHours
                p.stages = old.stages
                p.branch = old.branch
                p.bookmark = old.bookmark
                if !old.path.isEmpty { p.path = old.path }
            }
            p.activity = p.activity.map { run in
                var run = run
                run.insideFocusSessionID = focusBlocks.first { $0.start < run.end && run.start < $0.end }?.id
                return run
            }
            return p
        }
        let ids = Set(fresh.map(\.id))
        projects = fresh + projects.filter { !ids.contains($0.id) }
        loadedCode = (codeSource.changeToken, day, focusBlocks)
    }

    // MARK: BT

    public func thread(_ id: String?) -> ChatThread? {
        guard let id else { return nil }
        return threads.first { $0.id == id }
    }

    private func thread(forProject projectID: String) -> String {
        if let existing = threads.first(where: { $0.projectID == projectID }) { return existing.id }
        let name = project(projectID)?.name ?? "project"
        let new = ChatThread(title: "About \(name)", projectID: projectID)
        threads.insert(new, at: 0)
        return new.id
    }

    /// Posts a user message to BT and lets BT answer. Returns the local thread used,
    /// or nil when the message went to the server as a new conversation.
    @discardableResult
    public func sendToBT(_ text: String, threadID: String? = nil) -> String? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if let chat, btIsLive {
            guard !trimmed.isEmpty else { return nil }
            temporary?.hide()
            chat.startNewConversation()
            Task { await chat.send(trimmed) }
            return nil
        }
        guard !liveDataOnly else { return nil }
        let id: String
        if let threadID, thread(threadID) != nil {
            id = threadID
        } else {
            let new = ChatThread(title: String(trimmed.prefix(40)))
            threads.insert(new, at: 0)
            id = new.id
        }
        guard !trimmed.isEmpty, let i = threads.firstIndex(where: { $0.id == id }) else { return id }
        threads[i].messages.append(Message(role: .user, text: trimmed, time: now))
        respond(to: trimmed, in: id)
        return id
    }

    /// Records a BT write in the ledger. Every BT action also puts a `ResultCard` in its thread.
    public func record(_ entry: LedgerEntry) {
        ledger.insert(entry, at: 0)
    }

    /// Reverses a BT write in its module and marks the thread card undone.
    @discardableResult
    public func undo(_ entryID: String) -> Bool {
        guard let i = ledger.firstIndex(where: { $0.id == entryID }) else { return false }
        if ledger[i].isUndone { return true }
        switch ledger[i].undo {
        case .removeEvent(let id):
            guard deleteEvent(id) != nil else { return false }
        case .restoreEvent(let event):
            let restored = self.event(event.id) != nil ? updateEvent(event) : addEvent(event)
            guard restored != nil else { return false }
        case .removeMemory(let id):
            memories.removeAll { $0.id == id }
        case .removeTodo(let id):
            todos.removeAll { $0.id == id }
        case let .restoreStage(projectID, stage):
            if let p = projects.firstIndex(where: { $0.id == projectID }),
               let s = projects[p].stages.firstIndex(where: { $0.id == stage.id }) {
                projects[p].stages[s] = stage
            }
        }
        ledger[i].isUndone = true
        if let cardID = ledger[i].resultCardID { markCardUndone(cardID) }
        return true
    }

    private func markCardUndone(_ cardID: String) {
        for t in threads.indices {
            for m in threads[t].messages.indices {
                if let c = threads[t].messages[m].resultCards.firstIndex(where: { $0.id == cardID }) {
                    threads[t].messages[m].resultCards[c].isUndone = true
                    return
                }
            }
        }
    }
}

public extension Calendar {
    /// Gregorian, weeks start Monday.
    static var bt: Calendar {
        var c = Calendar(identifier: .gregorian)
        c.firstWeekday = 2
        return c
    }
}
