import Foundation

/// Work the owner handed to Firefly, as Firefly last shared it.
struct InboxJob: Identifiable, Equatable, Sendable {
    enum State: String, Sendable {
        case queued, running, paused, settling, completed, failed, cancelled
        case needsReview = "needs_review"
        /// From a server newer than this app.
        case unknown
    }

    let id: String
    let revision: Int
    let sessionID: String
    let branchID: String
    let instruction: String
    let state: State
    /// Why it's paused or needs review, written for the owner.
    let reason: String?
    let isStopping: Bool
    /// Its answer's place in the conversation. Nil until it's there.
    let resultTurnID: String?
    let steps: Int
    let lastTool: String?
    let createdAt: Double
    /// When it last changed, so for one that's over, when it ended.
    var updatedAt: Double = 0

    var isOver: Bool { [.completed, .failed, .cancelled].contains(state) }
    /// A stopped job whose change nobody can confirm still needs the owner to end it.
    var canCancel: Bool { !isOver && (!isStopping || state == .needsReview) }
}

/// Jobs come from the same feed as pitches, and their commands follow the same rules as decisions.
extension InboxModel {
    static let notDelegated = "That didn't reach Firefly, so nothing was started. Try again."
    static let notCancelled = "That didn't reach Firefly, so the job wasn't cancelled. Try again."
    /// How often a cancellation follows a job that keeps moving.
    private static let cancelTries = 4

    /// Oldest first.
    var jobs: [InboxJob] { read.jobs.filter { !direct.deletions.hides($0.sessionID) } }

    /// BT's own work in Inbox's conversation, such as scheduled checks. No chat shows it, and the owner didn't hand it over.
    private static let inboxSession = "inbox"

    static func jobs(in entries: [ChangeEntry]) -> [InboxJob] {
        entries.filter { $0.kind == "job" }.compactMap(InboxJob.init).filter { $0.sessionID != inboxSession }.sorted { ($0.createdAt, $0.id) < ($1.createdAt, $1.id) }
    }

    /// The pitches a job is waiting on.
    func questions(of job: InboxJob) -> [InboxPitch] {
        pitches.filter { pitch in !pitch.isResolved && pitch.actions.contains { $0.jobID == job.id } }
    }

    /// Jobs that can't go on, apart from those whose question is in Inbox already.
    func blockedJobs(query: String = "") -> [InboxJob] {
        jobs.filter { job in
            (job.state == .needsReview || job.state == .paused && questions(of: job).isEmpty)
                && (query.isEmpty || job.instruction.localizedCaseInsensitiveContains(query))
        }
    }

    /// Hands `instruction` to Firefly, which can read the conversation up to `turnID`. An empty `sessionID` opens a new
    /// conversation with it. `done` gets the conversation's id once Firefly has the job.
    func delegate(
        _ instruction: String, sessionID: String, branchID: String, turnID: String, provider: String, done: @escaping (String?) -> Void
    ) async {
        await send(about: sessionID, lost: Self.notDelegated, done: { result in
            if case .string(let id)? = result["session_id"] { done(id) } else { done(nil) }
        }) {
            Self.delegation($0, instruction, sessionID: sessionID, branchID: branchID, turnID: turnID, provider: provider)
        }
    }

    static func delegation(
        _ requestID: String, _ instruction: String, sessionID: String, branchID: String, turnID: String, provider: String
    ) -> DirectRequest {
        .command(requestID: requestID, name: "delegate", args: [
            "session_id": .string(sessionID), "branch_id": .string(branchID), "turn_id": .string(turnID),
            "instruction": .string(instruction), "provider": .string(provider),
        ])
    }

    static func cancellation(_ requestID: String, _ jobID: String, revision: Int) -> DirectRequest {
        .command(requestID: requestID, name: "cancel_job", args: ["job_id": .string(jobID), "revision": .number(Double(revision))])
    }

    /// Every step a job takes is a new revision, and none of them changes that the owner wants it stopped.
    func cancel(_ job: InboxJob) async {
        var revision = job.revision
        for _ in 0..<Self.cancelTries {
            let refusal = await send(about: job.id, lost: Self.notCancelled) { Self.cancellation($0, job.id, revision: revision) }
            guard let refusal, refusal.code == "conflict", let current = refusal.revision else { return }
            revision = current
        }
    }
}

extension InboxJob {
    init?(_ entry: ChangeEntry) {
        guard let sessionID = entry.string("session_id"), let branchID = entry.string("branch_id"),
              let instruction = entry.string("instruction"), let state = entry.string("state") else { return nil }
        self.init(
            id: entry.id, revision: entry.revision, sessionID: sessionID, branchID: branchID, instruction: instruction,
            state: State(rawValue: state) ?? .unknown, reason: entry.string("reason"), isStopping: entry.number("cancel_requested") == 1,
            resultTurnID: entry.string("result_turn_id"), steps: Int(entry.number("steps") ?? 0), lastTool: entry.string("last_tool"),
            createdAt: entry.number("created_at") ?? 0, updatedAt: entry.number("updated_at") ?? 0
        )
    }
}

extension InboxText {
    static func status(_ job: InboxJob) -> (label: String, icon: String, hue: Mac11.Hue) {
        if job.isStopping, !job.isOver, job.state != .needsReview { return ("Stopping…", "stop.circle", .muted) }
        return switch job.state {
        case .queued: ("Waiting to start", "clock", .muted)
        case .running: (progress(job), "clock.arrow.circlepath", .muted)
        case .paused: (job.reason ?? "Paused", "pause.circle", .warn)
        case .settling: ("Saving what it did…", "clock.arrow.circlepath", .muted)
        case .needsReview: (job.reason ?? "Needs your review", "questionmark.circle", .warn)
        case .completed: ("Finished. Its answer comes after the reply that is still open.", "checkmark.circle", .ok)
        case .failed: ("Failed", "exclamationmark.triangle", .warn)
        case .cancelled: ("Cancelled", "xmark.circle", .muted)
        case .unknown: ("This version of BT doesn't know this state", "questionmark.circle", .muted)
        }
    }

    private static func progress(_ job: InboxJob) -> String {
        guard let tool = job.lastTool else { return "Working" }
        return "Working · \(ChatText.activity(tool)) · \(job.steps == 1 ? "1 step" : "\(job.steps) steps")"
    }

    static func jobAge(_ date: Date?, now: Date, calendar: Calendar) -> String {
        let read = date.map { "This is what it last said, \(ChatText.time($0, now: now, calendar: calendar))." } ?? "This may be out of date."
        return "Firefly isn't answering. \(read)"
    }
}
