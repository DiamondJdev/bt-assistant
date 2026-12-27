import EventKit

public enum EditSpan: String, Sendable {
    case thisEvent = "this_event"
    case futureEvents = "future_events"

    var ekSpan: EKSpan {
        switch self {
        case .thisEvent: .thisEvent
        case .futureEvents: .futureEvents
        }
    }
}
