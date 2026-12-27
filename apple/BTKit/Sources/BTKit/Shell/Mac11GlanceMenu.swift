import AppKit
import SwiftUI

public struct Mac11MenuBarMark: View {
    public init() {}

    public var body: some View {
        Text("BT").fontWeight(.semibold).accessibilityLabel("BT")
    }
}

public struct Mac11GlanceMenu: View {
    let store: AppStore
    let entry: Mac11Entry

    public init(store: AppStore, entry: Mac11Entry) {
        BTFont.register()
        self.store = store
        self.entry = entry
    }

    public var body: some View {
        let _ = store.now
        let now = Date.now
        let glance = GlanceState(store: store, at: now)
        ScrollView {
            VStack(alignment: .leading, spacing: 8) {
                Group {
                    if let hero = glance.hero {
                        heroView(hero, now: now)
                    } else if let next = glance.nextEvent {
                        heroText("Next on your calendar", detail: next.title)
                    } else if case .available = store.homeEvents {
                        heroText("No upcoming calendar items")
                    } else if case .loading = store.homeEvents {
                        heroText("Loading your calendar…")
                    } else {
                        heroText("Calendar unavailable", detail: "Open Integrations to check access.")
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
                .background(.mac11(.panel), in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
                .overlay(RoundedRectangle(cornerRadius: Mac11.Radius.m).strokeBorder(.mac11(.line)))

                VStack(spacing: 0) {
                    ForEach(glance.rows) { row in subjectRow(row) }
                    ForEach(glance.warnings) { row in subjectRow(row, warning: true) }
                }
                Divider()
                VStack(spacing: 0) {
                    footer("Open BT", shortcut: "o", keys: "⌘O") { entry.open(.home) }
                    footer("Settings…", shortcut: ",", keys: "⌘,") { entry.open(.settings(.general)) }
                    footer("Quit BT", shortcut: "q", keys: "⌘Q") { NSApp.terminate(nil) }
                }
            }
            .padding(10)
        }
        .frame(width: 290)
        .frame(maxHeight: 540)
        .fixedSize(horizontal: false, vertical: true)
        .background(.mac11(.bar))
        .foregroundStyle(.mac11(.ink))
        .mac11(.meta)
        .tint(.mac11(.act))
        .preferredColorScheme(.dark)
        .task {
            (store.calendarSource as? CalendarStore)?.refreshAccess()
            store.calendar.timeZone = .current
            while !Task.isCancelled {
                store.tick()
                try? await Task.sleep(for: .seconds(1))
            }
        }
    }

    @ViewBuilder private func heroView(_ item: GlanceItem, now: Date) -> some View {
        switch item {
        case let .focus(title, end, duration, isBreak):
            timer(isBreak ? "Break" : title, remaining: end.timeIntervalSince(now), duration: duration, isBreak: isBreak, isPaused: false)
        case let .paused(title, remaining, duration, isBreak):
            timer(isBreak ? "Break" : title, remaining: remaining, duration: duration, isBreak: isBreak, isPaused: true)
        case let .event(event):
            let minutes = max(0, Int((event.start.timeIntervalSince(now) / 60).rounded(.up)))
            countdown("\(minutes)", unit: minutes == 1 ? "minute to event" : "minutes to event")
            heroText(event.title, detail: [BTFormat.clockWithPeriod(event.start, store.calendar), event.location]
                .compactMap { $0 }.joined(separator: " · "))
            openButton("Open in Calendar", target: item.target)
        case let .pitch(_, title, count):
            countdown("\(count)", unit: "waiting in Inbox")
            heroText(title)
            openButton("Review", target: item.target)
        case let .coding(_, name, since):
            let minutes = max(0, Int(now.timeIntervalSince(since) / 60))
            countdown("\(minutes)", unit: minutes == 1 ? "minute coding" : "minutes coding")
            heroText(name)
            openButton("Open Project", target: item.target)
        case let .deadline(event):
            let date = event.isAllDay ? event.end : event.start
            let seconds = Int(date.timeIntervalSince(now))
            let hours = Double(seconds) / 3600
            if hours < 1 { countdown("\(max(1, Int(ceil(hours * 60))))", unit: "min until due") }
            else if hours < 24 { countdown("\(Int(ceil(hours)))", unit: "hr until due") }
            else { countdown("\(Int(ceil(hours / 24)))", unit: "days until due") }
            heroText(event.title, detail: event.start.formatted(event.isAllDay ? .dateTime.weekday(.wide) : .dateTime.weekday(.wide).hour().minute()))
            openButton("Open in Calendar", target: item.target)
        }
    }

    @ViewBuilder private func timer(_ title: String, remaining: TimeInterval, duration: TimeInterval, isBreak: Bool, isPaused: Bool) -> some View {
        let seconds = max(0, Int(remaining.rounded(.up)))
        countdown(ActiveFocusSession.clock(seconds), unit: "left in \(isBreak ? "break" : "focus")\(isPaused ? ", paused" : "")")
        heroText(title)
        if duration > 0 {
            ProgressView(value: min(Double(seconds) / duration, 1))
                .accessibilityLabel(isBreak ? "Break time remaining" : "Focus time remaining")
        }
        HStack {
            Button(isPaused ? "Resume" : "Pause") { if isPaused { store.pomodoro?.resume() } else { store.pomodoro?.pause() } }
            Button("End session") { store.pomodoro?.stop() }
        }
        .buttonStyle(.mac11())
    }

    private func heroText(_ title: String, detail: String? = nil) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).mac11(.head).accessibilityAddTraits(.isHeader)
            if let detail { Text(detail).foregroundStyle(.mac11(.muted)) }
        }
    }

    private func countdown(_ number: String, unit: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(number).mac11(.stat)
            Text(unit).foregroundStyle(.mac11(.muted))
        }
        .accessibilityElement(children: .combine)
    }

    private func openButton(_ title: String, target: Mac11Target) -> some View {
        Button(title) { entry.open(target) }.buttonStyle(.mac11())
    }

    private func subjectRow(_ row: GlanceState.Row, warning: Bool = false) -> some View {
        Button { entry.open(row.target) } label: {
            HStack(spacing: 8) {
                Image(systemName: row.icon).frame(width: 16).accessibilityHidden(true)
                Text(row.title).frame(maxWidth: .infinity, alignment: .leading)
                if let detail = warning ? "Fix" : row.detail {
                    Text(detail).foregroundStyle(.mac11(warning ? .warn : .muted))
                }
            }
            .foregroundStyle(.mac11(warning ? .warn : .ink))
        }
        .buttonStyle(.mac11(.flat))
        .accessibilityHint(warning ? "Opens Settings" : "Opens in BT")
    }

    private func footer(_ title: String, shortcut: KeyEquivalent, keys: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack {
                Text(title)
                Spacer()
                Text(keys).foregroundStyle(.mac11(.muted)).accessibilityHidden(true)
            }
        }
        .buttonStyle(.mac11(.flat))
        .keyboardShortcut(shortcut)
    }
}
