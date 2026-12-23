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
        case .superseded: ("Held: something changed first", "clock.badge.exclamationmark", .warn)
        case .cancelled: ("Stopped before it ran", "xmark.octagon", .warn)
        case .unknown: ("This version of BT doesn't know this state", "questionmark.circle", .muted)
        }
    }

    /// A time shows above the first pitch and after half an hour without one.
    static func startsNewTime(at index: Int, in pitches: [InboxPitch]) -> Bool {
        index == 0 || pitches[index].createdAt - pitches[index - 1].createdAt >= 30 * 60
    }

    static func age(_ date: Date?, now: Date, calendar: Calendar) -> String {
        let read = date.map { "This is what it last said, \(ChatText.time($0, now: now, calendar: calendar))." } ?? "This may be out of date."
        return "BT's server isn't answering. \(read) You can decide when it's back."
    }

    /// Only a count Firefly stands behind now may say that nothing waits.
    static func home(_ waiting: SourceState<Int>) -> (number: String?, title: String, detail: String?) {
        switch waiting {
        case .available(0): (nil, "Inbox is clear", nil)
        case .available(let count): ("\(count)", "Waiting in Inbox", nil)
        case .stale(let count): ("\(count)", "Waiting in Inbox", "BT's server isn't answering, so there may be more.")
        case .loading: (nil, "Checking Inbox…", nil)
        case .unavailable(let why), .denied(let why): (nil, "Inbox unavailable", why)
        }
    }
}
