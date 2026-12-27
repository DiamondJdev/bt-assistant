import Foundation
import SwiftData
import Testing
import UserNotifications
@testable import BTKit

@MainActor
@Suite struct Mac11EntryTests {
    private let now = Date(timeIntervalSince1970: 1_800_000_000)

    @Test func silentLoginThenDock() {
        let router = Mac11Router(store: AppStore(liveDataOnly: true))
        let entry = Mac11Entry(router: router)
        var windowCount = 0
        entry.connect(showMain: { windowCount = 1 }, showSettings: {})
        #expect(windowCount == 0)
        entry.open(.home)
        entry.open(.home)
        #expect(windowCount == 1)
        #expect(router.selected == .home)
    }

    @Test func notificationOpensSubject() {
        let store = AppStore(clock: { [now] in now }, liveDataOnly: true)
        let router = Mac11Router(store: store)
        let entry = Mac11Entry(router: router)
        let subject = Mac11NotificationSubject.event(id: "class-1", date: now)
        #expect(entry.openNotification(requestID: "agenda", actionID: UNNotificationDefaultActionIdentifier,
                                       userInfo: subject.userInfo))
        var shows = 0
        entry.connect(showMain: { shows += 1 }, showSettings: {})
        #expect(shows == 1)
        #expect(router.selected == .calendar)
        #expect(store.calendarDate == now && store.selectedEventID == "class-1")
        #expect(!entry.openNotification(requestID: "agenda", actionID: "approve", userInfo: subject.userInfo))
        #expect(shows == 1)
    }

    @Test func settingsOpensWithoutMainWindow() {
        let router = Mac11Router(store: AppStore(liveDataOnly: true))
        let entry = Mac11Entry(router: router)
        var windows = 0
        var settings = 0
        entry.open(.settings(.integrations))
        entry.connect(showMain: { windows += 1 }, showSettings: { settings += 1 })
        #expect(settings == 1 && windows == 0)
        #expect(router.settingsSection == .integrations)
        router.open(.settings(.providers))
        #expect(settings == 2 && windows == 0)
        #expect(router.settingsSection == .providers)
    }

    @Test func developerOnlyInDev() {
        #expect(Mac11SettingsSection.visible(isDev: true, matching: "diagnostics") == [.developer])
        #expect(Mac11SettingsSection.visible(isDev: false, matching: "diagnostics").isEmpty)
        #expect(Mac11SettingsSection.visible(isDev: true, matching: "usage") == [.providers])
        #expect(Mac11SettingsSection.visible(isDev: true, matching: "codex server") == [.providers])
    }

    @Test func arrowKeysMoveThroughWhatTheSearchShows() {
        let shown: [Mac11SettingsSection] = [.general, .providers, .memory]
        #expect(Mac11SettingsSection.next(from: .general, in: shown, .down) == .providers)
        #expect(Mac11SettingsSection.next(from: .memory, in: shown, .up) == .providers)
        #expect(Mac11SettingsSection.next(from: .memory, in: shown, .down) == nil && Mac11SettingsSection.next(from: .general, in: shown, .up) == nil)
        #expect(Mac11SettingsSection.next(from: .skills, in: shown, .down) == .general)
        #expect(Mac11SettingsSection.next(from: .general, in: [], .down) == nil && Mac11SettingsSection.next(from: .general, in: shown, .left) == nil)
    }

    @Test(arguments: [
        ("", "To sign in to Codex on the server, set its address in General."),
        ("https://bt.example.invalid", "BT Dev only connects to this Mac. To sign in to Codex on another server, allow it in General."),
        ("bt.example.invalid", "Check the server address in General. It must start with http:// or https://."),
    ])
    func serverSignInSaysWhyItIsUnavailable(address: String, reason: String) {
        #expect(Mac11Settings.serverSignInProblem(address: address) == reason)
    }

    @Test func glanceRequiresNoModel() async throws {
        let fixture = DirectSetup()
        let calendar = AppStore(clock: { [now] in now }, chat: ChatModel(direct: try fixture.coordinator()), liveDataOnly: true)
        let router = Mac11Router(store: calendar)
        let entry = Mac11Entry(router: router)
        entry.connect(showMain: {}, showSettings: {})
        let glance = GlanceState(store: calendar, at: now)
        #expect(glance.hero == nil)
        entry.open(glance.rows[0].target)
        #expect(entry.openNotification(requestID: SystemPhaseNotifier.requestID, actionID: UNNotificationDefaultActionIdentifier,
                                       userInfo: [:]))
        #expect(router.selected == .focus)
        #expect(entry.openNotification(requestID: "chat", actionID: UNNotificationDefaultActionIdentifier,
                                       userInfo: Mac11NotificationSubject.chat(id: "thread-1").userInfo))
        #expect(router.selected == .chat)
        #expect(!router.loadsProvidersOnChatEntry)
        #expect(fixture.provider.starts == 0)
    }

    @Test func coldChatNotificationWaitsForTheSavedEndpoint() async throws {
        let fixture = DirectSetup()
        let hub = fixture.hub
        let chat = ChatModel(direct: try fixture.coordinator(), makeAPI: { _ in HubAPI(hub: hub) })
        let router = Mac11Router(store: AppStore(chat: chat, liveDataOnly: true))
        let entry = Mac11Entry(router: router)
        entry.openNotification(.chat(id: "thread-1"))
        entry.connect(showMain: {}, showSettings: {})
        #expect(chat.selectedSessionID == nil)
        chat.serverAddress = "http://127.0.0.1:8081"
        router.openPendingChat()
        try await eventually { chat.selectedSessionID == "thread-1" }
        #expect(!router.loadsProvidersOnChatEntry && fixture.provider.starts == 0)
    }

    @Test func glanceRanksOnlyCurrentLocalCandidates() {
        let event = GlanceItem.event(makeEvent("meeting", in: 15 * 60))
        let later = GlanceItem.event(makeEvent("later", in: 16 * 60))
        let due = GlanceItem.deadline(makeEvent("paper", in: 3600, kind: .deadline))
        let coding = GlanceItem.coding(projectID: "bt", name: "BT", since: now - 600)
        let pitch = GlanceItem.pitch(id: "p", title: "Afternoon schedule", count: 1)
        let focus = GlanceItem.focus(title: "Write", endsAt: now + 60, duration: 600, isBreak: false)
        #expect(GlanceState.select(at: now, candidates: [later, due]) == due)
        #expect(GlanceState.select(at: now, candidates: [coding, pitch, due]) == pitch)
        #expect(GlanceState.select(at: now, candidates: [pitch, due, event]) == event)
        #expect(GlanceState.select(at: now, candidates: [event, focus]) == focus)
        #expect(GlanceState.select(at: now + 60, candidates: [focus, event]) == event)
    }

    @Test func aPausedTimerStaysInTheMenu() throws {
        let container = try ModelContainer(for: FocusSession.self, configurations: ModelConfiguration(isStoredInMemoryOnly: true))
        let clock = TestClock(now)
        let pomodoro = PomodoroModule(
            modelContext: container.mainContext, defaults: UserDefaults(suiteName: UUID().uuidString)!, notifier: FakeNotifier(), now: { clock.now }
        )
        let store = AppStore(clock: { clock.now }, pomodoro: pomodoro, liveDataOnly: true)
        #expect(GlanceState(store: store, at: clock.now).hero == nil)
        pomodoro.start()
        clock.now += 100
        pomodoro.pause()
        clock.now += 5000
        #expect(GlanceState(store: store, at: clock.now).hero == .paused(title: "Focus", remaining: 1400, duration: 1500, isBreak: false))
    }

    @Test func glanceDistinguishesMissingFromAnEmptyCalendar() {
        let missing = GlanceState(at: now, calendar: .current, events: .denied("Calendar access is off"))
        let empty = GlanceState(at: now, calendar: .current, events: .available([]))
        #expect(missing.rows.map(\.title) == ["Inbox unavailable", "Next event unknown", "Next deadline unknown"])
        #expect(empty.rows.map(\.title) == ["Inbox unavailable", "Nothing else on your calendar today", "Nothing due on your calendar"])
        #expect(missing.warnings.first?.title == "Calendar access is off")
        #expect(empty.warnings.isEmpty)
    }

    /// The menu counts down to a deadline with this.
    @Test func aDeadlineNeverLooksFurtherOffThanItIs() {
        let left = { (seconds: TimeInterval) in
            let lead = HomeState.countdown(to: makeEvent("paper", in: seconds, kind: .deadline), now: now)
            return "\(lead.number) \(lead.unit)"
        }
        #expect(left(95 * 3600) == "3 days" && left(24 * 3600) == "24 hours" && left(60) == "1 minute")
    }

    @Test func homeSchedulePersistsAndPreservesOrder() {
        let name = UUID().uuidString
        let defaults = UserDefaults(suiteName: name)!
        defer { defaults.removePersistentDomain(forName: name) }
        let store = AppStore(savedPlans: defaults, liveDataOnly: true)
        store.setHomeHour(6, for: .morning)
        store.setHomeHour(5, for: .afternoon)
        let reopened = AppStore(savedPlans: defaults, liveDataOnly: true)
        #expect(reopened.homeSchedule == HomeSchedule(morning: 6, afternoon: 12, evening: 17))
    }

    private func makeEvent(_ title: String, in seconds: TimeInterval, kind: EventKind = .work) -> CalendarEvent {
        CalendarEvent(id: title, title: title, start: now + seconds, end: now + seconds + 3600, kind: kind, source: .apple)
    }
}
