import Foundation

// Real sources replace `SampleData` through these. Each returns plain store values.

/// What BT knows from one source. Only `available` may be read as complete: an empty value there means there is nothing.
public enum SourceState<Value: Equatable & Sendable>: Equatable, Sendable {
    case loading
    case available(Value)
    /// Read earlier, and it may have changed since.
    case stale(Value)
    /// The reason, in words for the owner.
    case unavailable(String)
    /// The owner hasn't given access. Carries the reason too.
    case denied(String)

    public var value: Value? {
        switch self {
        case .available(let value), .stale(let value): value
        case .loading, .unavailable, .denied: nil
        }
    }
}

/// EventKit (Apple and Google through macOS Calendar). `AppStore` reads a window of events,
/// writes edits back and reloads when `changeToken` moves.
@MainActor
public protocol CalendarSource: AnyObject {
    var changeToken: Int { get }
    var hasAccess: Bool { get }
    func events(in interval: DateInterval) -> [CalendarEvent]
    /// Returns the event as stored; EventKit can give an edited occurrence a new id.
    func save(_ event: CalendarEvent) throws -> CalendarEvent
    /// The same for an event that is there already. Throws if it isn't any more, where `save` would make a new one.
    func update(_ event: CalendarEvent) throws -> CalendarEvent
    func delete(_ event: CalendarEvent) throws
}

extension CalendarSource {
    public func update(_ event: CalendarEvent) throws -> CalendarEvent { try save(event) }
}

/// Editor coding sessions, one project per editor project name. Roadmaps and goals stay in `AppStore`.
@MainActor
public protocol CodeActivitySource: AnyObject {
    var changeToken: Int { get }
    /// Projects with the activity that started at or after `start`, busiest first.
    func projects(since start: Date) -> [Project]
}
