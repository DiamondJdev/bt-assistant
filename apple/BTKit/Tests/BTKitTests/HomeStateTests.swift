import Foundation
import Testing
@testable import BTKit

@Suite @MainActor struct HomeStateTests {
    private var chicago: Calendar {
        var calendar = Calendar.bt
        calendar.timeZone = TimeZone(identifier: "America/Chicago")!
        return calendar
    }

    /// October 22, 2026 in Chicago unless told otherwise.
    private func at(_ hour: Int, _ minute: Int = 0, day: Int = 22, month: Int = 10) -> Date {
        chicago.date(from: DateComponents(year: 2026, month: month, day: day, hour: hour, minute: minute))!
    }

    private func event(
        _ id: String, _ start: Date, _ end: Date, kind: EventKind = .classSession, isAllDay: Bool = false
    ) -> CalendarEvent {
        CalendarEvent(id: id, title: id, start: start, end: end, kind: kind, source: .apple, isAllDay: isAllDay)
    }

    private func state(_ events: SourceState<[CalendarEvent]>, now: Date? = nil) -> HomeState {
        HomeState(now: now ?? at(14), calendar: chicago, schedule: HomeSchedule(), events: events)
    }

    // MARK: Time of day

    @Test func localDayBoundaries() {
        let times = [at(4, 59), at(5), at(12), at(17)]
        let periods = times.map { HomeState.period(at: $0, calendar: chicago, schedule: HomeSchedule()) }
        #expect(periods == [.evening, .morning, .afternoon, .evening])

        let late = HomeSchedule(morning: 7, afternoon: 13, evening: 20)
        #expect(times.map { HomeState.period(at: $0, calendar: chicago, schedule: late) } == [.evening, .evening, .morning, .afternoon])
        // Out of order hours must not crash.
        _ = HomeState.period(at: at(9), calendar: chicago, schedule: HomeSchedule(morning: 12, afternoon: 5, evening: 3))
    }

    @Test func periodFollowsTheTimeZoneAndDaylightSaving() {
        var tokyo = chicago
        tokyo.timeZone = TimeZone(identifier: "Asia/Tokyo")!
        // 8 PM in Chicago is 10 AM the next day in Tokyo.
        #expect(HomeState.period(at: at(20), calendar: chicago, schedule: HomeSchedule()) == .evening)
        #expect(HomeState.period(at: at(20), calendar: tokyo, schedule: HomeSchedule()) == .morning)
        // Clocks go back on November 1, so 5 AM is six hours after midnight.
        #expect(HomeState.period(at: at(4, 59, day: 1, month: 11), calendar: chicago, schedule: HomeSchedule()) == .evening)
        #expect(HomeState.period(at: at(5, day: 1, month: 11), calendar: chicago, schedule: HomeSchedule()) == .morning)
    }

    // MARK: Calendar

    @Test func missingCalendarNeverLooksFree() {
        let gaps: [SourceState<[CalendarEvent]>] = [.loading, .stale([]), .unavailable("off"), .denied("off")]
        for gap in gaps {
            let state = state(gap)
            #expect(state.freeIntervals == nil)
            #expect(state.lead == nil)
        }
        #expect(state(.available([])).freeIntervals == [DateInterval(start: at(14), end: at(23))])
    }

    @Test func freeTimeIsWhatNothingOverlaps() {
        let state = state(.available([
            event("running", at(13), at(14, 30)),
            event("class", at(16), at(17)),
            event("overlaps class", at(16, 30), at(17, 15)),
            event("soon after", at(17, 30), at(18)),
            // None of these takes up time.
            event("holiday", at(0), at(23, 59), isAllDay: true),
            event("report", at(20), at(20), kind: .deadline),
            event("draft", at(20), at(21), kind: .btDraft),
            event("logged", at(14), at(15), kind: .focusLogged),
        ]))
        #expect(state.freeIntervals == [
            DateInterval(start: at(14, 30), end: at(16)), DateInterval(start: at(18), end: at(23)),
        ])
        #expect(state.agenda.map(\.id) == ["holiday", "running", "class", "overlaps class", "soon after", "report"])
    }

    @Test func anEventFromYesterdayStillTakesUpTonight() {
        let state = state(.available([event("overnight", at(22, day: 21), at(9))]), now: at(8))
        #expect(state.freeIntervals?.first?.start == at(9))
        #expect(state.agenda.map(\.id) == ["overnight"])
        #expect(self.state(.available([]), now: at(23, 30)).freeIntervals == [])
    }

    @Test func leadCountsDownToTheNextEvent() throws {
        let events = [event("running", at(13), at(15)), event("next", at(16, 20), at(17)), event("later", at(18), at(19))]
        let lead = try #require(state(.available(events)).lead)
        #expect(lead.event.id == "next" && lead.number == "2:20" && lead.unit == "hours")
        let soon = try #require(state(.available(events), now: at(15, 59)).lead)
        #expect(soon.number == "21" && soon.unit == "minutes")
        let tomorrow = [event("tomorrow", at(9, day: 23), at(10, day: 23)), event("friday", at(9, day: 24), at(10, day: 24))]
        #expect(state(.available(tomorrow)).lead?.number == "19")
        #expect(state(.available([tomorrow[1]])).lead == nil)
        // "13:30 hours" would read as a time of day.
        #expect(state(.available([event("early", at(9, 30, day: 23), at(10, day: 23))]), now: at(20)).lead?.number == "14")
    }

    /// The countdown and the free time beside it must agree.
    @Test func secondsDoNotSplitTheCountdownFromTheFreeTime() {
        let source = FakeCalendarSource([event("class", at(16), at(17))])
        let store = AppStore(clock: { at(14, 30) + 40 }, calendar: chicago, calendarSource: source, liveDataOnly: true)
        #expect(store.home.lead?.number == "1:30" && store.home.freeIntervals?.first?.duration == 5400)
    }

    @Test func deadlinesCoverTheRestOfTodayAndTomorrow() {
        let events = [
            event("passed", at(9), at(9), kind: .deadline), event("today", at(20), at(20), kind: .deadline), event("tomorrow", at(9, day: 23), at(9, day: 23), kind: .deadline),
            event("later", at(9, day: 24), at(9, day: 24), kind: .deadline), event("class", at(9, day: 23), at(10, day: 23)),
        ]
        #expect(state(.available(events)).dueSoon.map(\.id) == ["today", "tomorrow"])
        // At 1 AM, this morning's deadline is the one that matters.
        #expect(state(.available(events), now: at(1, day: 23)).dueSoon.map(\.id) == ["tomorrow", "later"])
    }

    @Test func calendarStateComesFromTheRealSource() {
        let source = FakeCalendarSource([event("class", at(16), at(17))])
        source.hasAccess = false
        let store = AppStore(clock: { at(14) }, calendar: chicago, calendarSource: source, liveDataOnly: true)
        #expect(store.homeEvents == .denied("Calendar access is off"))
        // Access just came back and nothing has been read yet.
        source.hasAccess = true
        #expect(store.homeEvents == .loading)
        source.changeToken += 1
        store.tick()
        #expect(store.homeEvents.value?.map(\.id) == ["class"])
        #expect(AppStore(clock: { at(14) }, liveDataOnly: true).homeEvents == .unavailable("Calendar isn't connected"))
    }

    @Test func anEventOpensInCalendarDay() {
        let source = FakeCalendarSource([event("class", at(9, day: 23), at(10, day: 23))])
        let store = AppStore(clock: { at(14) }, calendar: chicago, calendarSource: source, liveDataOnly: true)
        let router = Mac11Router(store: store)
        router.openFromHome(store.events[0])
        #expect(router.selected == .calendar && store.calendarMode == .day && store.selectedEventID == "class")
        #expect(chicago.isDate(store.calendarDate, inSameDayAs: at(9, day: 23)))
    }

    // MARK: Projects

    @Test func projectsShowRecentWorkFirst() {
        let run = { (id: String, start: Date) in CodingActivity(start: start, end: start + 3600, projectID: id, source: .agent) }
        let stages = [RoadmapStage(index: 1, name: "Done", status: .done), RoadmapStage(index: 2, name: "Ship", status: .current)]
        let projects = [
            Project(id: "old", name: "old", path: "", stack: "", activity: [run("old", at(9, day: 1))]),
            Project(id: "today", name: "today", path: "", stack: "", stages: stages, activity: [run("today", at(9)), run("today", at(9, day: 20))]),
            Project(id: "monday", name: "monday", path: "", stack: "", activity: [run("monday", at(9, day: 19))]),
        ]
        let rows = HomeProject.active(projects, now: at(14), calendar: chicago)
        #expect(rows.map(\.id) == ["today", "monday"])
        #expect(rows[0].todaySeconds == 3600 && rows[0].weekSeconds == 7200 && rows[0].milestone?.name == "Ship")
        #expect(rows[1].milestone == nil)
    }

    // MARK: Chat

    private func home(_ setup: DirectSetup) throws -> (AppStore, Mac11Router, ChatModel) {
        let chat = ChatModel(direct: try setup.coordinator(), makeAPI: { _ in HubAPI(hub: setup.hub) })
        let store = AppStore(clock: { at(14) }, calendar: chicago, chat: chat, liveDataOnly: true)
        return (store, Mac11Router(store: store), chat)
    }

    @Test func oneSendStartsANewConversation() async throws {
        let setup = DirectSetup()
        setup.hub.history["old"] = [("user", "Old")]
        let (store, router, chat) = try home(setup)
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true && store.latestConversation.value != nil }
        await chat.select("old")
        chat.draft = "half written"
        store.today.draft = " What's next? "
        router.sendFromHome()
        router.sendFromHome()
        #expect(router.selected == .chat && store.today.draft.isEmpty)
        try await eventually { chat.turns.count == 2 && !chat.isSending }
        #expect(chat.turns.first?.text == "What's next?" && chat.selectedSessionID != "old")
        #expect(setup.provider.starts == 1)
        // What was being typed in Chat is still there.
        #expect(chat.draft == "half written")
    }

    /// The chip on Home names who answers its message, not who answers the conversation open in Chat.
    @Test func homesPickIsForItsOwnMessage() async throws {
        let setup = DirectSetup()
        setup.hub.history["old"] = [("user", "Old")]
        let (store, router, chat) = try home(setup)
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true && store.latestConversation.value != nil }
        await chat.loadLocalProviders()
        await chat.select("old")
        chat.choose("codex")
        let picks = HomePicks(chat: chat)
        #expect(picks.answering == "claude" && picks.choice?.model == "opus")
        picks.pick(model: "sonnet", of: "claude")
        picks.pick(effort: "low")
        #expect(chat.answering == "codex")  // the open conversation keeps its own
        store.today.draft = "Hi"
        router.sendFromHome()
        try await eventually { setup.provider.starts == 1 }
        #expect(setup.provider.bodies[0]["provider"] == "claude" && setup.provider.bodies[0]["model"] == "sonnet" && setup.provider.bodies[0]["effort"] == "low")
    }

    @Test func offlineKeepsTheHomeDraft() async throws {
        let setup = DirectSetup()
        let (store, router, chat) = try home(setup)
        store.today.draft = "Hi"
        #expect(router.homeSendProblem != nil)
        setup.hub.isUp = false
        chat.serverAddress = "http://127.0.0.1:8081"
        #expect(router.homeSendProblem != nil)
        try await eventually { chat.isReachable == false }
        router.sendFromHome()
        #expect(store.today.draft == "Hi" && router.selected == .home && chat.turns.isEmpty)
        #expect(setup.provider.starts == 0)
    }

    @Test func homeStartsAChatWhileAnotherAnswers() async throws {
        let setup = DirectSetup()
        let (store, router, chat) = try home(setup)
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true }
        setup.provider.hold = true
        chat.draft = "First"
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        // If the chat on screen is busy when a message comes from outside its box, the box gets it.
        await chat.send("From elsewhere")
        #expect(chat.draft == "From elsewhere")
        chat.draft = ""
        store.today.draft = "Second"
        router.sendFromHome()
        try await eventually { chat.streamingText == "Hello" && chat.turns.map(\.text) == ["Second"] }
        #expect(store.today.draft.isEmpty && router.selected == .chat && chat.replies.count == 2)
        await chat.stop()
        setup.provider.finish(FakeRuntime.ended())
        await sending.value
    }

    @Test func latestConversationSaysWhatItKnows() async throws {
        let api = SwitchAPI()
        let chat = ChatModel(makeAPI: { _ in api })
        let store = AppStore(clock: { at(14) }, chat: chat, liveDataOnly: true)
        #expect(store.latestConversation == .unavailable("No server set"))
        chat.serverAddress = "http://127.0.0.1:8081"
        #expect(store.latestConversation == .loading)
        api.isUp = false
        await chat.loadSessions()
        #expect(store.latestConversation == .unavailable("BT's server isn't answering"))
        api.isUp = true
        await chat.loadSessions()
        #expect(store.latestConversation == .available(nil))
        api.list = [ChatSessionSummary(id: "a", label: "a", updatedAt: 1), ChatSessionSummary(id: "b", label: "b", updatedAt: 2)]
        await chat.loadSessions()
        #expect(store.latestConversation == .available(api.list[1]))
        api.isUp = false
        await chat.loadSessions()
        #expect(store.latestConversation == .stale(api.list[1]))
    }
}

private final class SwitchAPI: ChatAPI, @unchecked Sendable {
    var isUp = true
    var list: [ChatSessionSummary] = []

    func sessions(matching query: String, limit: Int) async throws -> [ChatSessionSummary] {
        guard isUp else { throw URLError(.cannotConnectToHost) }
        return list
    }
    func history(sessionID: String, branchID: String?, limit: Int) async throws -> [ChatTurn] { [] }
    func memories() async throws -> [ServerMemory] { [] }
    func requests() async throws -> [ServerRequest] { [] }
    func answer(requestID: String, decision: String, feedback: String?) async throws {}
}
