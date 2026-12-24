import BTKit
import Carbon.HIToolbox
import OSLog
import SwiftData
import SwiftUI
import UserNotifications

@main
struct BTMacApp: App {
    @NSApplicationDelegateAdaptor private var appDelegate: AppDelegate
    private let profile: RuntimeProfile
    private let container: ModelContainer
    @State private var pomodoro: PomodoroModule
    @State private var clock: PomodoroClock
    @State private var store: AppStore
    /// Mac 11 navigation. Nil in the installed BT, which keeps the Sand Grid window until cutover.
    @State private var router: Mac11Router?
    @State private var entry: Mac11Entry?
    @State private var hotkey = GlobalHotkey()
    /// This Mac's own runtime. Nil in the installed BT until cutover.
    private let companion: CompanionService?

    init() {
        // Before anything opens a store, reads settings or watches the inbox.
        do {
            profile = try RuntimeProfile.resolve(
                bundleID: Bundle.main.bundleIdentifier ?? "", support: .applicationSupportDirectory
            ).checked(buildMode: Bundle.main.object(forInfoDictionaryKey: "BTBuildMode") as? String ?? "")
        } catch {
            fatalError("BT can't tell which data belongs to this build: \(error)")
        }
        if let hub = profile.hub {
            UserDefaults.standard.register(defaults: ["serverAddress": hub.absoluteString])
        }
        do {
            let schema = Schema(BTModels.all)
            if let storeURL = profile.storeURL {
                try FileManager.default.createDirectory(at: profile.root, withIntermediateDirectories: true)
                container = try ModelContainer(for: schema, configurations: ModelConfiguration(schema: schema, url: storeURL))
            } else {
                container = try ModelContainer(for: schema)
            }
        } catch {
            fatalError("Could not open the BT data store: \(error)")
        }
        // BT Dev reads integrations and never controls them; a break would pause the owner's music.
        let music = profile.isDev ? nil : MusicController()
        let pomodoro = PomodoroModule(modelContext: container.mainContext, nowPlaying: music)
        _pomodoro = State(initialValue: pomodoro)
        _clock = State(initialValue: PomodoroClock(pomodoro: pomodoro))
        let coding = CodingModule(modelContext: container.mainContext, inboxDirectory: profile.inboxDirectory)
        coding.startWatching()
        let calendar = CalendarModule(store: CalendarStore(readOnly: profile.isDev))
        let profile = profile
        let companion = profile.isDev ? CompanionService(profile: profile) : nil
        self.companion = companion
        // The installed BT has no runtime of its own, so its turns keep running on the server.
        let dispatcher = LocalToolDispatcher(modules: [])
        let direct = companion.map { DirectTurnCoordinator(runtime: $0, dispatcher: dispatcher, profile: profile) }
        let chat = ChatModel(direct: direct, defaults: .standard)
        #if BT_DIAGNOSTICS
        chat.enableDiagnostics()
        #endif
        // The screens and BT's tools share these modules, so a change from either shows in both.
        chat.modules = [pomodoro, calendar, coding]
        let store = AppStore(
            clock: Self.clock, nowPlaying: music, chat: chat, inbox: direct.map(InboxModel.init), calendarSource: calendar.store, pomodoro: pomodoro, codeSource: coding,
            savedPlans: .standard, liveDataOnly: profile.isDev
        )
        chat.modules.append(RoadmapModule(store: store))
        dispatcher.modules = chat.modules
        store.temporary = companion.map { TemporaryChat(runtime: $0, chat: chat, profile: profile) }
        _store = State(initialValue: store)
        let router = profile.isDev ? Mac11Router(store: store) : nil
        _router = State(initialValue: router)
        _entry = State(initialValue: router.map(Mac11Entry.init))
    }

    /// `-BTNow 2026-12-22T09:00:00-06:00` starts Home at another time of day, to check how it looks then.
    /// Only screens follow it; the focus timer keeps real time.
    private static var clock: () -> Date {
        #if BT_DIAGNOSTICS
        if let text = UserDefaults.standard.string(forKey: "BTNow"), let start = try? Date(text, strategy: .iso8601) {
            let offset = start.timeIntervalSinceNow
            return { Date.now.addingTimeInterval(offset) }
        }
        #endif
        return { .now }
    }

    @ViewBuilder private var root: some View {
        if let router {
            Mac11Shell(store: store, router: router)
        } else {
            BTAppView(store: store)
        }
    }

    var body: some Scene {
        if #available(macOS 14, *), let entry {
            MenuBarExtra {
                Mac11GlanceMenu(store: store, entry: entry)
            } label: {
                DevMenuBarLabel(entry: entry, delegate: appDelegate, chat: store.chat)
            }
            .menuBarExtraStyle(.window)
        }

        if #available(macOS 14, *), entry == nil {
            MenuBarExtra {
                PomodoroMenu(pomodoro: pomodoro, windowLaunch: appDelegate.windowLaunch)
            } label: {
                PomodoroMenuBarLabel(pomodoro: pomodoro, clock: clock, store: store,
                                     hotkey: hotkey, windowLaunch: appDelegate.windowLaunch)
            }
        }

        openOnRequest(Window("BT", id: "main") {
            root
                .task {
                    (store.nowPlaying as? MusicController)?.startObserving()
                    (store.calendarSource as? CalendarStore)?.refreshAccess()
                    if !profile.isDev, let calendar = store.calendarSource as? CalendarStore, calendar.access == .notDetermined {
                        await calendar.requestAccess()
                    }
                    store.tick()
                }
                .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                    (store.calendarSource as? CalendarStore)?.refreshAccess()
                    store.tick()
                }
        })
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1440, height: 900)
        .commands {
            Mac11Commands(router: router)
            #if BT_DIAGNOSTICS
            DiagnosticsCommands()
            #endif
        }

        #if BT_DIAGNOSTICS
        openOnRequest(Window("BT Diagnostics", id: DiagnosticsView.windowID) {
            DiagnosticsView(serverAddress: store.chat?.serverAddress ?? "")
        })
        .defaultSize(width: 900, height: 700)
        #endif

        openOnRequest(Settings {
            if let router {
                Mac11SettingsScene(profile: profile, store: store, router: router, local: companion)
            } else {
                VStack(alignment: .leading, spacing: 0) {
                    LoginItemSettings()
                        .padding([.horizontal, .top])
                    ChatSettingsView()
                }
            }
        })
    }

    @SceneBuilder private func openOnRequest(_ scene: some Scene) -> some Scene {
        if #available(macOS 15, *) {
            scene.defaultLaunchBehavior(.suppressed).restorationBehavior(.disabled)
        }
        // SceneBuilder permits availability checks without an else branch.
        if #available(macOS 14, *), usesLegacyScenes {
            scene
        }
    }

    private var usesLegacyScenes: Bool {
        if #available(macOS 15, *) { false } else { true }
    }
}

private struct Mac11SettingsScene: View {
    let profile: RuntimeProfile
    let store: AppStore
    let router: Mac11Router
    let local: CompanionService?
    @Environment(\.openWindow) private var openWindow
    @State private var loginState: LoginState = .unavailable
    @State private var loginError: String?
    private let login = LoginLaunch()

    var body: some View {
        Mac11Settings(
            profile: profile, store: store, router: router, local: local,
            loginEnabled: loginBinding, loginStatus: status,
            openLoginItems: openLoginItems,
            openDiagnostics: diagnostics
        )
        .onAppear(perform: refresh)
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            refresh()
        }
    }

    private var openLoginItems: (() -> Void)? {
        guard loginState == .requiresApproval else { return nil }
        return { LoginLaunch.openSystemSettings() }
    }

    private var diagnostics: (() -> Void)? {
        #if BT_DIAGNOSTICS
        { openWindow(id: DiagnosticsView.windowID) }
        #else
        nil
        #endif
    }

    /// macOS starts BT Dev at login without the trial flag, so an item that is already registered stays manageable.
    private var canRegister: Bool {
        UserDefaults.standard.bool(forKey: "BTLoginTrial") || loginState == .enabled || loginState == .requiresApproval
    }

    private var loginBinding: Binding<Bool>? {
        guard canRegister, loginState == .enabled || loginState == .notRegistered else { return nil }
        return Binding(get: { loginState == .enabled }, set: { enabled in
            loginError = nil
            do {
                loginState = try enabled ? login.start(register: true) : login.stop()
            } catch {
                refresh()
                loginError = error.localizedDescription
            }
        })
    }

    private var status: String? {
        if let loginError { return loginError }
        if !canRegister { return "Login registration is available in the disposable BT Dev trial." }
        if loginState == .requiresApproval { return "Approve BT Dev in Login Items." }
        return nil
    }

    private func refresh() {
        loginState = (try? login.start(register: false)) ?? .unavailable
    }
}

private struct LoginItemSettings: View {
    @State private var state: LoginState = .unavailable
    @State private var error: String?
    private let login = LoginLaunch()

    var body: some View {
        Toggle("Launch BT at login", isOn: Binding(get: { state == .enabled }, set: setEnabled))
            .disabled(state == .unavailable || state == .requiresApproval)
            .onAppear(perform: refresh)
            .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                refresh()
            }
        if state == .requiresApproval {
            HStack {
                Button("Open Login Items") { LoginLaunch.openSystemSettings() }
                Button("Remove Login Item") { setEnabled(false) }
            }
        }
        if let error {
            Text(error).font(.caption).foregroundStyle(.secondary)
        }
    }

    private func refresh() {
        state = (try? login.start(register: false)) ?? .unavailable
    }

    private func setEnabled(_ enabled: Bool) {
        error = nil
        do {
            state = try enabled ? login.start(register: true) : login.stop()
        } catch {
            refresh()
            self.error = error.localizedDescription
        }
    }
}

/// Shows phase-end notifications while BT is the active app too.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    let windowLaunch = LoginWindowLaunch()
    private var entry: Mac11Entry?
    private weak var chat: ChatModel?
    private var pendingSubject: Mac11NotificationSubject?

    func connectEntry(_ entry: Mac11Entry, chat: ChatModel?) {
        self.entry = entry
        if self.chat == nil { chat?.notifyAboutPermissions() }
        self.chat = chat
        if let pendingSubject {
            self.pendingSubject = nil
            entry.openNotification(pendingSubject)
        }
    }

    /// A button on a permission notification. Without the app's chat nothing waits for it.
    private func answer(_ requestID: String, _ actionID: String) async -> Bool {
        await chat?.answerNotification(requestID: requestID, actionID: actionID) ?? false
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse
    ) async {
        let request = response.notification.request
        if await answer(request.identifier, response.actionIdentifier) { return }
        guard let subject = Mac11NotificationSubject(
            requestID: request.identifier, actionID: response.actionIdentifier, userInfo: request.content.userInfo
        ) else { return }
        await MainActor.run {
            if let entry { entry.openNotification(subject) } else { pendingSubject = subject }
        }
    }

    func applicationWillFinishLaunching(_ notification: Notification) {
        windowLaunch.observeLaunchEvent(NSAppleEventManager.shared().currentAppleEvent)
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        UNUserNotificationCenter.current().delegate = self
        windowLaunch.finishLaunching(event: NSAppleEventManager.shared().currentAppleEvent)
    }

    func applicationShouldOpenUntitledFile(_ sender: NSApplication) -> Bool {
        windowLaunch.observeLaunchEvent(NSAppleEventManager.shared().currentAppleEvent)
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        windowLaunch.openMainWindow()
        return false
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        [.banner, .sound]
    }
}

/// ⌃⌥Space from any app. Carbon hot keys need no Accessibility permission.
@MainActor
final class GlobalHotkey {
    private static let logger = Logger(subsystem: "BTMac", category: "Hotkey")
    private var hotKeyRef: EventHotKeyRef?
    private var handlerRef: EventHandlerRef?
    private var action: (() -> Void)?

    /// Registers once; later calls only replace the action.
    func install(_ action: @escaping () -> Void) {
        self.action = action
        guard handlerRef == nil else { return }
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let status = InstallEventHandler(
            GetApplicationEventTarget(),
            { _, _, userData in
                guard let userData else { return OSStatus(eventNotHandledErr) }
                MainActor.assumeIsolated {
                    Unmanaged<GlobalHotkey>.fromOpaque(userData).takeUnretainedValue().action?()
                }
                return noErr
            },
            1, &spec, Unmanaged.passUnretained(self).toOpaque(), &handlerRef
        )
        guard status == noErr else {
            Self.logger.error("Hotkey handler install failed: \(status)")
            return
        }
        let id = EventHotKeyID(signature: OSType(0x4254_484B), id: 1)  // "BTHK"
        let registered = RegisterEventHotKey(
            UInt32(kVK_Space), UInt32(controlKey | optionKey), id,
            GetApplicationEventTarget(), 0, &hotKeyRef
        )
        if registered != noErr {
            // Usually another app owns ⌃⌥Space. BT works without it.
            Self.logger.error("Hotkey registration failed: \(registered)")
        }
    }
}
