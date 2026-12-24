import Foundation
import Observation

public enum Mac11Tab: CaseIterable, Sendable {
    case home, inbox, chat, calendar, focus, projects

    public var title: String {
        switch self {
        case .home: "Home"
        case .inbox: "Inbox"
        case .chat: "Chat"
        case .calendar: "Calendar"
        case .focus: "Focus"
        case .projects: "Projects"
        }
    }

    init(_ route: AppRoute) {
        switch route {
        case .today: self = .home
        case .bt: self = .chat
        case .code: self = .projects
        case .calendar: self = .calendar
        case .focus: self = .focus
        }
    }
}

public enum Mac11SettingsSection: CaseIterable, Sendable {
    case general, homeSchedule, providers, integrations, permissions, memory, skills, developer
}

/// Everywhere a click, notification or menu item can lead.
public enum Mac11Target: Equatable, Sendable {
    case home
    case inbox(itemID: String? = nil)
    case chat(sessionID: String? = nil)
    /// With an event, Calendar opens on Day. Pass the date too when the event may be outside the loaded weeks.
    case calendar(CalendarMode, date: Date? = nil, eventID: String? = nil)
    case focus
    case projects(projectID: String? = nil)
    case settings(Mac11SettingsSection)
}

/// The one place Mac 11 navigation is decided. Screens that still use `AppStore.open` or
/// `AppStore.route` are followed through `onRoute`.
@MainActor
@Observable
public final class Mac11Router {
    public private(set) var selected: Mac11Tab = .home
    public private(set) var inboxItemID: String?
    public private(set) var settingsSection: Mac11SettingsSection = .general
    /// Goes up on every request, so asking for the same section again still opens the window.
    public private(set) var settingsRequests = 0
    /// True while the model picker is open: ⌘1–9 pick models then, not tabs.
    public var pickerOwnsDigits = false
    /// ⇧⌘A: the menu under the message box with the chat's folder and what it may do there.
    public var showsPermissions = false
    /// ⌃⌘S.
    public var showsSideList = true
    /// ⌘F in Chat. The search field clears it once it has the keyboard.
    var searchesChats = false

    private(set) var loadsProvidersOnChatEntry = true
    @ObservationIgnored var showSettings: (() -> Void)?
    @ObservationIgnored private var pendingChatID: String?
    @ObservationIgnored let store: AppStore

    public init(store: AppStore) {
        self.store = store
        store.onRoute = { [weak self] in self?.selectFromStore(Mac11Tab($0)) }
    }

    public func open(_ target: Mac11Target) {
        route(target, checksProviders: true)
    }

    func openFromEntry(_ target: Mac11Target) {
        route(target, checksProviders: false)
    }

    private func route(_ target: Mac11Target, checksProviders: Bool) {
        (pickerOwnsDigits, showsPermissions) = (false, false)  // whatever opens next covers or leaves the picker
        switch target {
        case .home:
            store.open(.today)
        case let .inbox(itemID):
            inboxItemID = itemID
            selectFromStore(.inbox)
        case let .chat(sessionID):
            store.open(.bt())
            loadsProvidersOnChatEntry = checksProviders
            if let sessionID {
                store.temporary?.hide()  // even when that chat is already the one under it
                pendingChatID = sessionID
                openPendingChat()
            }
        case let .calendar(mode, date, eventID):
            store.open(.calendar(eventID == nil ? mode : .day, date: date, eventID: eventID))
        case .focus:
            store.open(.focus)
        case let .projects(projectID):
            store.open(.code(projectID: projectID))
        case let .settings(section):
            settingsSection = section
            settingsRequests += 1
            showSettings?()
        }
    }

    private func selectFromStore(_ tab: Mac11Tab) {
        selected = tab
        if tab != .chat { pendingChatID = nil }
    }

    /// A chat from the list, which may have been searched for.
    func open(_ chat: ChatSessionSummary) {
        open(.chat())
        store.temporary?.hide()
        pendingChatID = nil
        Task { await store.chat?.select(chat) }
    }

    func searchChats() {
        guard selected == .chat else { return }
        (showsSideList, searchesChats) = (true, true)
    }

    func openPendingChat() {
        guard let chat = store.chat, let sessionID = pendingChatID, chat.endpoints != nil else { return }
        Task {
            guard pendingChatID == sessionID, selected == .chat, chat.endpoints != nil else { return }
            pendingChatID = nil
            if chat.selectedSessionID != sessionID { await chat.select(sessionID) }
        }
    }

    /// The pitch to scroll to, once.
    func takeInboxItem() -> String? {
        defer { inboxItemID = nil }
        return inboxItemID
    }

    func selectSettings(_ section: Mac11SettingsSection) {
        settingsSection = section
    }

    /// Switches tabs without changing what the tab shows.
    public func select(_ tab: Mac11Tab) {
        switch tab {
        case .home: open(.home)
        case .inbox: open(.inbox(itemID: inboxItemID))
        case .chat: open(.chat())
        case .calendar: open(.calendar(store.calendarMode))
        case .focus: open(.focus)
        case .projects: open(.projects())
        }
    }

    /// ⌘1 to ⌘6. False when there is no such tab or the model picker is using the digits.
    @discardableResult
    public func selectTab(number: Int) -> Bool {
        let tabs = Mac11Tab.allCases
        guard !pickerOwnsDigits, tabs.indices.contains(number - 1) else { return false }
        select(tabs[number - 1])
        return true
    }

    /// ⌘N. Needs a server; Chat explains when there isn't one.
    public func newChat() {
        store.temporary?.hide()
        if store.btIsLive { store.chat?.startNewConversation() }
        open(.chat())
    }

    /// ⇧⌘N. Needs no server. One that is still open comes back.
    public func newTemporaryChat() {
        pendingChatID = nil
        store.temporary?.open()
        open(.chat())
    }

    /// ⌘T, in Calendar only.
    public func goToToday() {
        guard selected == .calendar else { return }
        store.calGoToday()
        store.calendarScreen.weekTodayRequest += 1
    }
}
