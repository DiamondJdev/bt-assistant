import Foundation
import Observation

/// One change the owner can approve or decline, as Firefly last shared it.
public struct InboxAction: Identifiable, Equatable, Sendable {
    public enum State: String, Sendable {
        case proposed, approved, running, uncertain, failed, succeeded, declined, superseded, cancelled
        /// From a server newer than this app. Shown, never decided.
        case unknown
    }

    public let id: String
    let pitchID: String
    let revision: Int
    let group: String
    let position: Int
    let summary: String
    let state: State
    /// Why it's in that state, written for the owner.
    let outcome: String?
    let createdAt: Double
    /// The job that asked for it.
    var jobID: String?
    /// All of what it would add, when the summary can't say that.
    var detail: String?
    /// When it last changed, so for one that succeeded, when it did.
    var updatedAt: Double = 0

    /// A failed action is known not to have happened, so the owner may ask for it again.
    var canApprove: Bool { state == .proposed || state == .failed }
    /// BT or the owner still has something to do about it.
    var isOpen: Bool { [.proposed, .approved, .running, .uncertain].contains(state) }
    var needsOwner: Bool { state == .proposed || state == .uncertain }
}

/// A conversation BT opened with a proposal. Its id is the conversation's.
public struct InboxPitch: Identifiable, Equatable, Sendable {
    struct Group: Equatable, Sendable {
        /// Empty when the pitch isn't grouped.
        let name: String
        let actions: [InboxAction]
    }

    public let id: String
    let title: String
    let text: String
    let provider: String
    let createdAt: Double
    let actions: [InboxAction]
    /// Messages after the proposal. The first one puts the conversation in Chat.
    let replies: Int

    /// What an action would add, unless the proposal above it ends with exactly that. A later version can be the first one cut short.
    func unread(_ action: InboxAction) -> String? { action.detail.flatMap { text.hasSuffix($0) ? nil : $0 } }

    var isFromAgent: Bool { provider != "bt" }
    var isResolved: Bool { !actions.contains(where: \.isOpen) }
    var needsOwner: Bool { actions.contains(where: \.needsOwner) }
    var groups: [Group] {
        actions.map(\.group).reduce(into: [String]()) { if !$0.contains($1) { $0.append($1) } }
            .map { name in Group(name: name, actions: actions.filter { $0.group == name }) }
    }
}

/// Inbox: pitches and jobs from the change feed, and what the owner decides about them. A decision goes out only
/// while the feed is up to date, and is never kept for later.
@MainActor
@Observable
public final class InboxModel {
    enum Filter: String, CaseIterable { case all = "All", pitches = "Pitches", approvals = "Approvals", resolved = "Resolved" }
    enum Decision: String { case approve, decline }
    /// `about` is the pitch, job or conversation it belongs to.
    struct Problem: Equatable { let about: String, text: String }
    private struct Sent {
        let requestID: String, about: String, server: URL?
        /// What to say if it turns out that it never arrived.
        let lost: String
        let done: ([String: JSONValue]) -> Void
    }

    static let neverArrived = "Your decision didn't reach BT, so nothing was decided. Choose again."
    static let neverRead = "BT hasn't read Inbox from its server yet."

    let direct: DirectTurnCoordinator
    /// Sent, with no receipt yet. Nothing else is sent until it's known what became of it.
    private var sent: Sent?
    /// The connection went before the receipt came.
    private(set) var isChecking = false
    var isSending: Bool { sent != nil }
    /// Why the last decision wasn't taken.
    private(set) var problem: Problem?
    /// Proposed actions the owner left out of the next approval.
    private var unticked: Set<String> = []
    @ObservationIgnored private var last: (cache: ChangeCache, pitches: [InboxPitch], jobs: [InboxJob])?

    public init(direct: DirectTurnCoordinator) {
        self.direct = direct
        direct.changes.onCurrent = { [weak self] in Task { await self?.checkSent() } }
    }

    // MARK: Reading

    /// Everything Firefly has said until now is here.
    var isCurrent: Bool { direct.changes.isCurrent }
    /// When Firefly last said anything. Older than the truth after a quiet spell, never newer.
    var lastHeard: Date? { direct.changes.cache.checkedAt }
    var hasBeenRead: Bool { !direct.changes.cache.epoch.isEmpty }
    var canDecide: Bool { isCurrent && sent == nil }

    /// Oldest first, like a conversation.
    var pitches: [InboxPitch] { read.pitches.filter { !direct.deletions.hides($0.id) } }

    /// The feed's pitches and jobs. Views ask for them many times in one pass, so they're worked out once per change.
    var read: (pitches: [InboxPitch], jobs: [InboxJob]) {
        let cache = direct.changes.cache
        if let last, last.cache == cache { return (last.pitches, last.jobs) }
        let entries = cache.entries.filter { !$0.deleted }
        let new = (Self.pitches(in: entries), Self.jobs(in: entries))
        last = (cache, new.0, new.1)
        return new
    }

    private static func pitches(in entries: [ChangeEntry]) -> [InboxPitch] {
        let actions = Dictionary(grouping: entries.filter { $0.kind == "action" }.compactMap(InboxAction.init), by: \.pitchID)
        let lengths = entries.filter { $0.kind == "branch" }.reduce(into: [String: Int]()) { $0[$1.id] = $1.revision }
        return entries.filter { $0.kind == "pitch" }
            .compactMap { InboxPitch($0, actions: actions[$0.id] ?? [], length: lengths["\($0.id)/\(DirectRequest.mainBranch)"] ?? 1) }
            .sorted { ($0.createdAt, $0.id) < ($1.createdAt, $1.id) }
    }

    /// Whether a request the server lists is one of Inbox's actions, so Chat needn't show it too.
    func holds(_ requestID: String) -> Bool {
        direct.changes.cache.entries.contains { $0.kind == "action" && $0.id == requestID }
    }

    /// How many pitches need the owner.
    var waiting: SourceState<Int> {
        guard hasBeenRead else { return .unavailable(Self.neverRead) }
        let count = pitches.count(where: \.needsOwner)
        return isCurrent ? .available(count) : .stale(count)
    }

    /// With the questions of the turn on this Mac, which Firefly doesn't know about.
    static func waiting(_ pitches: SourceState<Int>, asks: Int) -> SourceState<Int> {
        guard asks > 0 else { return pitches }
        if case .available(let count) = pitches { return .available(count + asks) }
        return .stale((pitches.value ?? 0) + asks)
    }

    func shown(_ filter: Filter, query: String) -> [InboxPitch] {
        pitches.filter { pitch in
            let matches = switch filter {
            case .all: true
            case .pitches: !pitch.isFromAgent
            case .approvals: pitch.isFromAgent
            case .resolved: pitch.isResolved
            }
            return matches && (query.isEmpty || ([pitch.title, pitch.text] + pitch.actions.map(\.summary))
                .contains { $0.localizedCaseInsensitiveContains(query) })
        }
    }

    // MARK: Deciding

    func isTicked(_ action: InboxAction) -> Bool { !unticked.contains(action.id) }

    func toggle(_ action: InboxAction) { unticked.formSymmetricDifference([action.id]) }

    /// The waiting actions that are ticked.
    func chosen(in pitch: InboxPitch) -> [InboxAction] { pitch.actions.filter { $0.state == .proposed && isTicked($0) } }

    static func command(_ requestID: String, _ decision: Decision, _ actions: [InboxAction]) -> DirectRequest {
        .command(requestID: requestID, name: "decide", args: [
            "decision": .string(decision.rawValue),
            "actions": .array(actions.map { ["action_id": .string($0.id), "revision": .number(Double($0.revision))] }),
        ])
    }

    /// Decides exactly these, at the revisions the owner saw. Firefly takes all of them or none.
    func decide(_ decision: Decision, _ actions: [InboxAction]) async {
        guard let pitchID = actions.first?.pitchID else { return }
        await send(about: pitchID, lost: Self.neverArrived) { Self.command($0, decision, actions) }
    }

    /// Sends one command and waits for its receipt. `done` gets the result once Firefly has it, however late that is known.
    /// Returns why it was refused.
    @discardableResult
    func send(about: String, lost: String, done: @escaping ([String: JSONValue]) -> Void = { _ in }, _ request: (String) -> DirectRequest) async -> DirectRefusal? {
        guard canDecide else { return nil }
        let sending = Sent(requestID: UUID().uuidString.lowercased(), about: about, server: direct.server, lost: lost, done: done)
        sent = sending
        problem = nil
        do {
            let reply = try await direct.request(request(sending.requestID))
            sent = nil
            done(Self.result(of: reply))
        } catch let refusal as DirectRefusal {
            settle(refusal.message)
            return refusal
        } catch {
            isChecking = sent != nil  // the next connection asks
        }
        return nil
    }

    private func checkSent() async {
        guard let sent else { return }
        // Another server can't say. If the owner goes back to that one, its feed shows what became of it.
        guard sent.server == direct.server else { return settle(nil) }
        do {
            let reply = try await direct.request(.commandStatus(requestID: sent.requestID))
            settle(nil)
            sent.done(Self.result(of: reply))
        } catch let refusal as DirectRefusal {
            settle(refusal.code == "not_found" ? sent.lost : refusal.message)
        } catch {}  // lost again: the connection after this one asks
    }

    private static func result(of reply: DirectReply) -> [String: JSONValue] {
        if case .commandReceipt(let receipt) = reply { receipt.result } else { [:] }
    }

    private func settle(_ trouble: String?) {
        problem = trouble.flatMap { text in sent.map { Problem(about: $0.about, text: text) } }
        sent = nil
        isChecking = false
    }
}

extension ChangeEntry {
    func string(_ key: String) -> String? {
        if case .object(let fields)? = state, case .string(let value)? = fields[key] { value } else { nil }
    }

    func number(_ key: String) -> Double? {
        if case .object(let fields)? = state, case .number(let value)? = fields[key] { value } else { nil }
    }
}

private extension InboxAction {
    init?(_ entry: ChangeEntry) {
        guard let pitchID = entry.string("pitch_id"), let summary = entry.string("summary"), let state = entry.string("state") else { return nil }
        self.init(
            id: entry.id, pitchID: pitchID, revision: entry.revision, group: entry.string("group") ?? "",
            position: entry.number("position").map { Int($0) } ?? 0, summary: summary, state: State(rawValue: state) ?? .unknown,
            outcome: entry.string("outcome"), createdAt: entry.number("created_at") ?? 0, jobID: entry.string("job_id"),
            detail: entry.string("detail"), updatedAt: entry.number("updated_at") ?? 0
        )
    }
}

private extension InboxPitch {
    init?(_ entry: ChangeEntry, actions: [InboxAction], length: Int) {
        guard let title = entry.string("title"), let provider = entry.string("provider") else { return nil }
        self.init(
            id: entry.id, title: title, text: entry.string("text") ?? "", provider: provider, createdAt: entry.number("created_at") ?? 0,
            // A proposal that replaced a stale one comes right after it.
            actions: actions.sorted { ($0.position, $0.createdAt, $0.id) < ($1.position, $1.createdAt, $1.id) }, replies: max(0, length - 1)
        )
    }
}

extension AppStore {
    /// Everything in Inbox that needs the owner.
    var inboxWaiting: SourceState<Int> {
        InboxModel.waiting(inbox?.waiting ?? .unavailable(InboxModel.neverRead), asks: chat?.permissions.waiting?.asks.count ?? 0)
    }
}
