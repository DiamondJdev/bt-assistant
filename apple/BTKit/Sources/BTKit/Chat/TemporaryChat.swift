import Foundation
import Observation
import OSLog

/// One chat that lives only in this object. It goes straight to this Mac's runtime: no Firefly, no recovery record, no
/// tools, no context and no diagnostics. Closing it, or quitting BT, is the end of it.
@MainActor
@Observable
public final class TemporaryChat: PicksModel {
    private static let logger = Logger(subsystem: "BTKit", category: "Runtime")

    /// It exists until it's closed, also while another conversation is on screen.
    public private(set) var isOpen = false
    public private(set) var isShown = false
    private(set) var turns: [ChatTurn] = []
    var draft = ""
    /// The message being changed, and its new words.
    private(set) var editing: ChatTurn?
    var edited = ""
    /// Non-nil while a reply is on its way.
    private(set) var streamingText: String? {
        didSet { if (streamingText != nil) != isSending { isSending.toggle() } }
    }
    /// Apart from the text, so a view that reads only this isn't drawn again for every piece of the reply.
    private(set) var isSending = false
    private(set) var notice: String?
    private(set) var errorMessage: String?
    /// Measured with the model that said it. Another one starts without.
    private var reading: (choice: ModelChoice, use: ContextUse)?

    private var picked: ModelChoice?
    /// The turn whose words still count. Closing clears it, so a late one finds nothing to write to.
    @ObservationIgnored private var turnID: String?
    @ObservationIgnored private var stopRequested = false
    @ObservationIgnored private let runtime: any DirectRuntime
    /// Read for the models and who may answer, and never written to.
    @ObservationIgnored private let chat: ChatModel
    /// Where the runtime's turns keep their own folders. The same path as in bt/companion/temporary.py.
    @ObservationIgnored private let folder: URL

    public convenience init(runtime: any DirectRuntime, chat: ChatModel, profile: RuntimeProfile) {
        self.init(runtime: runtime, chat: chat, folder: URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("bt-temporary-\(profile.id)", isDirectory: true))
    }

    init(runtime: any DirectRuntime, chat: ChatModel, folder: URL) {
        self.runtime = runtime
        self.chat = chat
        self.folder = folder
        removeFiles()  // what a crash of both BT and its runtime left
    }

    public func open() {
        isOpen = true
        isShown = true
    }

    /// Only for when the owner goes to another chat. Anything else would put a saved chat's box under their typing.
    func hide() { isShown = false }

    /// Discards everything, a running reply included.
    func close() {
        if let turnID { Task { [runtime] in await runtime.interrupt(id: turnID) } }
        turnID = nil
        (isOpen, isShown) = (false, false)
        (turns, draft, streamingText, notice, errorMessage, picked, reading) = ([], "", nil, nil, nil, nil, nil)
        cancelEdit()
        MarkdownCache.clear()
    }

    // MARK: Who answers

    /// Why `provider` can't answer here. Nil when it can.
    func problem(of provider: String) -> String? {
        switch chat.runtimes[provider] {
        case nil, .loading?: return "Checking \(BTLive.providerName(provider) ?? provider)…"
        case .unavailable(let why)?, .denied(let why)?: return why
        case .available(let report)?, .stale(let report)?:
            if let problem = report.temporaryProblem { return problem }
            if report.status.status == "error" { return report.status.message ?? "\(BTLive.providerName(provider) ?? provider) isn't ready on this Mac." }
            if case .unavailable(let why) = chat.models(of: provider) { return why }
            return nil
        }
    }

    /// Why nobody can answer. Nil when someone can.
    var problem: String? {
        guard choice == nil else { return nil }
        let reasons = ChatModel.directProviders.compactMap(problem(of:))
        return reasons.isEmpty ? "No models are available right now." : reasons.joined(separator: " ")
    }

    /// The pick made here, else the regular chat's, else the first provider that may answer.
    var choice: ModelChoice? {
        if let kept = [picked, chat.choice].compactMap({ $0 }).first(where: { problem(of: $0.provider) == nil }) { return kept }
        return ChatModel.directProviders.filter { problem(of: $0) == nil }.lazy.compactMap { provider in
            self.chat.models(of: provider).value?.first(where: \.isDefault).map { ModelChoice(provider: provider, model: $0.id) }
        }.first
    }

    var answering: String { choice?.provider ?? "claude" }

    var contextUse: ContextUse? {
        guard let reading, reading.choice.provider == choice?.provider, reading.choice.model == choice?.model else { return nil }
        return reading.use
    }

    func pick(_ choice: ModelChoice) { picked = choice }

    func pick(model id: String, of provider: String) { picked = chat.chosen(id, of: provider, effort: choice?.effort) }

    // MARK: Turns

    private var canSend: Bool { isOpen && !isSending && choice != nil }
    /// Whether the buttons under a message work.
    var canAct: Bool { canSend && editing == nil }

    func send() async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard canSend, !text.isEmpty else { return }
        draft = ""
        if await !answer(text) { draft = draft.isEmpty ? text : "\(text)\n\(draft)" }
    }

    func edit(_ turn: ChatTurn) { (editing, edited) = (turn, turn.text) }

    func cancelEdit() { (editing, edited) = (nil, "") }

    var canSendEdit: Bool { canSend && editing.map { ChatText.isChanged(edited, from: $0.text) } == true }

    /// The changed message takes the old one's place, and everything after that is gone.
    func sendEdit() async {
        guard canSendEdit, let turn = editing else { return }
        let text = edited.trimmingCharacters(in: .whitespacesAndNewlines)
        cancelEdit()
        guard await !replace(turn, with: text) else { return }
        (editing, edited) = (turn, text)
    }

    /// Sends a message again as it was, for another reply. `turn` is the message or its reply.
    /// Not during an edit, which has nowhere to be once its message is gone.
    func askAgain(_ turn: ChatTurn) async {
        guard canAct, let question = ChatText.question(for: turn, in: turns) else { return }
        _ = await replace(question, with: question.text)
    }

    /// False when that failed, and the old messages are back.
    private func replace(_ turn: ChatTurn, with text: String) async -> Bool {
        guard let index = turns.firstIndex(where: { $0.id == turn.id }) else { return false }
        let (rest, before) = (turns[index...], reading)
        reading = nil  // it counted the messages that go now
        turns.removeSubrange(index...)
        guard await !answer(text) else { return true }
        turns += rest
        reading = before
        return false
    }

    /// False when it failed, and the message isn't in the chat.
    private func answer(_ text: String) async -> Bool {
        guard let choice else { return false }
        let id = UUID().uuidString
        (turnID, picked, stopRequested) = (id, choice, false)
        (notice, errorMessage, streamingText) = (nil, nil, "")
        turns.append(turn("user", text))
        let end = await run(id, choice)
        guard turnID == id else { return true }  // closed meanwhile
        turnID = nil
        streamingText = nil
        switch end.status {
        case "completed":
            turns.append(turn("bt", end.text))
            reading = end.context.map { (choice, $0) } ?? reading
        case "interrupted": notice = "You stopped this reply."
        default:
            errorMessage = BTLive.directFailure(end, provider: choice.provider, now: Date(), calendar: .current)
            turns.removeLast()
            Task { [chat] in await chat.loadLocalProviders() }  // the CLI may have been updated or signed out
            return false
        }
        return true
    }

    func stop() async {
        stopRequested = true
        if let turnID { await runtime.interrupt(id: turnID) }
    }

    private func turn(_ role: String, _ text: String) -> ChatTurn {
        ChatTurn(id: UUID().uuidString, ts: Date().timeIntervalSince1970, role: role, text: text, compute: nil)
    }

    private func run(_ id: String, _ choice: ModelChoice) async -> DirectTurnCoordinator.Outcome {
        var body: [String: JSONValue] = [
            "temporary": true, "provider": .string(choice.provider), "model": .string(choice.model), "session_id": "temporary",
            "history": .array(turns.map { ["role": .string($0.role), "text": .string($0.text)] }),
            "revision": .number(Double(turns.count)), "seen_revision": 0, "resume_ref": .null, "tools": [],
        ]
        body["effort"] = choice.effort.map(JSONValue.string)
        do {
            let frames = try await runtime.run(id: id, body: body)
            // An interrupt sent before the turn existed did nothing.
            if stopRequested || turnID != id { await runtime.interrupt(id: id) }
            for try await frame in frames {
                if frame.type == .delta, case .string(let chunk)? = frame.body["text"], turnID == id { streamingText? += chunk }
                if frame.type == .ended { return outcome(frame.body) }
            }
        } catch {
            // The runtime and its CLIs are gone, and couldn't clean up after themselves.
            removeFiles()
        }
        return outcome(["status": .string(stopRequested ? "interrupted" : "failed"), "code": "crashed"])
    }

    private func outcome(_ body: [String: JSONValue]) -> DirectTurnCoordinator.Outcome {
        func string(_ key: String) -> String? { if case .string(let value)? = body[key] { value } else { nil } }
        var resetAt: Date?
        if case .number(let seconds)? = body["reset_at"] { resetAt = Date(timeIntervalSince1970: seconds) }
        return .init(
            sessionID: "", branchID: "", status: string("status") ?? "failed", text: string("text") ?? "", code: string("code"),
            message: string("message"), resetAt: resetAt, revision: nil, context: ContextUse(body["context"])
        )
    }

    private func removeFiles() {
        guard FileManager.default.fileExists(atPath: folder.path) else { return }
        do {
            try FileManager.default.removeItem(at: folder)
        } catch {
            // The next launch tries again. They hold no messages, only what the CLI writes about itself.
            Self.logger.error("temporary files not removed code=\((error as NSError).code)")
        }
    }
}
