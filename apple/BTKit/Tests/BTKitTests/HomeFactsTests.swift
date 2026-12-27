import Foundation
import Testing
@testable import BTKit

/// What each part of Home's mockups may say, given what BT knows.
@Suite @MainActor struct HomeFactsTests {
    private var chicago: Calendar {
        var calendar = Calendar.bt
        calendar.timeZone = TimeZone(identifier: "America/Chicago")!
        return calendar
    }

    /// October 22, 2026 in Chicago unless told otherwise.
    private func at(_ hour: Int, _ minute: Int = 0, day: Int = 22) -> Date {
        chicago.date(from: DateComponents(year: 2026, month: 10, day: day, hour: hour, minute: minute))!
    }

    private func event(
        _ id: String, _ start: Date, _ end: Date? = nil, kind: EventKind = .classSession, isAllDay: Bool = false, project: String? = nil
    ) -> CalendarEvent {
        CalendarEvent(id: id, title: id, start: start, end: end ?? start, kind: kind, source: .apple, linkedProjectID: project, isAllDay: isAllDay)
    }

    private func state(_ events: [CalendarEvent], now: Date) -> HomeState { state(.available(events), now: now) }

    private func state(_ events: SourceState<[CalendarEvent]>, now: Date) -> HomeState {
        HomeState(now: now, calendar: chicago, schedule: HomeSchedule(), events: events)
    }

    private func project(_ id: String, _ tasks: [RoadmapTaskStatus], workedAt: Date) -> Project {
        Project(
            id: id, name: id, path: "", stack: "",
            stages: [RoadmapStage(index: 1, name: "Ship", status: .current, tasks: tasks.enumerated().map {
                RoadmapTask(id: "\(id)-\($0)", title: "\(id) task \($0)", status: $1)
            })],
            activity: [CodingActivity(start: workedAt, end: workedAt + 1800, projectID: id, source: .agent)]
        )
    }

    // MARK: Lead

    @Test func theLeadIsTheNextEventInTheMorningAndTheNextDeadlineAfterNoon() {
        let events = [event("class", at(16), at(17)), event("report", at(23, 59, day: 24), kind: .deadline)]
        #expect(state(events, now: at(8)).lead?.event.id == "class")
        let afternoon = state(events, now: at(14)).lead
        #expect(afternoon?.event.id == "report" && afternoon?.number == "58" && afternoon?.unit == "hours")
        #expect(state([events[1]], now: at(8)).lead?.event.id == "report")
        #expect(state([events[0]], now: at(14)).lead?.event.id == "class")
        // Too far off to lead.
        #expect(state([event("far", at(9, day: 30), kind: .deadline)], now: at(14)).lead == nil)
    }

    @Test func aFarDeadlineCountsWholeDays() {
        let lead = state([event("report", at(9, day: 27), kind: .deadline)], now: at(14)).lead
        #expect(lead?.number == "4" && lead?.unit == "days")
    }

    @Test func anAllDayDeadlineIsDueWhenItsDayEnds() {
        let lead = state([event("report", at(0), at(0, day: 23), kind: .deadline, isAllDay: true)], now: at(14)).lead
        #expect(lead?.number == "10" && lead?.unit == "hours")
    }

    @Test func aDeadlinesPartsComeFromItsProject() {
        let projects = [project("bt", [.done, .inProgress, .todo, .needsYou], workedAt: at(9))]
        let parts = HomePart.parts(of: event("report", at(20), kind: .deadline, project: "bt"), projects)
        #expect(parts.map(\.state) == [.done, .next, .open, .open] && parts.first?.name == "bt task 0")
        #expect(HomePart.parts(of: event("report", at(20), kind: .deadline), projects).isEmpty)
        #expect(HomePart.parts(of: event("class", at(20), project: "bt"), projects).isEmpty)
    }

    // MARK: Day strip

    @Test func theStripShowsTheDayFromEightToMidnight() throws {
        let strip = try #require(state([
            event("early", at(7), at(9)), event("class", at(16), at(18)), event("draft", at(20), at(22), kind: .btDraft),
            event("logged", at(10), at(11), kind: .focusLogged), event("due", at(12), kind: .deadline), event("tomorrow", at(9, day: 23), at(10, day: 23)),
        ], now: at(12)).strip)
        #expect(strip.blocks.map(\.id) == ["early", "class", "draft"])
        #expect(strip.blocks[0].start == 0 && strip.blocks[0].end == 1.0 / 16)
        #expect(strip.blocks[1].start == 0.5 && strip.blocks[1].end == 0.625)
        #expect(strip.blocks.map(\.isSuggested) == [false, false, true])
        #expect(strip.now == 0.25)
    }

    /// Late in the evening the strip follows the lead to tomorrow, where "now" has no place.
    @Test func theStripShowsTheLeadsDay() throws {
        let strip = try #require(state([event("today", at(9), at(10)), event("tomorrow", at(9, day: 23), at(10, day: 23))], now: at(20)).strip)
        #expect(strip.blocks.map(\.id) == ["tomorrow"] && strip.now == nil)
        #expect(state([], now: at(7)).strip?.now == nil)
    }

    @Test func anUnreadCalendarHasNoStrip() {
        for gap in [SourceState<[CalendarEvent]>.loading, .stale([]), .unavailable("off"), .denied("off")] {
            #expect(state(gap, now: at(9)).strip == nil)
        }
    }

    @Test func todaysEventsCountTheOwnersOwnWhetherOverOrNot() {
        let events = [
            event("over", at(7), at(8)), event("later", at(16), at(17)), event("holiday", at(0), at(0, day: 23), isAllDay: true),
            event("draft", at(18), at(19), kind: .btDraft), event("due", at(20), kind: .deadline), event("tomorrow", at(9, day: 23), at(10, day: 23)),
        ]
        #expect(state(events, now: at(9)).eventsToday == 3)
        #expect(state(.stale(events), now: at(9)).eventsToday == nil)
    }

    // MARK: Headline

    private func headline(_ events: SourceState<[CalendarEvent]>, _ now: Date) -> HomeHeadline {
        HomeHeadline(state(events, now: now), hasSteps: true)
    }

    @Test func theMorningSaysHowFullEachHalfIs() {
        #expect(headline(.available([event("class", at(12), at(16))]), at(8)) == HomeHeadline("Good morning, Pilot.", "A clear morning and a full afternoon. Start here."))
        #expect(headline(.available([]), at(8)).rest == "A clear day. Start here.")
        #expect(headline(.available([event("a", at(10), at(11)), event("b", at(13), at(14))]), at(8)).rest == "A light day. Start here.")
    }

    @Test func theAfternoonNamesWhatComesFirst() {
        let class4 = event("Chemistry", at(16), at(17))
        #expect(headline(.available([class4, event("Lab report", at(20, day: 24), kind: .deadline)]), at(14)).strong == "Lab report first.")
        #expect(headline(.available([class4]), at(14)).strong == "Chemistry is next.")
        #expect(headline(.available([class4]), at(14)).rest == "Here's how the rest of today fits around it.")
        #expect(headline(.available([event("gym with Sam", at(16), at(17))]), at(14)).strong == "Gym with Sam is next.")
        #expect(headline(.available([]), at(14)).strong == "The rest of today is open.")
    }

    @Test func theEveningCountsFreeTime() {
        #expect(headline(.available([event("a", at(19), at(21))]), at(19)) == HomeHeadline("You have two free hours tonight.", "Here's what's worth them."))
        #expect(headline(.available([]), at(21, 30)).strong == "You have an hour and a half free tonight.")
        #expect(headline(.available([]), at(22)).strong == "You have one free hour tonight.")
        #expect(headline(.available([event("a", at(19), at(22, 15))]), at(19)).strong == "You have 45 free minutes tonight.")
        #expect(headline(.available([event("a", at(19), at(23))]), at(19)).strong == "Tonight is booked up.")
        #expect(headline(.available([]), at(1)).strong == "It's late, Pilot.")
        #expect(headline(.available([]), at(23, 30)).strong == "It's late, Pilot.")
    }

    @Test func anUnreadCalendarIsNeverCalledFree() {
        for now in [at(8), at(14), at(20)] {
            for gap in [SourceState<[CalendarEvent]>.loading, .stale([]), .unavailable("off"), .denied("off")] {
                let words = headline(gap, now)
                #expect(!"\(words.strong) \(words.rest)".contains("free") && !words.rest.contains("clear") && !words.strong.contains("open"))
            }
        }
    }

    // MARK: Steps

    @Test func stepsPutTheRunningSessionAndWhatsDueFirst() {
        let projects = [project("bt", [.done, .inProgress], workedAt: at(9))]
        let pitch = HomeWaiting(id: "p", title: "Move study block?", detail: "BT suggests this", icon: "calendar", target: .inbox(itemID: "p"))
        let running = HomeStep.Focus(title: "Signed install", project: "bt", clock: "4:51", progress: 0.8)
        let facts = state([
            event("lead", at(18), kind: .deadline), event("due", at(9, day: 23), kind: .deadline), event("class", at(16), at(17)),
        ], now: at(14))
        let busy = HomeStep.next(facts, focus: running, projects: projects, waiting: [pitch])
        #expect(busy.map(\.title) == ["Signed install", "lead", "due"])
        #expect(busy[0].mark == .progress(0.8) && busy[0].action == .inProgress && busy[0].detail == "bt · 4:51 left in this focus session")
        // Starting something else would end the session that's running.
        #expect(!busy.contains { if case .startFocus = $0.action { true } else { false } })

        let idle = HomeStep.next(state([event("class", at(16), at(17))], now: at(14)), focus: nil, projects: projects, waiting: [pitch])
        #expect(idle.map(\.title) == ["bt task 1", "Move study block?"])  // the class leads already
        #expect(idle[0].action == .startFocus(title: "bt task 1", projectID: "bt") && idle[1].action == .open("Review", .inbox(itemID: "p")))
        #expect(idle[0].detail == "bt · Ship · 30m today")
    }

    @Test func aDueItemInFocusIsListedOnce() {
        let running = HomeStep.Focus(title: "HW 7", project: nil, clock: "4:51", progress: 0.8)
        let facts = state([event("HW 7", at(18), kind: .deadline), event("essay", at(9, day: 23), kind: .deadline)], now: at(14))
        #expect(HomeStep.next(facts, focus: running, projects: [], waiting: []).map(\.title) == ["HW 7", "essay"])
    }

    @Test func eveningStepsPutProjectsAheadOfInbox() {
        let projects = [project("a", [.todo], workedAt: at(12)), project("b", [.todo], workedAt: at(9)), project("c", [.todo], workedAt: at(8))]
        let pitch = HomeWaiting(id: "p", title: "Pitch", detail: "", icon: "tray", target: .inbox())
        let steps = HomeStep.next(state([], now: at(20)), focus: nil, projects: projects, waiting: [pitch])
        #expect(steps.map(\.title) == ["a task 0", "b task 0", "Pitch"])
        #expect(HomeStep.next(state([], now: at(14)), focus: nil, projects: projects, waiting: [pitch]).map(\.title) == ["a task 0", "Pitch", "b task 0"])
        #expect(HomeStep.next(state([], now: at(14)), focus: nil, projects: [], waiting: []).isEmpty)
    }

    // MARK: Boxes

    @Test func theRingFillsTowardTheGoal() {
        #expect(HomeFocus(seconds: 6000, goal: 10_800, isRunning: true) == HomeFocus(number: "1:40", unit: "of 3h", filled: 10, isLive: true))
        #expect(HomeFocus(seconds: 0, goal: 7200, isRunning: false) == HomeFocus(number: "0:00", unit: "of 2h", filled: 0, isLive: false))
        // Past the goal every part is lit and none is left to pulse.
        #expect(HomeFocus(seconds: 12_000, goal: 10_800, isRunning: true) == HomeFocus(number: "3:20", unit: "of 3h", filled: 18, isLive: false))
        #expect(HomeFocus(seconds: 60, goal: 5400, isRunning: false).unit == "of 1h 30m")
    }

    @Test func ageIsANumberAndAUnit() {
        #expect(HomeAge(since: at(14) - 20, now: at(14)) == HomeAge(number: "0", unit: "min ago"))
        #expect(HomeAge(since: at(14) - 720, now: at(14)) == HomeAge(number: "12", unit: "min ago"))
        #expect(HomeAge(since: at(14) - 3 * 3600, now: at(14)) == HomeAge(number: "3", unit: "hours ago"))
        #expect(HomeAge(since: at(13), now: at(14)) == HomeAge(number: "1", unit: "hour ago"))
        #expect(HomeAge(since: at(14, day: 20), now: at(14)) == HomeAge(number: "2", unit: "days ago"))
        // The server's clock can be a little ahead.
        #expect(HomeAge(since: at(14) + 5, now: at(14)).number == "0")
    }

    private func job(_ id: String, _ state: InboxJob.State, updated: Date, session: String = "s") -> InboxJob {
        InboxJob(
            id: id, revision: 1, sessionID: session, branchID: "main", instruction: id, state: state, reason: nil, isStopping: false,
            resultTurnID: nil, steps: 2, lastTool: nil, createdAt: 0, updatedAt: updated.timeIntervalSince1970
        )
    }

    @Test func theLatestBoxShowsARunningJobThenWhateverIsNewest() {
        let chat = ChatSessionSummary(id: "c", label: "Chat", updatedAt: at(13).timeIntervalSince1970)
        let done = HomeUpdate(id: "j", title: "Research", at: at(13, 30), target: .inbox())
        let running = job("run", .running, updated: at(12))
        #expect(HomeLatest(chat: .available(chat), jobs: [running], updates: [done]) == .job(running))
        #expect(HomeLatest(chat: .available(chat), jobs: [], updates: [done]) == .updates([done]))
        let older = HomeUpdate(id: "j", title: "Research", at: at(11), target: .inbox())
        #expect(HomeLatest(chat: .available(chat), jobs: [], updates: [older]) == .chat(chat, isStale: false))
        #expect(HomeLatest(chat: .stale(chat), jobs: [], updates: []) == .chat(chat, isStale: true))
        #expect(HomeLatest(chat: .available(nil), jobs: [], updates: []) == .nothing("No conversations yet"))
        #expect(HomeLatest(chat: .unavailable("Off"), jobs: [], updates: []) == .nothing("Off"))
    }

    /// A finished job writes its answer into its conversation, which then looks newer than the job.
    @Test func aJobsAnswerDoesNotHideTheJob() {
        let chat = ChatSessionSummary(id: "c", label: "Chat", updatedAt: at(13).timeIntervalSince1970 + 2)
        let done = HomeUpdate(id: "j", title: "Research", at: at(13), target: .inbox())
        #expect(HomeLatest(chat: .available(chat), jobs: [], updates: [done]) == .updates([done]))
    }

    @Test func overnightStartsWhereTheEveningDid() {
        #expect(state([], now: at(8)).updatesSince == at(17, day: 21))
        #expect(state([], now: at(14)).updatesSince == at(0))
        #expect(state([], now: at(1)).updatesSince == at(17, day: 21))  // still the same evening
        let jobs = [job("old", .completed, updated: at(12, day: 21)), job("late", .completed, updated: at(2)), job("failed", .failed, updated: at(3)), job("night", .completed, updated: at(23, day: 21))]
        #expect(HomeUpdate.since(state([], now: at(8)).updatesSince, jobs: jobs, pitches: []).map(\.title) == ["late", "night"])
    }

    @Test func startingAStepRunsTheTimerOnIt() {
        let store = AppStore(clock: { at(14) }, calendar: chicago)
        store.startFocus(on: "Write tests", projectID: "bt")
        #expect(store.focus.taskTitle == "Write tests" && store.focus.projectID == "bt" && store.route == .focus)
        #expect(!store.focus.isPaused && store.focus.remainingSeconds == ActiveFocusSession.focusLength)
    }
}
