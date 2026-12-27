import EventKit
import Foundation
import Testing
@testable import BTKit

private func item(
    _ id: String,
    title: String? = nil,
    start: Date,
    end: Date? = nil,
    allDay: Bool = false
) -> CalendarEventItem {
    CalendarEventItem(
        eventIdentifier: id,
        occurrenceStart: start,
        title: title ?? id,
        start: start,
        end: end ?? start.addingTimeInterval(3600),
        isAllDay: allDay,
        calendarTitle: "Home",
        location: nil,
        isRecurring: false,
        isEditable: true
    )
}

struct CalendarEventItemTests {
    let calendar = testCalendar()

    @Test func nextEventSkipsAllDay() {
        let items = [
            item("allday", start: date(2026, 10, 21), end: date(2026, 10, 22), allDay: true),
            item("timed", start: date(2026, 10, 21, 15)),
        ]
        #expect(nextEvent(in: items, after: date(2026, 10, 20, 23))?.eventIdentifier == "timed")
    }

    @Test func nextEventSkipsInProgress() {
        let items = [
            item("now", start: date(2026, 10, 21, 13)),
            item("later", start: date(2026, 10, 21, 15)),
        ]
        #expect(nextEvent(in: items, after: date(2026, 10, 21, 13, 30))?.eventIdentifier == "later")
    }

    @Test func nextEventIsEarliestUpcoming() {
        let items = [
            item("c", start: date(2026, 10, 21, 18)),
            item("a", start: date(2026, 10, 21, 14)),
            item("b", start: date(2026, 10, 21, 16)),
        ]
        #expect(nextEvent(in: items, after: date(2026, 10, 21, 9))?.eventIdentifier == "a")
        #expect(nextEvent(in: items, after: date(2026, 10, 21, 19)) == nil)
    }

    @Test func snapshotNextAndCount() {
        let items = [
            item("cs", title: "CS 3013", start: date(2026, 10, 21, 14)),
            item("b", start: date(2026, 10, 21, 16)),
            item("c", start: date(2026, 10, 21, 18)),
        ]
        let snapshot = calendarSnapshot(items: items, now: date(2026, 10, 21, 13, 20), calendar: calendar)
        #expect(snapshot == "Calendar: next is CS 3013 at 2:00 PM (in 40m), id cs; 2 more events today.")
    }

    @Test func snapshotSingularAndNoneMore() {
        let one = [
            item("a", title: "Lab", start: date(2026, 10, 21, 14)),
            item("b", start: date(2026, 10, 21, 16, 30)),
        ]
        #expect(calendarSnapshot(items: one, now: date(2026, 10, 21, 12, 45), calendar: calendar)
            == "Calendar: next is Lab at 2:00 PM (in 1h 15m), id a; 1 more event today.")
        #expect(calendarSnapshot(items: one, now: date(2026, 10, 21, 15), calendar: calendar)
            == "Calendar: next is b at 4:30 PM (in 1h 30m), id b.")
    }

    @Test func snapshotNothingLeft() {
        let items = [
            item("a", start: date(2026, 10, 21, 9)),
            item("tomorrow", start: date(2026, 10, 22, 9)),
        ]
        #expect(calendarSnapshot(items: items, now: date(2026, 10, 21, 13), calendar: calendar)
            == "Calendar: nothing else today.")
    }

    @Test func spanMapping() {
        #expect(EditSpan.thisEvent.ekSpan == .thisEvent)
        #expect(EditSpan.futureEvents.ekSpan == .futureEvents)
        #expect(EditSpan.thisEvent.rawValue == "this_event")
        #expect(EditSpan.futureEvents.rawValue == "future_events")
    }
}
