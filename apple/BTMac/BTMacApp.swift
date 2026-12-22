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
        let chat = ChatModel(direct: companion.map {
            DirectTurnCoordinator(runtime: $0, dispatcher: dispatcher, profile: profile)
        }, defaults: .standard)
        #if BT_DIAGNOSTICS
        chat.enableDiagnostics()
        #endif
        // The screens and BT's tools share these modules, so a change from either shows in both.
        chat.modules = [pomodoro, calendar, coding]
        let store = AppStore(
            clock: Self.clock, nowPlaying: music, chat: chat, calendarSource: calendar.store, pomodoro: pomodoro, codeSource: coding,
            savedPlans: .standard, liveDataOnly: profile.isDev
        )
        chat.modules.append(RoadmapModule(store: store))
        dispatcher.modules = chat.modules
        _store = State(initialValue: store)
        _router = State(initialValue: profile.isDev ? Mac11Router(store: store) : nil)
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
        Window("BT", id: "main") {
            root
                .task {
                    (store.calendarSource as? CalendarStore)?.refreshAccess()
                    if let calendar = store.calendarSource as? CalendarStore, calendar.access == .notDetermined {
                        await calendar.requestAccess()
                    }
                    store.tick()
                }
                .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                    (store.calendarSource as? CalendarStore)?.refreshAccess()
                    store.tick()
                }
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1440, height: 900)
        .commands {
            Mac11Commands(router: router)
            #if BT_DIAGNOSTICS
            DiagnosticsCommands()
            #endif
        }

        #if BT_DIAGNOSTICS
        Window("BT Diagnostics", id: DiagnosticsView.windowID) {
            DiagnosticsView(serverAddress: store.chat?.serverAddress ?? "")
        }
        .defaultSize(width: 900, height: 700)
        #endif

        MenuBarExtra {
            PomodoroMenu(pomodoro: pomodoro)
        } label: {
            PomodoroMenuBarLabel(pomodoro: pomodoro, clock: clock, store: store, hotkey: profile.isDev ? nil : hotkey)
        }

        Settings {
            ChatSettingsView(isDev: profile.isDev, local: companion)
        }
    }
}

/// Shows phase-end notifications while BT is the active app too.
final class AppDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        UNUserNotificationCenter.current().delegate = self
    }

    func userNotificationCenter(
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
