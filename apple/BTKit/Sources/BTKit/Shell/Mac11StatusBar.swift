import SwiftUI

/// Whether the calendar can answer "am I free?".
enum CalendarAvailability: Equatable {
    case available, missing, denied
    case failed(String)

    /// What to tell the owner; nil when the calendar is fine.
    var problem: String? {
        switch self {
        case .available: nil
        case .missing: "Calendar isn't connected"
        case .denied: "Calendar access is off"
        case .failed(let message): message
        }
    }

    /// False when an empty day would mean nothing.
    var isReadable: Bool { self != .missing && self != .denied }
}

extension AppStore {
    var calendarAvailability: CalendarAvailability {
        guard let calendarSource else { return .missing }
        guard calendarSource.hasAccess else {
            return (calendarSource as? CalendarStore)?.access == .notDetermined ? .missing : .denied
        }
        return calendarError.map(CalendarAvailability.failed) ?? .available
    }
}

/// The title bar's right side, from facts BT has. Weather joins once something supplies it.
struct Mac11StatusFacts: Equatable {
    enum Hub: Equatable {
        case none
        case checking(name: String), online(name: String), offline(name: String)
    }

    let warning: String?
    let hub: Hub
    /// "Focus" or "Break" with the time left; nil when no timer is running or paused.
    let focus: Timer?

    struct Timer: Equatable {
        let label: String
        let clock: String
    }

    @MainActor init(store: AppStore, calendar: CalendarAvailability) {
        warning = calendar.problem
        if let chat = store.chat, let host = chat.endpoints?.sessionsURL.host() {
            let name = ["127.0.0.1", "localhost", "::1"].contains(host) ? "Test hub" : "Firefly"
            hub = switch chat.isReachable {
            case nil: .checking(name: name)
            case true?: .online(name: name)
            case false?: .offline(name: name)
            }
        } else {
            hub = .none
        }
        if let state = store.pomodoro?.state, state.isRunning || state.isPaused {
            let name = store.focus.mode == .break ? "Break" : "Focus"
            focus = Timer(label: state.isPaused ? "\(name) paused" : name, clock: store.focus.clock)
        } else {
            focus = nil
        }
    }
}

struct Mac11StatusBar: View {
    let store: AppStore
    let router: Mac11Router
    /// Below 1200pt labels become tooltips. The focus time always stays.
    let compact: Bool

    var body: some View {
        let facts = Mac11StatusFacts(store: store, calendar: store.calendarAvailability)
        HStack(spacing: compact ? 12 : 20) {
            if let warning = facts.warning {
                // Calendar explains the problem and links to System Settings; BT's Settings has nothing on it yet.
                Button { router.open(.calendar(store.calendarMode)) } label: {
                    Mac11Warning(label: warning, compact: compact)
                }
                .buttonStyle(.plain)
                .layoutPriority(-1)  // truncates before anything else in the bar
            }
            if !compact {
                Text(store.minute, format: .dateTime.weekday(.abbreviated).hour().minute())
                    .mac11(.meta)
                    .foregroundStyle(.mac11(.muted))
                    .lineLimit(1)
            }
            hub(facts.hub)
            if let focus = facts.focus { focusPill(focus) }
        }
        .fixedSize(horizontal: compact, vertical: true)
    }

    @ViewBuilder private func hub(_ hub: Mac11StatusFacts.Hub) -> some View {
        switch hub {
        case .none: hubButton("No server set", .warn)
        case .checking(let name): hubButton("\(name) checking", .muted)
        case .online(let name): Mac11Status(label: compact ? "\(name) online" : name, hue: .ok, compact: compact)
        case .offline(let name): hubButton("\(name) offline", .warn)
        }
    }

    private func hubButton(_ label: String, _ hue: Mac11.Hue) -> some View {
        Button { router.open(.settings(.general)) } label: { Mac11Status(label: label, hue: hue, compact: compact) }
            .buttonStyle(.plain)
            .accessibilityHint("Opens Settings")
    }

    private func focusPill(_ focus: Mac11StatusFacts.Timer) -> some View {
        Button { router.open(.focus) } label: {
            HStack(spacing: 8) {
                Image(nsImage: HomeIcon.timer).homeIcon()
                if !compact { Text(focus.label) }
                Text(focus.clock).home(13, 700)
            }
            .mac11(.meta, semibold: true)
            .fixedSize()  // or it wraps when the bar is tight
            .foregroundStyle(.mac11(.ink))
            .padding(.leading, 11)
            .padding(.trailing, 13)
            .frame(minHeight: 28)
            .background(.mac11(.raise), in: Capsule())
            .overlay(Capsule().strokeBorder(.mac11(.line)))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(focus.label)
        .accessibilityLabel("\(focus.label), \(focus.clock) left")
    }
}
