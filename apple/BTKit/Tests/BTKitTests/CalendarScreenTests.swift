import Foundation
import Testing
@testable import BTKit

@MainActor
struct CalendarScreenTests {
    static let cal = Calendar.bt
    /// Thursday 22 Oct 2026, 12:46 — the mockups' "now".
    static let thursday = at(22, 12, 46)

    static func at(_ day: Int, _ hour: Int, _ minute: Int = 0, month: Int = 10) -> Date {
        cal.date(from: DateComponents(year: 2026, month: month, day: day, hour: hour, minute: minute))!
    }

    func makeStore() -> AppStore { AppStore(clock: { Self.thursday }) }

    // MARK: Dates

    @Test func monthGridCoversWholeWeeks() {
        let oct = CalDates.monthGrid(Self.thursday, Self.cal)
        #expect(oct.count == 35)
        #expect(oct.first == Self.at(28, 0, month: 9))
        #expect(oct.last == Self.at(1, 0, month: 11))
        // August 2026 starts on a Saturday and needs a sixth row.
        #expect(CalDates.monthGrid(Self.at(10, 12, month: 8), Self.cal).count == 42)
    }

    @Test func stepMovesByThePeriodOfTheMode() {
        #expect(CalDates.step(Self.thursday, mode: .day, by: -1, Self.cal) == Self.at(21, 12, 46))
        #expect(CalDates.step(Self.thursday, mode: .week, by: 1, Self.cal) == Self.at(29, 12, 46))
        #expect(CalDates.step(Self.thursday, mode: .month, by: 1, Self.cal) == Self.at(22, 12, 46, month: 11))
    }

    @Test func formats() {
        #expect(CalFormat.time(Self.at(22, 17, 30), Self.cal) == "5:30")
        #expect(CalFormat.time(Self.at(22, 0, 5), Self.cal) == "12:05")
        #expect(CalFormat.hours(4.75) == "4h 45m")
        #expect(CalFormat.hours(3) == "3h")
        #expect(CalFormat.span(Self.at(26, 0), Self.at(1, 0, month: 11), Self.cal) == "Oct 26 – Nov 1")
        #expect(CalFormat.countdown(from: Self.thursday, to: Self.at(22, 23, 59)) == "11h")
        #expect(CalFormat.countdown(from: Self.thursday, to: Self.at(25, 23, 59)) == "3d")
    }

    // MARK: Layers

    @Test func monthLayersLeaveWorkOffByDefault() {
        let store = makeStore()
        let shown = CalLayers.visible(store.events, showing: store.calendarScreen.monthLayers)
        #expect(!shown.contains { $0.kind == .work })
        #expect(shown.contains { $0.kind == .focusLogged })
    }

    // MARK: New event

    @Test func newEventGoesInTheNextFreeHourAndOpens() {
        let store = makeStore()
        store.calendarMode = .month
        let e = store.calNewEvent()
        // 1–7 PM is taken by Discrete Math, HW 6, SI and the draft.
        #expect(e.start == Self.at(22, 19))
        #expect(e.kind == .studyPlanned)
        #expect(store.calendarScreen.eventEditor?.id == e.id)
        #expect(store.event(e.id) == nil)
        #expect(store.calendarMode == .month)
    }

    @Test func newEventLateInTheEveningStartsAfterNow() {
        let late = Self.at(22, 21, 20)
        #expect(AppStore(clock: { late }).calNewEvent().start == Self.at(22, 21, 30))
        // The next quarter hour is tomorrow, which isn't the day on screen.
        let midnight = Self.at(22, 23, 50)
        #expect(AppStore(clock: { midnight }).calNewEvent().start == midnight)
    }

    // MARK: Day

    @Test func parseUsesDurationTitleAndAfterAnchor() {
        let store = makeStore()
        let d = CalDayDraft.parse("1h CHEM lab report after SI", day: Self.thursday, now: Self.thursday, events: store.events, cal: Self.cal)
        #expect(d.title == "CHEM lab report")
        #expect(d.start == Self.at(22, 17, 15))
        #expect(d.end == Self.at(22, 18, 15))
        #expect(d.focusText == "2 × 25 with a 5 min break")
        #expect(d.why.contains("SI"))
    }

    @Test func parseWithoutAnchorFindsOpenTime() {
        let store = makeStore()
        let d = CalDayDraft.parse("45m read chapter 3", day: Self.thursday, now: Self.thursday, events: store.events, cal: Self.cal)
        #expect(d.title == "Read chapter 3")
        #expect(d.duration == 45 * 60)
        #expect(d.start >= Self.thursday)
        #expect(!store.events.contains { $0.kind != .deadline && $0.start < d.end && $0.end > d.start })
        #expect(CalDayDraft.parse("  ", day: Self.thursday, now: Self.thursday, events: [], cal: Self.cal).title == "Study block")
    }

    @Test func aFullDayHasNoOpenTime() {
        let day = Self.at(23, 12)
        let busy = [CalendarEvent(title: "Conference", start: Self.at(23, 8), end: Self.at(23, 23), kind: .work, source: .google)]
        let full = CalDayDraft.parse("1h reading", day: day, now: Self.thursday, events: busy, cal: Self.cal)
        #expect(!full.fits && full.why == "No open time that day")
        let free = CalDayDraft.parse("1h reading", day: day, now: Self.thursday, events: [], cal: Self.cal)
        #expect(free.fits && free.why == "First open time that day")
    }

    @Test func addingTheDraftUpdatesHoursAndDueSoon() {
        let store = makeStore()
        let before = CalHoursBreakdown(day: Self.thursday, events: store.events(on: Self.thursday), cal: Self.cal)
        #expect(abs(before.classHours - 4.75) < 0.01)
        #expect(abs(before.focusHours - (1 + 0.83)) < 0.01)
        #expect(abs(before.openHours - (14 - before.classHours - before.focusHours)) < 0.01)
        let lab = { CalDueSoon.list(now: Self.thursday, events: store.events).first { $0.deadline.id == "due-lab" } }
        #expect(lab()?.booked.isEmpty == true)

        let d = CalDayDraft.parse(CalDayDraft.defaultPrompt, day: Self.thursday, now: Self.thursday, events: store.events, cal: Self.cal)
        store.calAddDayDraft(d)
        let after = CalHoursBreakdown(day: Self.thursday, events: store.events(on: Self.thursday), cal: Self.cal)
        #expect(abs(after.focusHours - before.focusHours - 1) < 0.01)
        #expect(lab()?.booked.count == 1)

        store.calUndoDayDraft()
        #expect(store.calendarScreen.dayDraftAddedID == nil)
        #expect(lab()?.booked.isEmpty == true)
    }

    @Test func focusedTimeBelongsToTheDayShown() {
        let store = makeStore()
        #expect(store.focusedSeconds(on: Self.at(20, 12)) == 90 * 60)
        #expect(store.focusedSeconds(on: Self.thursday) == Double(store.focusedTodaySeconds))
        #expect(store.focusedSeconds(on: Self.at(23, 12)) == 0)
    }

    @Test func editDetailsOpensAnUnsavedDraft() {
        let store = makeStore()
        let d = CalDayDraft.parse(CalDayDraft.defaultPrompt, day: Self.thursday, now: Self.thursday, events: store.events, cal: Self.cal)
        store.calAddDayDraft(d, edit: true)
        #expect(store.calendarScreen.eventEditor?.event.title == d.title)
        #expect(store.calendarScreen.eventEditor?.isNew == true)
        #expect(store.calendarScreen.dayDraftAddedID == nil)
    }

    @Test func dayRowsPutNowGapAndDueInOrder() {
        let store = makeStore()
        let rows = CalDayRow.rows(day: Self.thursday, now: Self.thursday, events: store.events, cal: Self.cal)
        let ids = rows.map(\.id)
        #expect(ids.firstIndex(of: "now")! == ids.firstIndex(of: "h2")! + 1)
        #expect(ids.firstIndex(of: "gap")! > ids.firstIndex(of: "draft")!)
        #expect(ids.last == "due-due-hw6")
        guard case let .gap(start, hours) = rows.first(where: { $0.id == "gap" }) else { Issue.record("no gap"); return }
        #expect(start == Self.at(22, 18, 30))
        #expect(hours == 4.5)
        guard case let .event(_, isPast) = rows.first(where: { $0.id == "h1" }) else { return }
        #expect(isPast)
    }

    @Test func anEveningPastMidnightDoesntOpenTheNextDayAtNight() {
        let party = CalendarEvent(id: "party", title: "Party", start: Self.at(24, 23), end: Self.at(25, 1), kind: .work, source: .google)
        let gap = CalDayRow.gap(day: Self.at(25, 0), now: Self.thursday, events: [party], cal: Self.cal)
        #expect(gap?.start == Self.at(25, 8))
        // One that runs into the morning still counts.
        let shift = CalendarEvent(id: "shift", title: "Shift", start: Self.at(24, 22), end: Self.at(25, 9), kind: .work, source: .google)
        #expect(CalDayRow.gap(day: Self.at(25, 0), now: Self.thursday, events: [shift], cal: Self.cal)?.start == Self.at(25, 9))
    }

    @Test func aShiftPastMidnightIsOnBothDays() {
        let store = makeStore()
        store.events = [
            CalendarEvent(id: "shift", title: "Shift", start: Self.at(24, 22), end: Self.at(25, 9), kind: .work, source: .google),
            // Due once, on the day it starts.
            CalendarEvent(id: "due", title: "Essay", start: Self.at(24, 23, 59), end: Self.at(25, 0, 29), kind: .deadline, source: .blackboard),
        ]
        #expect(store.events(on: Self.at(24, 12)).map(\.id) == ["shift", "due"])
        #expect(store.events(on: Self.at(25, 12)).map(\.id) == ["shift"])
        #expect(store.events(on: Self.at(26, 12)).isEmpty)
        let sunday = CalDayRow.rows(day: Self.at(25, 12), now: Self.thursday, events: store.events, cal: Self.cal)
        #expect(sunday.first?.id == "shift")
        let draft = CalDayDraft.parse("1h reading", day: Self.at(25, 12), now: Self.thursday, events: store.events, cal: Self.cal)
        #expect(draft.start == Self.at(25, 9))
    }

    // MARK: Month

    @Test func loadBarIsBookedShareOfTheDay() {
        let store = makeStore()
        let thu = CalMonthMath.load(day: Self.thursday, events: store.events(on: Self.thursday), cal: Self.cal)
        #expect(abs(thu - (4.75 + 1 + 0.83) / 14) < 0.01)
        let sat = CalMonthMath.load(day: Self.at(24, 0), events: store.events(on: Self.at(24, 0)), cal: Self.cal)
        #expect(abs(sat - 8.0 / 14) < 0.01)
        #expect(CalMonthMath.load(day: Self.at(5, 0), events: [], cal: Self.cal) == 0)
        let allDay = CalendarEvent(title: "x", start: Self.at(5, 0), end: Self.at(5, 23), kind: .work, source: .google)
        #expect(CalMonthMath.load(day: Self.at(5, 0), events: [allDay], cal: Self.cal) == 1)
    }

    @Test func aMonthCellNamesEveryDeadline() {
        let due = ["Lab report", "HW 6"].map {
            CalendarEvent(title: $0, start: Self.at(23, 23, 59), end: Self.at(23, 23, 59), kind: .deadline, source: .blackboard)
        }
        #expect(CalMonthMath.dueTitle(due) == "Lab report +1")
        #expect(CalMonthMath.dueTitle([due[0]]) == "Lab report")
        #expect(CalMonthMath.dueTitle([]) == nil)
        #expect(CalMonthMath.cellLabel(Self.at(23, 0), dues: due, allDay: [], itemCount: 2, cal: Self.cal)
            == "Friday October 23, Lab report due, HW 6 due, 2 items")
    }

    @Test func tickBarSplitsLoggedAndBooked() {
        #expect(CalMonthMath.ticks(logged: 26, booked: 13.75) == (26, 14))
        #expect(CalMonthMath.ticks(logged: 38, booked: 10) == (38, 2))
    }

    @Test func lookAheadDraftsNextWeekAndUndoes() {
        let store = makeStore()
        store.calendarScreen.monthLayers.remove(.study)
        let booked = CalMonthMath.study(month: Self.thursday, now: Self.thursday, events: store.events, cal: Self.cal).booked
        store.calDraftLookAhead()
        #expect(store.calendarScreen.monthDraftIDs.count == 4)
        #expect(store.calendarScreen.monthLayers.contains(.study))
        let drafts = store.calendarScreen.monthDraftIDs.compactMap(store.event)
        #expect(drafts.allSatisfy { $0.kind == .btDraft && $0.start >= Self.at(26, 0) && $0.start < Self.at(31, 0) })
        let after = CalMonthMath.study(month: Self.thursday, now: Self.thursday, events: store.events, cal: Self.cal).booked
        #expect(abs(after - booked - 4.75) < 0.01)
        store.calUndoLookAhead()
        #expect(store.calendarScreen.monthDraftIDs.isEmpty)
        #expect(drafts.allSatisfy { store.event($0.id) == nil })
    }
}

private extension CalDayDraft {
    var duration: TimeInterval { end.timeIntervalSince(start) }
}
