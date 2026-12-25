import Foundation

/// One subscription's status in Settings. Claude and Codex get the same words for the same thing.
struct ProviderSummary: Equatable {
    let label: String
    let hue: Mac11.Hue
    let detail: String?

    init(label: String, hue: Mac11.Hue, detail: String?) {
        self.label = label
        self.hue = hue
        self.detail = detail
    }

    init(_ state: SourceState<ProviderStatus>?, now: Date, calendar: Calendar) {
        switch state {
        case nil, .loading?: self.init(label: "Checking…", hue: .muted, detail: nil)
        case .unavailable(let reason)?, .denied(let reason)?: self.init(label: "Unavailable", hue: .warn, detail: reason)
        case .available(let status)?: self.init(status, now: now, calendar: calendar)
        case .stale(let status)?:
            let known = Self(status, now: now, calendar: calendar)
            self.init(label: known.label, hue: .muted, detail: ["May be out of date", known.detail].compactMap { $0 }.joined(separator: " · "))
        }
    }

    init(_ status: ProviderStatus, now: Date, calendar: Calendar) {
        let facts = [status.accountLabel.map(Self.plan), status.version.map { "Version \($0)" }]
        func joined(_ parts: [String?]) -> String? {
            let said = parts.compactMap { $0 }
            return said.isEmpty ? nil : said.joined(separator: " · ")
        }
        switch status.status {
        case "ready": self.init(label: "Ready", hue: .ok, detail: joined(facts))
        case "limited" where status.signedIn:
            let reset = BTFormat.resetText(status.resetAt, now: now, calendar: calendar).map { "Resets \($0)" }
            self.init(label: "Limited", hue: .warn, detail: joined([reset] + facts))
        default:
            // A check that failed also says it isn't signed in (CHECK_FAILED in bt/llm/status.py), which it can't know.
            let failed = status.signedIn || status.message?.hasPrefix("Could not check") == true
            self.init(label: !status.installed ? "Not installed" : failed ? "Unavailable" : "Signed out", hue: .warn, detail: status.settingsMessage)
        }
    }

    /// "plus" and "self_serve_business" as the owner reads them.
    private static func plan(_ label: String) -> String {
        "\(label.prefix(1).uppercased())\(label.dropFirst()) plan".replacingOccurrences(of: "_", with: " ")
    }
}

/// One usage limit as its card shows it.
struct UsageCardState: Equatable {
    /// Use against the time that has passed.
    enum Pace { case ahead, behind }

    let percent: String?
    let caption: String
    let fraction: Double?
    let isHigh: Bool
    /// How much of the window has passed, for the marker.
    let elapsed: Double?
    let pace: Pace?
    let resetsIn: String?

    init(_ reading: UsageReading?, now: Date, calendar: Calendar) {
        let level = UsageLevel(reading, now: now, calendar: calendar)
        (fraction, isHigh) = (level.fraction, level.isHigh)
        guard let reading, let used = reading.usedPercent, let fraction = level.fraction else {
            percent = nil
            caption = reading?.usedPercent == nil ? "Not reported" : level.label
            (elapsed, pace, resetsIn) = (nil, nil, nil)
            return
        }
        percent = BTFormat.percent(used / 100)
        caption = level.isStale ? "used at \(ChatText.time(reading.checkedAt, now: now, calendar: calendar))" : "used"
        let left = reading.resetsAt?.timeIntervalSince(now)
        resetsIn = left.map(Self.timeLeft)
        elapsed = left.flatMap { left in
            reading.windowMinutes.flatMap { $0 > 0 ? min(max(1 - left / (Double($0) * 60), 0), 1) : nil }
        }
        // An old reading can't be compared with the time now.
        pace = level.isStale ? nil : elapsed.map { fraction > $0 ? .ahead : .behind }
    }

    /// "47m", "4h 12m", "1d 0h".
    static func timeLeft(_ seconds: TimeInterval) -> String {
        let minutes = max(1, Int(seconds / 60))
        if minutes < 60 { return "\(minutes)m" }
        if minutes < 24 * 60 { return "\(minutes / 60)h \(minutes % 60)m" }
        return "\(minutes / (24 * 60))d \(minutes / 60 % 24)h"
    }

    /// The session and weekly limits, reported or not, then any others. Empty when nothing was reported.
    static func limits(of record: ProviderCapabilities?) -> [(title: String, reading: UsageReading?)] {
        guard let record, !record.usage.isEmpty else { return [] }
        let main = [record.session, record.week]
        return [("Session", record.session), ("Weekly", record.week)]
            + record.usage.filter { !main.contains($0) }.map { ($0.title(for: record.provider), $0) }
    }
}
