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
        case .permissions: "read changes watch"
        case .memory: "remember facts edit delete"
        case .skills: "folder import scripts"
        case .developer: "diagnostics"
        }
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
        NavigationSplitView {
            VStack(spacing: 8) {
                TextField("Search Settings", text: $query)
                    .textFieldStyle(.roundedBorder)
                    .padding([.horizontal, .top], 12)
                let sections = Mac11SettingsSection.visible(isDev: profile.isDev, matching: query)
                if sections.isEmpty {
                    ContentUnavailableView.search(text: query)
                } else {
                    List(sections, id: \.self, selection: selection) { section in
                        HStack {
                            Label(section.title, systemImage: section.icon)
                            Spacer()
                            if needsAttention(section) {
                                Circle().fill(.mac11(.warn)).frame(width: 7, height: 7)
                                    .accessibilityLabel("Needs attention")
                            }
                        }
                        .mac11(.body)
                        .tag(section)
                    }
                    .listStyle(.sidebar)
                    .scrollContentBackground(.hidden)
                }
            }
            .navigationSplitViewColumnWidth(min: 180, ideal: 206, max: 240)
            .background(.mac11(.bar))
        } detail: {
            Form {
                Text(section.title)
                    .mac11(.title)
                    .accessibilityAddTraits(.isHeader)
                switch section {
                case .general: general
                case .homeSchedule: homeSchedule
                case .providers: providers
                case .integrations: integrations
                case .permissions: permissions
                case .memory: library(.memory)
                case .skills: library(.skills)
                case .developer: developer
                }
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .background(.mac11(.ground))
        }
        .navigationSplitViewStyle(.balanced)
        .frame(minWidth: 650, idealWidth: 760, minHeight: 410, idealHeight: 500)
        .mac11(.body)
        .tint(.mac11(.act))
        .preferredColorScheme(.dark)
        .modifier(BTServerAddressSync(chat: store.chat))
        .onChange(of: router.settingsRequests) { query = "" }
    }

    private var section: Mac11SettingsSection {
        profile.isDev || router.settingsSection != .developer ? router.settingsSection : .general
    }

    private var selection: Binding<Mac11SettingsSection?> {
        Binding(get: { section }, set: { if let section = $0 { router.selectSettings(section) } })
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
        Section("This Mac") {
            LabeledContent("Profile", value: profile.isDev ? "BT Dev" : "BT")
            if let loginEnabled {
                Toggle("Launch BT at login", isOn: loginEnabled)
                    .toggleStyle(.switch)
                    .accessibilityHint("Launches in the menu bar")
            } else {
                LabeledContent("Launch BT at login", value: "Unavailable")
            }
            if let loginStatus { Text(loginStatus).foregroundStyle(.mac11(.muted)) }
            if let openLoginItems { Button("Open Login Items…", action: openLoginItems) }
            LabeledContent("Time zone", value: TimeZone.current.identifier)
        }

        Section("Connection") {
            TextField("Server address", text: $serverAddress, prompt: Text("http://127.0.0.1:8081"))
                .autocorrectionDisabled()
            if profile.isDev {
                Toggle("Allow a server that isn't on this Mac", isOn: $allowRemoteHub)
                    .toggleStyle(.switch)
            }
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

    @ViewBuilder private var homeSchedule: some View {
        let schedule = store.homeSchedule
        Section("When Home changes") {
            hourPicker("Morning", period: .morning, value: schedule.morning, hours: 0...(schedule.afternoon - 1))
            hourPicker("Afternoon", period: .afternoon, value: schedule.afternoon, hours: (schedule.morning + 1)...(schedule.evening - 1))
            hourPicker("Evening", period: .evening, value: schedule.evening, hours: (schedule.afternoon + 1)...23)
        }
        Section("Briefings") {
            Text("Scheduled briefings are unavailable.")
                .foregroundStyle(.mac11(.muted))
        }
    }

    private func hourPicker(_ label: String, period: HomePeriod, value: Int, hours: ClosedRange<Int>) -> some View {
        Picker(label, selection: Binding(get: { value }, set: { store.setHomeHour($0, for: period) })) {
            ForEach(hours, id: \.self) { hour in
                let date = Calendar.current.date(from: DateComponents(hour: hour, minute: 0)) ?? .now
                Text(date.formatted(.dateTime.hour().minute())).tag(hour)
            }
        }
        .pickerStyle(.menu)
    }

    @ViewBuilder private var providers: some View {
        if let chat = store.chat {
            Mac11ProviderSettings(chat: chat, local: local)
        } else {
            Section("Subscriptions") {
                Text("Provider status is unavailable.")
            }
        }
        Section("Codex sign-in on the server") {
            if let endpoints = ChatEndpoints(serverAddress: serverAddress) {
                CodexSignInControls(api: URLSessionChatAPI(endpoints: endpoints), mac11: true)
                    .id(endpoints.providersURL)
            } else {
                Text(Self.serverSignInProblem(address: serverAddress)).foregroundStyle(.mac11(.muted))
            }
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
        Section("Services") {
            LabeledContent("macOS Calendar", value: store.calendarAvailability.problem ?? "Read access")
            if let calendar = store.calendarSource as? CalendarStore {
                switch calendar.access {
                case .notDetermined:
                    Button("Allow Calendar Access…") {
                        Task {
                            await calendar.requestAccess()
                            store.tick()
                        }
                    }
                case .denied:
                    if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Calendars") {
                        Link("Open Calendar Privacy Settings…", destination: url)
                    }
                case .granted: EmptyView()
                }
            }
            Text("Other integrations are unavailable here.")
                .foregroundStyle(.mac11(.muted))
        }
        .onAppear { (store.calendarSource as? CalendarStore)?.refreshAccess() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            (store.calendarSource as? CalendarStore)?.refreshAccess()
        }
    }

    private var permissions: some View {
        Section("This profile") {
            LabeledContent("Calendar", value: "Managed in Integrations")
            if profile.isDev {
                LabeledContent("Calendar changes", value: "Unavailable in BT Dev")
            }
            Text("Other permission controls are unavailable here.")
                .foregroundStyle(.mac11(.muted))
        }
    }

    @ViewBuilder private func library(_ part: Mac11LibrarySettings.Part) -> some View {
        if let chat = store.chat, let endpoints = chat.endpoints {
            // Another server has its own memories, and each section its own reading.
            Mac11LibrarySettings(chat: chat, part: part).id("\(endpoints.libraryURL) \(part)")
        } else {
            Section { Text("Set a server address in General to see this.").foregroundStyle(.mac11(.muted)) }
        }
    }

    private var developer: some View {
        Section("Diagnostics") {
            if let openDiagnostics {
                Button("Open Diagnostics…", action: openDiagnostics)
            } else {
                LabeledContent("Diagnostics", value: "Unavailable in this build")
            }
            LabeledContent("Server address", value: serverAddress.isEmpty ? "Not set" : serverAddress)
        }
    }
}

private struct Mac11ProviderSettings: View {
    let chat: ChatModel
    let local: (any CodexSignInAPI)?

    var body: some View {
        Section("Subscriptions on this Mac") {
            ForEach(ChatModel.directProviders, id: \.self) { key in
                provider(key)
            }
            Button("Refresh provider status") { Task { await chat.loadLocalProviders(refresh: true) } }
        }
        .task {
            await chat.loadLocalProviders()
            // That shows what's known, and may start a usage read. Not a refresh, which also clears a refused sign-in.
            guard (try? await Task.sleep(for: .seconds(2))) != nil else { return }
            await chat.loadLocalProviders()
        }
        if let local {
            Section("Codex sign-in on this Mac") {
                CodexSignInControls(api: local, mac11: true, known: chat.runtimes["codex"]?.value?.status, onSignIn: { await chat.loadLocalProviders() })
                Text("Claude sign-in is managed outside Settings.")
                    .foregroundStyle(.mac11(.muted))
            }
        }
    }

    private func provider(_ key: String) -> some View {
        let state = chat.runtimes[key]
        let status: String = switch state {
        case .none, .loading?: "Status not checked"
        case let .unavailable(reason)?, let .denied(reason)?: reason
        case let .available(report)?:
            if report.status.status == "ready" {
                ["Ready", report.status.accountLabel].compactMap { $0 }.joined(separator: " · ")
            } else {
                report.status.settingsMessage ?? BTLive.optionLabel(report.status, now: .now, calendar: .current)
            }
        case .stale?: "Status may be out of date"
        }
        let record = chat.capabilities(of: key)
        return VStack(alignment: .leading, spacing: 8) {
            LabeledContent(BTLive.providerName(key) ?? key, value: status)
            // Readings go out of date while they're on screen.
            TimelineView(.everyMinute) { _ in
                VStack(alignment: .leading, spacing: 8) {
                    if let usage = record?.usage, !usage.isEmpty {
                        ForEach(usage, id: \.id) { usageRow($0.title(for: key), $0) }
                    } else {
                        LabeledContent("Usage", value: "Unknown")
                    }
                }
            }
        }
    }

    private func usageRow(_ label: String, _ reading: UsageReading) -> some View {
        let level = UsageLevel(reading, now: Date(), calendar: .current)
        let reset = BTFormat.resetText(reading.resetsAt, now: Date(), calendar: .current).map { "Resets \($0)" }
        return VStack(alignment: .leading, spacing: 4) {
            if let fraction = level.fraction {
                ProgressView(value: fraction) { LabeledContent(label, value: level.label) }
                    .tint(.mac11(level.isHigh ? .warn : .ink))
                    .accessibilityLabel(label)
                    .accessibilityValue(level.label)
            } else {
                LabeledContent(label, value: level.label)
            }
            if let reset { Text(reset).mac11(.small).foregroundStyle(.mac11(.muted)) }
        }
    }
}
