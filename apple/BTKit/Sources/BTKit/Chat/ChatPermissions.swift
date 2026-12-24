import Foundation
import Observation

/// Which folder each chat works in, kept on this Mac, and what is waiting for the owner now.
@MainActor
@Observable
final class ChatPermissions {
    static let key = "chatFileAccess"
    static let limit = 200

    /// `ran` is what each provider's last turn had. ponytail: one per chat, so versions of a chat in different folders share it.
    private struct Kept: Codable { var access: FileAccess?, ran: [String: FileAccess] = [:], at = Date() }

    private var kept: [String: Kept]
    /// A new chat's pick, until the chat has an id.
    private var unsent: FileAccess?
    /// What the turn being sent has, until the server has taken it.
    @ObservationIgnored private var sending: (access: FileAccess?, provider: String, isNew: Bool)?
    /// The turn that is running and what it asks.
    private(set) var waiting: (sessionID: String, branchID: String, asks: [PermissionAsk])?
    @ObservationIgnored private let defaults: UserDefaults?
    let rules: CommandRules
    @ObservationIgnored var notifier: PermissionNotifier?

    init(defaults: UserDefaults?) {
        rules = CommandRules(defaults: defaults)
        self.defaults = defaults
        kept = defaults?.data(forKey: Self.key).flatMap { try? JSONDecoder().decode([String: Kept].self, from: $0) } ?? [:]
    }

    /// Nil when the chat has no folder.
    func access(in sessionID: String?) -> FileAccess? {
        guard let sessionID else { return unsent }
        return kept[sessionID]?.access
    }

    func set(_ access: FileAccess?, in sessionID: String?) {
        guard let sessionID else { return unsent = access }
        keep(Kept(access: access, ran: kept[sessionID]?.ran ?? [:]), in: sessionID)
    }

    /// Where a provider's own copy of the conversation is. Claude keeps it by folder.
    func ran(in sessionID: String, by provider: String) -> FileAccess? { kept[sessionID]?.ran[provider] }

    private func keep(_ entry: Kept, in sessionID: String) {
        var new = kept
        new[sessionID] = entry.access == nil && entry.ran.isEmpty ? nil : entry
        // A chat that drops out only has to be given its folder again.
        if new.count > Self.limit, let oldest = new.min(by: { $0.value.at < $1.value.at })?.key { new[oldest] = nil }
        kept = new
        defaults?.set(try? JSONEncoder().encode(new), forKey: Self.key)
    }

    /// The folders chats work in, with how many do.
    var folders: [(path: String, chats: Int)] {
        Dictionary(grouping: (kept.values.map(\.access) + [unsent]).compactMap { $0?.folder }, by: { $0 }).map { ($0.key, $0.value.count) }.sorted { $0.path < $1.path }
    }

    /// Takes a folder from every chat, with what is always allowed there.
    func removeFolder(_ path: String) {
        for (id, entry) in kept where entry.access?.folder == path { set(nil, in: id) }
        if unsent?.folder == path { unsent = nil }
        rules.removeAll(in: path)
    }

    func startNew() { unsent = nil }

    func send(_ access: FileAccess?, to provider: String, isNew: Bool) { sending = (access, provider, isNew) }

    /// `isOnScreen` when the new chat that was sent is still open, with whatever was picked since.
    func show(_ active: DirectTurnCoordinator.Active?, isOnScreen: Bool = false) {
        if let active, let sending {
            let picked = !sending.isNew ? access(in: active.sessionID) : isOnScreen ? unsent : sending.access
            var ran = kept[active.sessionID]?.ran ?? [:]
            ran[sending.provider] = sending.access
            keep(Kept(access: picked, ran: ran), in: active.sessionID)
            if sending.isNew, isOnScreen { unsent = nil }
            self.sending = nil
        }
        waiting = active.flatMap { $0.asks.isEmpty ? nil : ($0.sessionID, $0.branchID, $0.asks) }
        notifier?.update(waiting?.asks ?? [], in: waiting?.sessionID ?? "")
    }
}

extension ChatModel {
    /// The folder and mode of the chat on screen.
    var fileAccess: FileAccess? { permissions.access(in: selectedSessionID) }

    /// What the chat on screen waits for, oldest first.
    var asks: [PermissionAsk] {
        guard let waiting = permissions.waiting, isShown(waiting.sessionID, waiting.branchID) else { return [] }
        return waiting.asks
    }

    /// Another chat can't go on without the owner.
    var isWaitingElsewhere: Bool { permissions.waiting != nil && asks.isEmpty }

    /// Applies from the next message. Nil takes the folder away.
    func work(in folder: URL?, mode: PermissionMode = .readOnly) {
        permissions.set(folder.map { FileAccess(folder: $0.path, mode: mode) }, in: selectedSessionID)
    }

    /// Another folder starts in Read-only: git may not be able to undo edits there.
    func choose(_ folder: URL) {
        work(in: folder, mode: fileAccess.flatMap { $0.folder == folder.path ? $0.mode : nil } ?? .readOnly)
    }

    /// Why the words in the box can't answer what waits.
    var answerProblem: String? { draftFiles.isEmpty ? nil : "Files can't go with this answer. Remove them, or press Deny and send a new message." }

    /// `always` also saves the rule on the card, for the chat's folder.
    func answer(_ ask: PermissionAsk, allow: Bool, reason: String? = nil, always: Bool = false) async {
        guard permissions.waiting?.asks.contains(where: { $0.id == ask.id }) == true else { return }
        let always = always && allow && !ask.rule.isEmpty
        if always { permissions.rules.add(CommandRule(provider: ask.provider, folder: ask.project, rule: ask.rule)) }
        await direct?.answer(ask.id, allow: allow, reason: reason, always: always)
    }

    /// Words sent while something waits say no to it, and what to do instead.
    func replied(to ask: PermissionAsk) async {
        let words = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !words.isEmpty, answerProblem == nil else { return }
        draft = ""
        await answer(ask, allow: false, reason: words)
    }
}
