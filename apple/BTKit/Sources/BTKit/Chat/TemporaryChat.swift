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
    /// Non-nil while a reply is on its way.
    private(set) var streamingText: String?
    private(set) var notice: String?
    private(set) var errorMessage: String?
    var isSending: Bool { streamingText != nil }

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
        (turns, draft, streamingText, notice, errorMessage, picked) = ([], "", nil, nil, nil, nil)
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

    func pick(_ choice: ModelChoice) { picked = choice }

    func pick(model id: String, of provider: String) { picked = chat.chosen(id, of: provider, effort: choice?.effort) }

    // MARK: Turns

    func send() async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard isOpen, !text.isEmpty, !isSending, let choice else { return }
        let id = UUID().uuidString
        (turnID, picked, draft, stopRequested) = (id, choice, "", false)
        (notice, errorMessage, streamingText) = (nil, nil, "")
        turns.append(turn("user", text))
        let end = await run(id, choice)
        guard turnID == id else { return }  // closed meanwhile
        turnID = nil
        streamingText = nil
        switch end.status {
        case "completed": turns.append(turn("bt", end.text))
        case "interrupted": notice = "You stopped this reply."
        default:
            errorMessage = BTLive.directFailure(end, provider: choice.provider, now: Date(), calendar: .current)
            turns.removeLast()
            draft = draft.isEmpty ? text : "\(text)\n\(draft)"
            Task { [chat] in await chat.loadLocalProviders() }  // the CLI may have been updated or signed out
        }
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
            message: string("message"), resetAt: resetAt, revision: nil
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
