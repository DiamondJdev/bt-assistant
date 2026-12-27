import Foundation

/// The hours BT plans in, 8 AM to 10 PM.
enum CalTimeline {
    static let startHour = 8.0
    static let endHour = 22.0
    static var span: Double { endHour - startHour }

    /// Hours since midnight, e.g. 14:30 → 14.5.
    static func hour(_ date: Date, _ cal: Calendar) -> Double {
        let c = cal.dateComponents([.hour, .minute, .second], from: date)
        return Double(c.hour ?? 0) + Double(c.minute ?? 0) / 60 + Double(c.second ?? 0) / 3600
    }
}

/// Week and month date math. Weeks start on the calendar's first weekday (Monday for `.bt`).
enum CalDates {
    static func weekStart(_ date: Date, _ cal: Calendar) -> Date {
        cal.dateInterval(of: .weekOfYear, for: date)?.start ?? cal.startOfDay(for: date)
    }

    static func monthStart(_ date: Date, _ cal: Calendar) -> Date {
        cal.dateInterval(of: .month, for: date)?.start ?? cal.startOfDay(for: date)
    }

    /// Whole weeks covering the month: 35 days, or 42 when the month needs a sixth row.
    static func monthGrid(_ date: Date, _ cal: Calendar) -> [Date] {
        let first = monthStart(date, cal)
        let gridStart = weekStart(first, cal)
        let days = cal.range(of: .day, in: .month, for: first)?.count ?? 30
        let lead = cal.dateComponents([.day], from: gridStart, to: first).day ?? 0
        let count = lead + days > 35 ? 42 : 35
        return (0..<count).map { cal.date(byAdding: .day, value: $0, to: gridStart)! }
    }

    /// What is on `day`, in order. An event past midnight is on both days, but something due is due once.
    static func events(on day: Date, in events: [CalendarEvent], _ cal: Calendar) -> [CalendarEvent] {
        CalWeekLayout.events(on: day, in: events, calendar: cal)
            .filter { $0.kind != .deadline || cal.isDate($0.start, inSameDayAs: day) }
            .sorted { $0.start < $1.start }
    }

    /// Moves the shown date by one period of the mode.
    static func step(_ date: Date, mode: CalendarMode, by n: Int, _ cal: Calendar) -> Date {
        switch mode {
        case .day: cal.date(byAdding: .day, value: n, to: date)!
        case .week: cal.date(byAdding: .day, value: 7 * n, to: date)!
        case .month: cal.date(byAdding: .month, value: n, to: date)!
        }
    }
}

/// Text formats used across the three views.
enum CalFormat {
    /// "5:30" (12-hour, no suffix), like the mockups.
    static func time(_ date: Date, _ cal: Calendar) -> String {
        let c = cal.dateComponents([.hour, .minute], from: date)
        let h = c.hour ?? 0
        return String(format: "%d:%02d", (h + 11) % 12 + 1, c.minute ?? 0)
    }

    static func range(_ start: Date, _ end: Date, _ cal: Calendar, separator: String = "–") -> String {
        time(start, cal) + separator + time(end, cal)
    }

    /// 4.75 → "4h 45m", 3 → "3h".
    static func hours(_ h: Double) -> String {
        let minutes = Int((h * 60).rounded())
        return minutes % 60 == 0 ? "\(minutes / 60)h" : "\(minutes / 60)h \(minutes % 60)m"
    }

    static func string(_ date: Date, _ format: String, _ cal: Calendar) -> String {
        let f = DateFormatter()
        f.calendar = cal
        f.timeZone = cal.timeZone
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = format
        return f.string(from: date)
    }

    /// "Oct 19 – 25", or "Oct 26 – Nov 1" across months.
    static func span(_ first: Date, _ last: Date, _ cal: Calendar, separator: String = " – ") -> String {
        let sameMonth = cal.isDate(first, equalTo: last, toGranularity: .month)
        return string(first, "MMM d", cal) + separator + string(last, sameMonth ? "d" : "MMM d", cal)
    }

    /// Countdown to a deadline: "45m", "11h", "3d".
    static func countdown(from now: Date, to due: Date) -> String {
        let s = max(0, due.timeIntervalSince(now))
        if s < 3600 { return "\(Int(s / 60))m" }
        if s < 86400 { return "\(Int(s / 3600))h" }
        return "\(Int(s / 86400))d"
    }

    /// "APPLE · CLASS"
    static func sourceLabel(_ event: CalendarEvent) -> String {
        let kind: String = switch event.kind {
        case .classSession: CalWeekKind.classify(event) == .classSession ? "Class" : "Event"
        case .work: "Work"
        case .focusLogged: "Logged"
        case .studyPlanned: "Study"
        case .btDraft: "Draft"
        case .deadline: "Due"
        }
        return "\(event.source.rawValue) · \(kind)".uppercased()
    }
}
