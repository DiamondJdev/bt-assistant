import EventKit
import Observation

public enum CalendarAccess: Sendable {
    case notDetermined, granted, denied
}

/// BT Dev reads the owner's real calendar but never changes it.
struct CalendarReadOnly: LocalizedError {
    var errorDescription: String? { "BT Dev can read your calendar but not change it." }
}

struct CalendarEventGone: LocalizedError {
    var errorDescription: String? { "this event isn't in Calendar any more" }
}

/// The only type that touches `EKEventStore`. Other modules read events through
/// `events(from:to:)` and `nextEvent(after:)` and observe `changeToken`.
@MainActor
@Observable
public final class CalendarStore {
    public private(set) var access: CalendarAccess
    /// Bumps on `.EKEventStoreChanged`, so views and other modules re-read events.
    public private(set) var changeToken = 0

    @ObservationIgnored let store: EKEventStore

    let readOnly: Bool

    @ObservationIgnored private let authorization: () -> EKAuthorizationStatus

    public init(
        store: EKEventStore = EKEventStore(), readOnly: Bool = false,
        authorization: @escaping () -> EKAuthorizationStatus = { EKEventStore.authorizationStatus(for: .event) }
    ) {
        self.store = store
        self.readOnly = readOnly
        self.authorization = authorization
        access = Self.access(authorization())
        // ponytail: observer is never removed; the store lives as long as the app.
        NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: store, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.changeToken += 1 }
        }
    }

    private static func access(_ status: EKAuthorizationStatus) -> CalendarAccess {
        switch status {
        case .fullAccess: .granted
        case .notDetermined: .notDetermined
        default: .denied
        }
    }

    public func requestAccess() async {
        _ = try? await store.requestFullAccessToEvents()
        refreshAccess()
    }

    /// Re-reads the authorization status, for example after the owner changes it in System Settings.
    public func refreshAccess() {
        let current = Self.access(authorization())
        if current != access {
            access = current
            changeToken += 1
        }
    }

    public func events(from start: Date, to end: Date) -> [CalendarEventItem] {
        ekEvents(from: start, to: end).map(CalendarEventItem.init)
    }

    public func nextEvent(after date: Date) -> CalendarEventItem? {
        let end = Calendar.current.date(byAdding: .day, value: 7, to: date)!
        return BTKit.nextEvent(in: events(from: date, to: end), after: date)
    }

    public func writableCalendars() -> [EKCalendar] {
        guard access == .granted, !readOnly else { return [] }
        return store.calendars(for: .event)
            .filter(\.allowsContentModifications)
            .sorted { $0.title.localizedStandardCompare($1.title) == .orderedAscending }
    }

    public var defaultCalendar: EKCalendar? {
        access == .granted ? store.defaultCalendarForNewEvents : nil
    }

    /// The occurrence `item` refers to. Searches a window around the occurrence start
    /// because a moved occurrence keeps its original `occurrenceDate` but not its start.
    public func event(for item: CalendarEventItem) -> EKEvent? {
        event(identifier: item.eventIdentifier, occurrenceStart: item.occurrenceStart)
    }

    /// The occurrence of `identifier` that starts, or started before it was moved, at `occurrenceStart`.
    public func event(identifier: String, occurrenceStart: Date) -> EKEvent? {
        let calendar = Calendar.current
        let start = calendar.date(byAdding: .day, value: -7, to: occurrenceStart)!
        let end = calendar.date(byAdding: .day, value: 8, to: occurrenceStart)!
        let match = ekEvents(from: start, to: end).first {
            $0.calendarItemIdentifier == identifier && ($0.occurrenceDate ?? $0.startDate) == occurrenceStart
        }
        // No series-master fallback: for a repeating event it is the first occurrence, not the one asked for.
        if match == nil, let single = store.calendarItem(withIdentifier: identifier) as? EKEvent,
           !single.hasRecurrenceRules && !single.isDetached {
            return single
        }
        return match
    }

    public func newEvent() -> EKEvent {
        EKEvent(eventStore: store)
    }

    public func save(_ event: EKEvent, span: EditSpan) throws {
        guard !readOnly else { throw CalendarReadOnly() }
        try store.save(event, span: span.ekSpan, commit: true)
    }

    public func delete(_ event: EKEvent, span: EditSpan) throws {
        guard !readOnly else { throw CalendarReadOnly() }
        try store.remove(event, span: span.ekSpan, commit: true)
    }

    func ekEvents(from start: Date, to end: Date) -> [EKEvent] {
        guard access == .granted else { return [] }
        let predicate = store.predicateForEvents(withStart: start, end: end, calendars: nil)
        return store.events(matching: predicate).sorted { $0.startDate < $1.startDate }
    }
}

extension CalendarEventItem {
    init(_ event: EKEvent) {
        self.init(
            eventIdentifier: event.calendarItemIdentifier,
            occurrenceStart: event.occurrenceDate ?? event.startDate,
            title: event.title ?? "",
            start: event.startDate,
            end: event.endDate,
            isAllDay: event.isAllDay,
            calendarTitle: event.calendar?.title ?? "",
            location: event.location.flatMap { $0.isEmpty ? nil : $0 },
            isRecurring: event.hasRecurrenceRules || event.isDetached,
            isEditable: event.calendar?.allowsContentModifications ?? false
        )
    }
}
