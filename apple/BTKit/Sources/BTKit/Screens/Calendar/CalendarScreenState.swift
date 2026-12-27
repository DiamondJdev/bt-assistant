import Foundation
import Observation

/// UI state that only the Calendar screen uses. Shared data belongs on `AppStore`.
@MainActor
@Observable
public final class CalendarScreenState {
    var eventEditor: CalEventDraft?
    var dayPanel: CalDayPanel?
    var showFocusHistory: Bool {
        didSet { defaults?.set(showFocusHistory, forKey: "calendar.showFocusHistory") }
    }
    private let defaults: UserDefaults?

    // Week
    var weekTodayRequest = 0

    // Day
    var nlInput = CalDayDraft.defaultPrompt
    /// Set by Send; nil shows the draft parsed from the default prompt.
    var dayDraft: CalDayDraft?
    var dayDraftAddedID: String?

    // Month
    var monthLayers: Set<CalMonthLayer> = [.study, .due, .classes]
    var monthDraftIDs: [String] = []

    public init(defaults: UserDefaults? = nil) {
        self.defaults = defaults
        showFocusHistory = defaults?.bool(forKey: "calendar.showFocusHistory") ?? false
    }

    func planningEvents(_ events: [CalendarEvent]) -> [CalendarEvent] {
        events.filter { showFocusHistory || $0.kind != .focusLogged }
    }
}

enum CalDayPanel {
    case composer, summary
}

struct CalEventDraft: Identifiable {
    var event: CalendarEvent
    var isNew: Bool
    var id: String { event.id }
    var isEditable: Bool { event.kind != .focusLogged && !event.isAllDay }
    var isValid: Bool { event.end > event.start && !event.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    mutating func moveStart(to start: Date) {
        let duration = event.duration
        event.start = start
        event.end = start.addingTimeInterval(duration)
    }

    mutating func setDuration(minutes: Int) {
        event.end = event.start.addingTimeInterval(Double(minutes * 60))
    }
}

/// Month toolbar layer pills. Work is off by default.
enum CalMonthLayer: String, CaseIterable, Hashable {
    case study, due, classes, work

    var name: String {
        switch self {
        case .study: "Study"
        case .due: "Due"
        case .classes: "Class"
        case .work: "Work"
        }
    }

    var kinds: Set<EventKind> {
        switch self {
        case .study: [.studyPlanned, .btDraft, .focusLogged]
        case .due: [.deadline]
        case .classes: [.classSession]
        case .work: [.work]
        }
    }
}

enum CalLayers {
    static func visible(_ events: [CalendarEvent], showing layers: Set<CalMonthLayer>) -> [CalendarEvent] {
        let on = layers.reduce(into: Set<EventKind>()) { $0.formUnion($1.kinds) }
        return events.filter { on.contains($0.kind) }
    }
}
