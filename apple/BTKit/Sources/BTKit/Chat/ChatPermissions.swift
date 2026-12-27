import Foundation
import Observation

/// Which folder each chat works in, kept on this Mac, and what is waiting for the owner now.
@MainActor
@Observable
final class ChatPermissions {
    static let key = "chatFileAccess"
    static let bypassKey = "bypassConfirmedFolders"
    static let limit = 200

    /// `ran` is what each provider's last turn had. ponytail: one per chat, so versions of a chat in different folders share it.
    private struct Kept: Codable { var access: FileAccess?, ran: [String: FileAccess] = [:], at = Date() }

    private var kept: [String: Kept]
    /// A new chat's pick, until the chat has an id.
    private var unsent: FileAccess?
    /// What each turn being sent has, by request, until the server has taken it.
    @ObservationIgnored private var sending: [String: (access: FileAccess?, provider: String, isNew: Bool)] = [:]
    /// What a running turn asks.
    struct Waiting: Equatable { let requestID: String, sessionID: String, branchID: String, asks: [PermissionAsk] }
    /// The turns that can't go on without the owner, the one that asked first in front.
    private(set) var waiting: [Waiting] = []
    var asks: [PermissionAsk] { waiting.flatMap(\.asks) }
    /// The chat a question comes from.
    func session(asking id: String) -> String? { waiting.first { $0.asks.contains { $0.id == id } }?.sessionID }
    @ObservationIgnored private let defaults: UserDefaults?
    let rules: CommandRules
    /// Folders the owner has agreed to use Bypass permissions in.
    private(set) var bypassFolders: Set<String> { didSet { defaults?.set(bypassFolders.sorted(), forKey: Self.bypassKey) } }
    @ObservationIgnored var notifier: PermissionNotifier?

    init(defaults: UserDefaults?) {
        rules = CommandRules(defaults: defaults)
        bypassFolders = Set(defaults?.stringArray(forKey: Self.bypassKey) ?? [])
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

    /// After the chat was deleted.
    func forget(_ sessionID: String) { keep(Kept(), in: sessionID) }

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

    /// The folders chats work in, with how many do, and those that only have an agreement to take back.
    var folders: [(path: String, chats: Int)] {
        let inUse = Dictionary(grouping: (kept.values.map(\.access) + [unsent]).compactMap { $0?.folder }, by: { $0 }).mapValues(\.count)
        return Set(inUse.keys).union(bypassFolders).sorted().map { ($0, inUse[$0] ?? 0) }
    }

    /// Takes a folder from every chat, with what is always allowed there.
    func removeFolder(_ path: String) {
        for (id, entry) in kept where entry.access?.folder == path { set(nil, in: id) }
        if unsent?.folder == path { unsent = nil }
        rules.removeAll(in: path)
        bypassFolders.remove(path)
    }

    func agreeToBypass(in folder: String) { bypassFolders.insert(folder) }

    func startNew() { unsent = nil }

    func send(_ access: FileAccess?, to provider: String, isNew: Bool, for requestID: String) { sending[requestID] = (access, provider, isNew) }

    /// `isOnScreen` when the new chat that was sent is still open, with whatever was picked since.
    func show(_ active: DirectTurnCoordinator.Active, isOnScreen: Bool = false) {
        if let sending = sending.removeValue(forKey: active.requestID) {
            let picked = !sending.isNew ? access(in: active.sessionID) : isOnScreen ? unsent : sending.access
            var ran = kept[active.sessionID]?.ran ?? [:]
            ran[sending.provider] = sending.access
            keep(Kept(access: picked, ran: ran), in: active.sessionID)
            if sending.isNew, isOnScreen { unsent = nil }
        }
        // Called for every piece of a reply, and many views read `waiting`.
        let new = Waiting(requestID: active.requestID, sessionID: active.sessionID, branchID: active.branchID, asks: active.asks)
        let place = waiting.firstIndex { $0.requestID == new.requestID }
        if let place, waiting[place] == new { return }
        if let place {
            waiting = waiting.enumerated().compactMap { $0.offset != place ? $0.element : new.asks.isEmpty ? nil : new }
        } else {
            guard !new.asks.isEmpty else { return }
            waiting += [new]
        }
        notifier?.update(new.asks, in: new.sessionID)
    }

    /// The turn is over, so nothing waits for an answer.
    func end(_ requestID: String) {
        sending[requestID] = nil
        guard let ended = waiting.first(where: { $0.requestID == requestID }) else { return }
        waiting = waiting.filter { $0 != ended }
        notifier?.update([], in: ended.sessionID)
    }
}

extension ChatModel {
    /// The folder and mode of the chat on screen.
    var fileAccess: FileAccess? { permissions.access(in: selectedSessionID) }

    /// What the chat on screen waits for, oldest first.
    var asks: [PermissionAsk] { permissions.waiting.filter { isShown($0.sessionID, $0.branchID) }.flatMap(\.asks) }

    /// Applies from the next message. Nil takes the folder away.
    func work(in folder: URL?, mode: PermissionMode = .readOnly) {
        permissions.set(folder.map { FileAccess(folder: $0.path, mode: mode) }, in: selectedSessionID)
    }

    /// Another folder starts in Read-only: git may not be able to undo edits there.
    func choose(_ folder: URL) {
        work(in: folder, mode: fileAccess.flatMap { $0.folder == folder.path ? $0.mode : nil } ?? .readOnly)
    }

    /// Why the model on screen can't run a mode. Nil when it can, or nobody said it can't.
    func problem(with mode: PermissionMode) -> String? {
        problem(with: mode, for: choice)
    }

    private func problem(with mode: PermissionMode, for choice: ModelChoice?) -> String? {
        guard mode == .auto, let model = model(for: choice), model.auto == false else { return nil }
        return "\(model.name) can't run Auto."
    }

    /// False, with nothing changed, when the owner has to agree to it for this folder first.
    func turnOn(_ mode: PermissionMode) -> Bool {
        guard let access = fileAccess, problem(with: mode) == nil else { return true }
        if mode == .bypass, !permissions.bypassFolders.contains(access.folder) { return false }
        work(in: URL(fileURLWithPath: access.folder), mode: mode)
        return true
    }

    func agreeToBypass() {
        guard let access = fileAccess else { return }
        permissions.agreeToBypass(in: access.folder)
        _ = turnOn(.bypass)
    }

    /// Back to Read-only when the model on screen can't run the chat's mode.
    func dropModeModelCannotRun() { dropModeModelCannotRun(choice, in: selectedSessionID) }

    func dropModeModelCannotRun(_ choice: ModelChoice?, in sessionID: String?) {
        guard let access = permissions.access(in: sessionID), let problem = problem(with: access.mode, for: choice) else { return }
        permissions.set(FileAccess(folder: access.folder, mode: .readOnly), in: sessionID)
        if sessionID == selectedSessionID { notice = "\(problem) This chat is in Read-only from your next message." }
    }

    /// Why the words in the box can't answer what waits.
    var answerProblem: String? { draftFiles.isEmpty ? nil : "Files can't go with this answer. Remove them, or press Deny and send a new message." }

    /// `always` also saves the rule on the card, for the chat's folder.
    func answer(_ ask: PermissionAsk, allow: Bool, reason: String? = nil, always: Bool = false) async {
        guard permissions.session(asking: ask.id) != nil else { return }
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
