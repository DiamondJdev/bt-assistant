import SwiftUI

/// The Mac 11 window: one title bar with six tabs over the selected screen. BT Dev only until cutover.
public struct Mac11Shell: View {
    static let compactWidth: CGFloat = 1200

    private let store: AppStore
    private let router: Mac11Router
    @State private var width: CGFloat = 1440
    @State private var titleBarInset: CGFloat = 52
    @Environment(\.openSettings) private var openSettings

    public init(store: AppStore, router: Mac11Router) {
        BTFont.register()
        self.store = store
        self.router = router
    }

    public var body: some View {
        VStack(spacing: 0) {
            titleBar
            screen.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .ignoresSafeArea(.container, edges: .top)
        // An empty toolbar makes macOS center the traffic lights in a bar this tall.
        .toolbar { spacerItem }
        .toolbarBackground(.hidden, for: .windowToolbar)
        // macOS adds the title bar's inset to the window's minimum, though the shell draws under it.
        .frame(minWidth: 1000, minHeight: 680 - titleBarInset)
        .background(.mac11(.ground))
        .foregroundStyle(.mac11(.ink))
        .mac11(.body)
        .tint(.mac11(.act))
        .preferredColorScheme(.dark)
        .onGeometryChange(for: CGFloat.self, of: \.size.width) { width = $0 }
        .onGeometryChange(for: CGFloat.self, of: \.safeAreaInsets.top) { titleBarInset = $0 }
        .modifier(AppLifecycle(store: store))
        // The clock ticks on its own, after sleep too, but the calendar keeps the zone it started in.
        .onReceive(NotificationCenter.default.publisher(for: .NSSystemTimeZoneDidChange)) { _ in
            store.calendar.timeZone = .current
        }
        .task {
            // The open connection reports most losses itself; this finds one that went quiet.
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(30))
                await store.chat?.checkConnection()
            }
        }
        .onChange(of: router.settingsRequests) {
            if router.showSettings == nil { openSettings() }
        }
        .onChange(of: store.chat?.endpoints, initial: true) { router.openPendingChat() }
    }

    @ToolbarContentBuilder private var spacerItem: some ToolbarContent {
        let item = ToolbarItem { Color.clear.frame(width: 1, height: 1).accessibilityHidden(true) }
        if #available(macOS 26, *) {
            item.sharedBackgroundVisibility(.hidden)  // or its glass shows as a sliver over the bar
        } else {
            item
        }
    }

    private var titleBar: some View {
        HStack(spacing: 28) {
            // The window's own traffic lights sit here, on every tab.
            Color.clear.frame(width: 56, height: 12).accessibilityHidden(true)
            Text("BT").home(18, 800, tracking: 0.01).padding(.trailing, 8).accessibilityHidden(true)
            HStack(spacing: 4) {
                ForEach(Mac11Tab.allCases, id: \.self) { tab in
                    let selected = router.selected == tab
                    let count = tab == .inbox ? waiting : 0
                    Button { router.select(tab) } label: {
                        HStack(spacing: 6) {
                            Text(tab.title)
                            if count > 0 {
                                Text("\(count)").home(11, 700).foregroundStyle(.mac11(.ink))
                                    .padding(.horizontal, 6).padding(.vertical, 1)
                                    .background(.mac11(.line), in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
                            }
                        }
                    }
                    .buttonStyle(Mac11PillStyle(selected: selected))
                    .accessibilityLabel(count > 0 ? "\(tab.title), \(count) waiting" : tab.title)
                    .accessibilityAddTraits(selected ? .isSelected : [])
                }
            }
            .fixedSize()
            Spacer(minLength: 0)
            Mac11StatusBar(store: store, router: router, compact: width < Self.compactWidth)
        }
        .padding(.leading, 16)
        .padding(.trailing, 28)
        .frame(height: 56)
        .background(.mac11(.bar))
        .overlay(alignment: .bottom) { Rectangle().fill(.mac11(.line)).frame(height: 1) }
    }

    @ViewBuilder private var screen: some View {
        switch router.selected {
        case .home:
            HomeView(store: store, router: router)
        case .inbox:
            if let chat = store.chat, let inbox = store.inbox, store.btIsLive {
                Mac11Inbox(store: store, chat: chat, inbox: inbox, router: router)
            } else {
                noServer
            }
        case .chat:
            if let chat = store.chat, store.btIsLive {
                Mac11Chat(store: store, chat: chat, router: router)
            } else if let chat = store.chat, let temporary = store.temporary, temporary.isShown {
                TemporaryChatPane(temporary: temporary, store: store, chat: chat, router: router)  // needs no server
            } else {
                noServer
            }
        case .calendar: calendar
        case .focus:
            LegacyScreen { FocusScreen(store: store) }
        case .projects:
            if store.projects.isEmpty {
                Mac11Notice(title: "No projects yet", message: "BT Dev keeps its own coding history, so projects from the installed BT don't show here.")
            } else {
                LegacyScreen { CodeScreen(store: store) }
            }
        }
    }

    private var noServer: some View {
        Mac11Notice(
            title: "BT has no server to talk to",
            message: "Set the server address in Settings. BT Dev uses http://127.0.0.1:8081, which make server starts.",
            action: ("Open Settings…", { router.open(.settings(.general)) })
        )
    }

    /// How many things wait, once that's known.
    private var waiting: Int { if case .available(let count) = store.inboxWaiting { count } else { 0 } }

    /// An empty grid would look like a free day, so a calendar BT can't read says so instead.
    @ViewBuilder private var calendar: some View {
        let availability = store.calendarAvailability
        if availability.isReadable {
            LegacyScreen { CalendarScreen(store: store) }
        } else {
            Mac11Notice(
                title: availability.problem ?? "",
                message: "BT needs Calendar access to show your events.",
                action: ("Open Integrations…", { router.open(.settings(.integrations)) })
            )
        }
    }
}

/// Why a destination has nothing to show, with the way to fix it when there is one.
struct Mac11Notice: View {
    let title: String
    let message: String
    var action: (label: String, run: () -> Void)?

    var body: some View {
        VStack(spacing: 8) {
            Text(title).mac11(.title)
            Text(message)
                .mac11(.read)
                .foregroundStyle(.mac11(.muted))
                .multilineTextAlignment(.center)
                .frame(maxWidth: 460)
            if let action {
                Button(action.label, action: action.run).buttonStyle(.mac11(.primary)).padding(.top, 12)
            }
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// Hosts a Sand Grid screen until its Mac 11 replacement lands: its own light colors and type, and
/// scrolling when the window is smaller than the 1100 × 700 it was drawn for.
private struct LegacyScreen<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        GeometryReader { window in
            ScrollView([.horizontal, .vertical]) {
                content
                    .frame(
                        width: max(window.size.width, BTMetrics.minContentWidth),
                        height: max(window.size.height, 700)
                    )
            }
            .scrollBounceBehavior(.basedOnSize, axes: [.horizontal, .vertical])
        }
        .background(Color.btGround)
        .foregroundStyle(Color.btInk)
        .font(.inter(14))
        .tint(.btAccent)
        .environment(\.colorScheme, .light)
    }
}
