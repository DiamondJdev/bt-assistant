import SwiftUI

extension Mac11SettingsSection {
    var title: String {
        switch self {
        case .general: "General"
        case .homeSchedule: "Home schedule"
        case .providers: "Providers"
        case .integrations: "Integrations"
        case .permissions: "Permissions"
        case .memory: "Memory"
        case .skills: "Skills"
        case .developer: "Developer"
        }
    }

    var icon: String {
        switch self {
        case .general: "gearshape"
        case .homeSchedule: "clock"
        case .providers: "bubble.left.and.bubble.right"
        case .integrations: "square.stack"
        case .permissions: "lock.shield"
        case .memory: "brain"
        case .skills: "square.grid.2x2"
        case .developer: "hammer"
        }
    }

    private var keywords: String {
        switch self {
        case .general: "login profile server firefly connection time zone"
        case .homeSchedule: "morning afternoon evening briefing"
        case .providers: "claude chatgpt codex subscription usage sign in server"
        case .integrations: "calendar eventkit sources access"
        case .permissions: "read changes watch commands folders always allow codex claude"
        case .memory: "remember facts edit delete"
        case .skills: "folder import scripts"
        case .developer: "diagnostics"
        }
    }

    /// The one the arrow keys go to.
    static func next(from section: Self, in shown: [Self], _ direction: MoveCommandDirection) -> Self? {
        guard direction == .up || direction == .down else { return nil }
        guard let index = shown.firstIndex(of: section) else { return shown.first }
        let next = index + (direction == .up ? -1 : 1)
        return shown.indices.contains(next) ? shown[next] : nil
    }

    static func visible(isDev: Bool, matching query: String = "") -> [Self] {
        allCases.filter { section in
            (isDev || section != .developer) && query.split(whereSeparator: \.isWhitespace).allSatisfy {
                "\(section.title) \(section.keywords)".localizedCaseInsensitiveContains($0)
            }
        }
    }
}

public struct Mac11Settings: View {
    let profile: RuntimeProfile
    let store: AppStore
    let router: Mac11Router
    let local: (any CodexSignInAPI)?
    let loginEnabled: Binding<Bool>?
    let loginStatus: String?
    let openLoginItems: (() -> Void)?
    let openDiagnostics: (() -> Void)?

    @AppStorage("serverAddress") private var serverAddress = ""
    @AppStorage(RuntimeProfile.remoteHubKey) private var allowRemoteHub = false
    @State private var query = ""
    /// ⌘F was pressed, until the search field has the cursor.
    @State private var wantsSearch = false
    @FocusState private var isSearching: Bool
    @FocusState private var isInSections: Bool

    public init(
        profile: RuntimeProfile, store: AppStore, router: Mac11Router,
        local: (any CodexSignInAPI)? = nil,
        loginEnabled: Binding<Bool>? = nil,
        loginStatus: String? = nil,
        openLoginItems: (() -> Void)? = nil,
        openDiagnostics: (() -> Void)? = nil
    ) {
        BTFont.register()
        self.profile = profile
        self.store = store
        self.router = router
        self.local = local
        self.loginEnabled = loginEnabled
        self.loginStatus = loginStatus
        self.openLoginItems = openLoginItems
        self.openDiagnostics = openDiagnostics
    }

    public var body: some View {
        HStack(spacing: 0) {
            sidebar
            Rectangle().fill(.mac11(.line)).frame(width: 1)
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    Text(section.title)
                        .mac11(.title)
                        .accessibilityAddTraits(.isHeader)
                    switch section {
                    case .general: general
                    case .homeSchedule: homeSchedule
                    case .providers: providers
                    case .integrations: integrations
                    case .permissions: PermissionSettings(permissions: store.chat?.permissions, isDev: profile.isDev)
                    case .memory: library(.memory)
                    case .skills: library(.skills)
                    case .developer: developer
                    }
                }
                .padding(EdgeInsets(top: 24, leading: 32, bottom: 32, trailing: 32))
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .id(section)  // each section starts at its top
        }
        .ignoresSafeArea(.container, edges: .top)
        .frame(width: 960, height: 668)  // 700 with the title bar's inset, which macOS adds
        .background(.mac11(.ground))
        .modifier(BareTitleBar())
        .focusedSceneValue(\.searchSettings) { wantsSearch = true }
        .foregroundStyle(.mac11(.ink))
        .mac11(.body)
        .toggleStyle(Mac11SwitchStyle())
        .tint(.mac11(.act))
        .preferredColorScheme(.dark)
        .modifier(BTServerAddressSync(chat: store.chat))
        .onChange(of: router.settingsRequests) { query = "" }
    }

    private var sidebar: some View {
        let sections = Mac11SettingsSection.visible(isDev: profile.isDev, matching: query)
        return VStack(spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass").foregroundStyle(.mac11(.muted))
                TextField("Search", text: $query).textFieldStyle(.plain)
                    .focused($isSearching)
                    // From a task: set by the menu command itself, the focus doesn't move.
                    .task(id: wantsSearch) {
                        guard wantsSearch else { return }
                        isSearching = true
                        wantsSearch = false  // or reopening Settings would focus it again
                    }
                    .onExitCommand { query = "" }
                    .accessibilityLabel("Search settings")
            }
            .padding(.horizontal, 8)
            .frame(minHeight: 32)
            .background(.mac11(.raise), in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
            .padding(12)
            ScrollView {
                VStack(spacing: 2) {
                    ForEach(sections, id: \.self) { item in
                        if item == .developer, sections.count > 1 {
                            Rectangle().fill(.mac11(.line)).frame(height: 1).padding(8)
                        }
                        Mac11SettingsTab(section: item, isSelected: item == section, needsAttention: needsAttention(item)) {
                            router.selectSettings(item)
                            isInSections = true
                        }
                    }
                    if sections.isEmpty {
                        Text("No settings match.").mac11(.meta).foregroundStyle(.mac11(.muted)).padding(8)
                    }
                }
                .padding(.horizontal, 8)
                .padding(.bottom, 12)
            }
            .focusable()
            .focused($isInSections)
            .focusEffectDisabled()
            .onMoveCommand { direction in
                guard let next = Mac11SettingsSection.next(from: section, in: sections, direction) else { return }
                router.selectSettings(next)
            }
        }
        .padding(.top, 40)  // the window's traffic lights
        .frame(width: 232)
        .background(.mac11(.panel))
    }

    private var section: Mac11SettingsSection {
        profile.isDev || router.settingsSection != .developer ? router.settingsSection : .general
    }

    private var hub: Mac11StatusFacts.Hub {
        Mac11StatusFacts(store: store, calendar: store.calendarAvailability).hub
    }

    private func needsAttention(_ section: Mac11SettingsSection) -> Bool {
        switch section {
        case .general:
            if case .offline = hub { return true }
            return hub == .none
        case .integrations:
            return store.calendarAvailability.problem != nil
        case .providers:
            return store.chat?.runtimes.values.contains { state in
                if case .unavailable = state { return true }
                return state.value.map { $0.status.status != "ready" } ?? false
            } ?? false
        default: return false
        }
    }

    @ViewBuilder private var general: some View {
        Mac11Section("This Mac") {
            Mac11SettingRow(title: "Launch BT at login", note: loginStatus ?? "Opens silently. BT keeps working in the menu bar.") {
                if let openLoginItems { Button("Open Login Items…", action: openLoginItems).buttonStyle(.mac11(.secondary)) }
                if let loginEnabled {
                    Toggle("Launch BT at login", isOn: loginEnabled)
                } else if openLoginItems == nil {
                    Text("Unavailable").foregroundStyle(.mac11(.muted))
                }
            }
            Mac11SettingRow("Time zone", note: "Set automatically from your Mac", value: TimeZone.current.identifier)
            Mac11SettingRow("Profile", value: profile.isDev ? "BT Dev" : "BT")
        }
        Mac11Section("Connection") {
            Mac11SettingRow(title: "Server address") {
                TextField("Server address", text: $serverAddress, prompt: Text("http://127.0.0.1:8081"))
                    .autocorrectionDisabled()
                    .mac11Field()
                    .frame(maxWidth: 320)
            }
            if profile.isDev {
                Mac11SettingRow(title: "Allow a server that isn't on this Mac") {
                    Toggle("Allow a server that isn't on this Mac", isOn: $allowRemoteHub)
                }
            }
            Mac11SettingRow(title: "Status") {
                switch hub {
                case .none:
                    Text(serverAddress.isEmpty ? "No server set" : "Check the address and this profile’s server permissions.")
                        .foregroundStyle(.mac11(.muted))
                case let .checking(name): Mac11Status(label: "Checking \(name)…", hue: .muted)
                case let .online(name): Mac11Status(label: "\(name) connected", hue: .ok)
                case let .offline(name): Mac11Status(label: "\(name) offline", hue: .warn)
                }
            }
        }
    }

    @ViewBuilder private var homeSchedule: some View {
        let schedule = store.homeSchedule
        Mac11Section("When Home changes") {
            hours("Morning", note: "The whole day, and your projects", period: .morning, value: schedule.morning, in: 0...(schedule.afternoon - 1))
            hours("Afternoon", note: "The rest of today", period: .afternoon, value: schedule.afternoon, in: (schedule.morning + 1)...(schedule.evening - 1))
            hours("Evening", note: "Your projects, and what's due", period: .evening, value: schedule.evening, in: (schedule.afternoon + 1)...23)
        }
        Mac11Section("Briefings") { Mac11NoteRow(text: "Scheduled briefings are unavailable.") }
    }

    private func hours(_ label: String, note: String, period: HomePeriod, value: Int, in range: ClosedRange<Int>) -> some View {
        Mac11SettingRow(title: label, note: note) {
            Mac11Menu(
                label: label, selection: Binding(get: { value }, set: { store.setHomeHour($0, for: period) }),
                options: range.map { hour in
                    let date = Calendar.current.date(from: DateComponents(hour: hour, minute: 0)) ?? .now
                    return (hour, date.formatted(.dateTime.hour().minute()))
                }
            )
        }
    }

    @ViewBuilder private var providers: some View {
        if let chat = store.chat {
            Mac11ProviderSettings(chat: chat, local: local, serverAddress: serverAddress)
        } else {
            Mac11Section("On this Mac") { Mac11NoteRow(text: "Provider status is unavailable.") }
        }
    }

    /// Why `address`, which this profile refused, can't be used to sign in to Codex on the server.
    static func serverSignInProblem(address: String) -> String {
        if address.isEmpty { return "To sign in to Codex on the server, set its address in General." }
        if ChatEndpoints(serverAddress: address, loopbackOnly: false) != nil {
            return "BT Dev only connects to this Mac. To sign in to Codex on another server, allow it in General."
        }
        return "Check the server address in General. It must start with http:// or https://."
    }

    private var integrations: some View {
        let problem = store.calendarAvailability.problem
        return Mac11Section("Services", footer: "Other integrations are unavailable here.") {
            Mac11SettingRow(title: "macOS Calendar", note: problem, noteHue: .warn) {
                switch (store.calendarSource as? CalendarStore)?.access {
                case .notDetermined?:
                    Button("Allow access…") {
                        Task {
                            await (store.calendarSource as? CalendarStore)?.requestAccess()
                            store.tick()
                        }
                    }
                    .buttonStyle(.mac11(.primary))
                case .denied?:
                    Button("Open System Settings…") {
                        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Calendars") { NSWorkspace.shared.open(url) }
                    }
                    .buttonStyle(.mac11(.secondary))
                case .granted?, nil:
                    if problem == nil { Mac11Status(label: "Read access", hue: .ok) }
                }
            }
        }
        .onAppear { (store.calendarSource as? CalendarStore)?.refreshAccess() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            (store.calendarSource as? CalendarStore)?.refreshAccess()
        }
    }

    @ViewBuilder private func library(_ part: Mac11LibrarySettings.Part) -> some View {
        if let chat = store.chat, let endpoints = chat.endpoints {
            // Another server has its own memories, and each section its own reading.
            Mac11LibrarySettings(chat: chat, part: part).id("\(endpoints.libraryURL) \(part)")
        } else {
            Mac11Section { Mac11NoteRow(text: "Set a server address in General to see this.") }
        }
    }

    private var developer: some View {
        Mac11Section(footer: "Only in BT Dev builds.") {
            Mac11SettingRow(title: "Diagnostics", note: "Timings and counts only, never message text") {
                if let openDiagnostics {
                    Button("Open…", action: openDiagnostics).buttonStyle(.mac11(.secondary))
                } else {
                    Text("Unavailable in this build").foregroundStyle(.mac11(.muted))
                }
            }
            Mac11SettingRow("Server address", value: serverAddress.isEmpty ? "Not set" : serverAddress)
        }
    }
}

private struct Mac11SettingsTab: View {
    let section: Mac11SettingsSection
    let isSelected: Bool
    let needsAttention: Bool
    let open: () -> Void
    @State private var isHovering = false

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.m, style: .continuous)
        Button(action: open) {
            HStack(spacing: 10) {
                Image(systemName: section.icon).mac11(.meta)
                    .frame(width: 24, height: 24)
                    .background(.mac11(.bubble), in: RoundedRectangle(cornerRadius: Mac11.Radius.s, style: .continuous))
                Text(section.title).mac11(.body, weight: isSelected ? 600 : 500)
                Spacer(minLength: 0)
                if needsAttention { Circle().fill(.mac11(.warn)).frame(width: 7, height: 7) }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .background(isSelected ? .mac11(.bubble) : isHovering ? .mac11(.raise) : .clear, in: shape)
            .contentShape(shape)
        }
        .buttonStyle(.plain)
        .onHover { isHovering = $0 }
        .accessibilityLabel(needsAttention ? "\(section.title), needs attention" : section.title)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}

/// Lets the sidebar and page title show under the title bar, which keeps only its traffic lights.
private struct BareTitleBar: ViewModifier {
    func body(content: Content) -> some View {
        let bare = content.toolbarBackground(.hidden, for: .windowToolbar)
        if #available(macOS 15, *) { bare.toolbar(removing: .title) } else { bare }
    }
}
