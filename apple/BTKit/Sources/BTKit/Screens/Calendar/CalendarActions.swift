import Foundation

/// Calendar screen actions on the shared store. UI-only bits live on `calendarScreen`.
extension AppStore {
    // MARK: Navigation

    func calStep(_ n: Int) {
        calendarDate = CalDates.step(calendarDate, mode: calendarMode, by: n, calendar)
        selectedEventID = nil
    }

    func calGoToday() {
        calendarDate = now
    }

    func calSelect(_ id: String?) {
        selectedEventID = id
        calendarScreen.eventEditor = id.flatMap { selectedID in event(selectedID) ?? allDayEvents.first { $0.id == selectedID } }
            .map { CalEventDraft(event: $0, isNew: false) }
    }

    func calCancelEditor() {
        calendarScreen.eventEditor = nil
        selectedEventID = nil
    }

    @discardableResult
    func calSaveEditor(_ draft: CalEventDraft, startFocus: Bool = false) -> Bool {
        guard draft.isEditable, draft.isValid else { return false }
        var edited = draft.event
        edited.title = edited.title.trimmingCharacters(in: .whitespacesAndNewlines)
        let saved = draft.isNew ? addEvent(edited) : updateEvent(edited)
        guard let saved else { return false }
        calendarDate = saved.start
        calCancelEditor()
        if startFocus { self.startFocus(from: saved) }
        return true
    }

    var calVisibleEvents: [CalendarEvent] { calendarScreen.planningEvents(events) }

    // MARK: Editing

    /// First free hour-long slot from the next whole hour, 8 AM–10 PM, over the coming week.
    func calNextFreeSlot(after date: Date, length: TimeInterval = 3600) -> Date? {
        let startHour = Int(CalTimeline.startHour), endHour = Int(CalTimeline.endHour)
        for dayOffset in 0..<7 {
            guard let day = calendar.date(byAdding: .day, value: dayOffset, to: calendar.startOfDay(for: date)) else { continue }
            for h in startHour..<endHour {
                guard let slot = calendar.date(bySettingHour: h, minute: 0, second: 0, of: day), slot >= date,
                      slot.addingTimeInterval(length) <= calendar.date(bySettingHour: endHour, minute: 0, second: 0, of: day)!
                else { continue }
                let end = slot.addingTimeInterval(length)
                let clash = events.contains { $0.kind != .deadline && $0.kind != .focusLogged && $0.start < end && $0.end > slot }
                if !clash { return slot }
            }
        }
        return nil
    }

    /// "+ New event": a study block at the next free hour, opened for editing.
    @discardableResult
    func calNewEvent() -> CalendarEvent {
        let opening = calendar.date(bySettingHour: 8, minute: 0, second: 0, of: calendarDate)!
        let isToday = calendar.isDate(calendarDate, inSameDayAs: now)
        let searchStart = isToday ? max(opening, now) : opening
        let quarter: TimeInterval = 15 * 60
        let nextQuarter = Date(timeIntervalSinceReferenceDate: (now.timeIntervalSinceReferenceDate / quarter).rounded(.up) * quarter)
        let free = calNextFreeSlot(after: searchStart)
        let start = free.flatMap { calendar.isDate($0, inSameDayAs: calendarDate) ? $0 : nil } 
            ?? (!isToday ? opening : calendar.isDate(nextQuarter, inSameDayAs: calendarDate) ? nextQuarter : now)
        let event = CalendarEvent(
            title: "New event", start: start, end: start.addingTimeInterval(3600),
            kind: .studyPlanned, source: .bt, runAsFocus: true, focusPlan: "50/10"
        )
        calendarScreen.eventEditor = CalEventDraft(event: event, isNew: true)
        return event
    }

    // MARK: Day

    /// Adds the proposal, or opens an unsaved copy for editing.
    func calAddDayDraft(_ draft: CalDayDraft, edit: Bool = false) {
        let e = CalendarEvent(
            title: draft.title, start: draft.start, end: draft.end, kind: .studyPlanned, source: .bt,
            runAsFocus: true, focusPlan: draft.focusPlan
        )
        if edit {
            calendarScreen.eventEditor = CalEventDraft(event: e, isNew: true)
            selectedEventID = e.id
            calendarScreen.dayPanel = nil
            return
        }
        guard let saved = addEvent(e) else { return }
        calendarScreen.dayDraft = draft
        calendarScreen.dayDraftAddedID = saved.id
    }

    func calUndoDayDraft() {
        if let id = calendarScreen.dayDraftAddedID { deleteEvent(id) }
        calendarScreen.dayDraftAddedID = nil
    }

    /// Opens an unsaved study block at the start of the gap.
    func calFillGap(at start: Date) {
        let e = CalendarEvent(
            title: "Study block", start: start, end: start.addingTimeInterval(3600),
            kind: .studyPlanned, source: .bt, runAsFocus: true, focusPlan: "2×25"
        )
        calendarScreen.eventEditor = CalEventDraft(event: e, isNew: true)
    }

    // MARK: Month look-ahead

    /// Drafts BT blocks into next week and turns the Study layer on.
    func calDraftLookAhead() {
        guard calendarScreen.monthDraftIDs.isEmpty else { return }
        let drafts = CalMonthMath.lookAheadDrafts(now: now, cal: calendar)
        drafts.forEach { addEvent($0) }
        calendarScreen.monthDraftIDs = drafts.map(\.id)
        calendarScreen.monthLayers.insert(.study)
    }

    func calUndoLookAhead() {
        calendarScreen.monthDraftIDs.forEach { deleteEvent($0) }
        calendarScreen.monthDraftIDs = []
    }
}
