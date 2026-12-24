import Foundation
import Testing
@testable import BTKit

@Suite @MainActor struct Mac11RouterTests {
    private let now = Date(timeIntervalSince1970: 1_792_000_000)

    private func make(liveDataOnly: Bool = false) -> (AppStore, Mac11Router) {
        let store = AppStore(clock: { [now] in now }, liveDataOnly: liveDataOnly)
        return (store, Mac11Router(store: store))
    }

    @Test func tabOrder() {
        #expect(Mac11Tab.allCases == [.home, .inbox, .chat, .calendar, .focus, .projects])
        let (_, router) = make()
        #expect(router.selected == .home)
        for (index, tab) in Mac11Tab.allCases.enumerated() {
            #expect(router.selectTab(number: index + 1))
            #expect(router.selected == tab)
        }
        #expect(!router.selectTab(number: 0) && !router.selectTab(number: 7))
        #expect(router.selected == .projects)
    }

    @Test func targetSurvivesActivation() throws {
        let (store, router) = make()
        let event = try #require(store.events.first { !Calendar.bt.isDate($0.start, inSameDayAs: now) })
        store.calendarMode = .month
        router.open(.calendar(.week, eventID: event.id))
        store.tick()  // What activating the app does.
        #expect(router.selected == .calendar)
        #expect(store.calendarMode == .day)
        #expect(store.selectedEventID == event.id)
        #expect(Calendar.bt.isDate(store.calendarDate, inSameDayAs: event.start))

        router.open(.inbox(itemID: "pitch-1"))
        store.tick()
        #expect(router.selected == .inbox)
        #expect(router.inboxItemID == "pitch-1")
        // Shown once: coming back later shows the newest pitch, and asking for the same one again scrolls again.
        #expect(router.takeInboxItem() == "pitch-1" && router.inboxItemID == nil)
        router.select(.home)
        router.select(.inbox)
        #expect(router.inboxItemID == nil)
    }

    @Test func existingLinksLandOnTheNewTabs() {
        let (store, router) = make()
        let expected: [(AppRoute, Mac11Tab)] = [
            (.today, .home), (.bt, .chat), (.code, .projects), (.calendar, .calendar), (.focus, .focus),
        ]
        for (route, tab) in expected {
            router.open(.inbox())
            store.route = route
            #expect(router.selected == tab, "\(route)")
            // Setting the same route again still brings its tab back from Inbox.
            router.open(.inbox())
            store.route = route
            #expect(router.selected == tab, "\(route) again")
        }
        store.open(.code(projectID: "bt-client"))
        #expect(router.selected == .projects)
        #expect(store.selectedProjectID == "bt-client")
    }

    @Test func shortcutPriority() {
        let (_, router) = make()
        router.open(.chat())
        router.pickerOwnsDigits = true
        #expect(!router.selectTab(number: 1))
        #expect(router.selected == .chat)
        router.pickerOwnsDigits = false
        #expect(router.selectTab(number: 1))
        #expect(router.selected == .home)
    }

    @Test func todayWorksOnlyInCalendar() {
        let (store, router) = make()
        let shown = now.addingTimeInterval(-20 * 86400)
        store.calendarDate = shown
        router.goToToday()
        #expect(store.calendarDate == shown)
        router.open(.calendar(.week))
        router.goToToday()
        #expect(Calendar.bt.isDate(store.calendarDate, inSameDayAs: now))
    }

    @Test func settingsTargetKeepsTheTabAndSection() {
        let (_, router) = make()
        router.open(.focus)
        router.open(.settings(.providers))
        #expect(router.selected == .focus)
        #expect(router.settingsSection == .providers)
        let first = router.settingsRequests
        router.open(.settings(.providers))
        #expect(router.settingsRequests == first + 1)
    }

    /// BT Dev never shows prototype records or canned replies.
    @Test func liveOnlyStoreHasNoSamples() {
        let (store, _) = make(liveDataOnly: true)
        #expect(store.memories.isEmpty && store.todos.isEmpty && store.threads.isEmpty && store.ledger.isEmpty)
        #expect(store.events.isEmpty && store.allDayEvents.isEmpty && store.projects.isEmpty)
        #expect(store.focusedTodaySeconds == 0)
        #expect(store.sendToBT("remember that I like tea") == nil)
        #expect(store.threads.isEmpty && store.memories.isEmpty)
        store.open(.bt(projectID: "p"))
        #expect(store.threads.isEmpty)
        #expect(store.calendarScreen.nlInput.isEmpty)
    }

    @Test func statusShowsOnlyKnownFacts() {
        let (store, _) = make(liveDataOnly: true)
        let status = Mac11StatusFacts(store: store, calendar: .missing)
        #expect(status.warning == "Calendar isn't connected")
        #expect(status.focus == nil)
        #expect(status.hub == .none)
        #expect(Mac11StatusFacts(store: store, calendar: .available).warning == nil)
        #expect(Mac11StatusFacts(store: store, calendar: .denied).warning == "Calendar access is off")
        #expect(Mac11StatusFacts(store: store, calendar: .failed("Calendar couldn’t save")).warning == "Calendar couldn’t save")
    }

    @Test func hubStateFollowsTheServer() async throws {
        let api = FlakyAPI()
        let chat = ChatModel(makeAPI: { _ in api })
        let store = AppStore(clock: { [now] in now }, chat: chat, liveDataOnly: true)
        #expect(Mac11StatusFacts(store: store, calendar: .available).hub == .none)
        chat.serverAddress = "http://127.0.0.1:8081"
        #expect(Mac11StatusFacts(store: store, calendar: .available).hub == .checking(name: "Test hub"))
        // Setting the address started a load; its late answer mustn't land on the checks below.
        try await eventually { chat.isReachable == true }
        api.isUp = false
        await chat.checkConnection()
        #expect(Mac11StatusFacts(store: store, calendar: .available).hub == .offline(name: "Test hub"))
        api.isUp = true
        await chat.checkConnection()
        #expect(Mac11StatusFacts(store: store, calendar: .available).hub == .online(name: "Test hub"))
        chat.serverAddress = "https://bt.example.ts.net"
        #expect(Mac11StatusFacts(store: store, calendar: .available).hub == .checking(name: "Firefly"))
    }

    /// A server that starts after BT must fill Chat, not only turn the status green.
    @Test func chatReloadsWhenTheServerComesBack() async throws {
        let api = FlakyAPI()
        api.isUp = false
        let chat = ChatModel(makeAPI: { _ in api })
        chat.serverAddress = "http://127.0.0.1:8081"
        // Setting the address started a load. Let it fail before the server comes back.
        try await eventually { chat.isReachable == false }
        #expect(chat.errorMessage != nil)
        api.isUp = true
        await chat.checkConnection()
        #expect(chat.isReachable == true)
        #expect(chat.errorMessage == nil)
        #expect(chat.memories.count == 1)
    }

    /// The old server's late failure says nothing about the new one.
    @Test func lateAnswerFromTheOldServerIsIgnored() async throws {
        let old = FlakyAPI(), new = FlakyAPI()
        old.isUp = false
        let chat = ChatModel(makeAPI: { $0.sessionsURL.port == 1 ? old : new })
        chat.serverAddress = "http://127.0.0.1:1"
        // Let the load this started finish, so only the one below meets the hook.
        try await eventually { chat.isReachable == false }
        old.beforeAnswer = { @MainActor in
            old.beforeAnswer = nil
            chat.serverAddress = "http://127.0.0.1:2"
            await chat.checkConnection()
        }
        await chat.loadSessions()
        #expect(chat.isReachable == true)
        #expect(chat.errorMessage == nil)
    }
}

private final class FlakyAPI: ChatAPI, @unchecked Sendable {
    var isUp = true
    var beforeAnswer: (@Sendable () async -> Void)?

    func sessions(matching query: String, limit: Int) async throws -> [ChatSessionSummary] {
        await beforeAnswer?()
        guard isUp else { throw URLError(.cannotConnectToHost) }
        return []
    }
    func history(sessionID: String, branchID: String?, limit: Int) async throws -> [ChatTurn] { [] }
    func memories() async throws -> [ServerMemory] {
        [ServerMemory(name: "tea", description: "Likes tea", type: "user", updated: "2026-10-01T00:00:00Z")]
    }
    func requests() async throws -> [ServerRequest] { [] }
    func answer(requestID: String, decision: String, feedback: String?) async throws {}
}
