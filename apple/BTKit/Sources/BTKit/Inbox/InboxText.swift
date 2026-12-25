import Foundation

/// Inbox's words, apart from the screen so tests can read them.
enum InboxText {
    /// What became of an action. Nil while it waits for the owner.
    static func status(_ action: InboxAction) -> (label: String, icon: String, hue: Mac11.Hue)? {
        switch action.state {
        case .proposed: nil
        case .approved: ("Accepted, waiting to run", "clock", .muted)
        case .running: ("Running…", "clock.arrow.circlepath", .muted)
        case .uncertain: ("Outcome unknown", "questionmark.circle", .warn)
        case .failed: ("Didn't happen", "exclamationmark.triangle", .warn)
        case .succeeded: ("Done", "checkmark.circle", .ok)
        case .declined: ("Declined", "xmark.circle", .muted)
        case .superseded: ("Held", "clock.badge.exclamationmark", .warn)
        case .cancelled: ("Stopped before it ran", "xmark.octagon", .warn)
        case .unknown: ("This version of BT doesn't know this state", "questionmark.circle", .muted)
        }
    }

    /// A time shows above the first pitch and after half an hour without one.
    static func startsNewTime(at index: Int, in pitches: [InboxPitch]) -> Bool {
        index == 0 || pitches[index].createdAt - pitches[index - 1].createdAt >= 30 * 60
    }

    static func age(_ date: Date?, now: Date, calendar: Calendar) -> String {
        "\(jobAge(date, now: now, calendar: calendar)) You can decide when it's back."
    }

    /// Only a count Firefly stands behind now may say that nothing waits. Nil when BT doesn't know one.
    static func home(_ waiting: SourceState<Int>) -> (number: String?, detail: String?) {
        switch waiting {
        case .available(let count): ("\(count)", count == 0 ? "Nothing needs you." : nil)
        case .stale(0): (nil, "BT's server isn't answering, so something may be waiting.")
        case .stale(let count): ("\(count)", "BT's server isn't answering, so there may be more.")
        case .loading: (nil, "Checking Inbox…")
        case .unavailable(let why), .denied(let why): (nil, why)
        }
    }
}
