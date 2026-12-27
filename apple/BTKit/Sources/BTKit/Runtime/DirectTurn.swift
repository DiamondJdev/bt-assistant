import Foundation

/// One message, from Send to Firefly's receipt: its record and what it shows. `DirectTurnCoordinator` moves it along.
@MainActor
final class DirectTurn {
    enum Phase: Equatable {
        /// `send` is still working on it, so nothing else may settle it.
        case sending
        /// The same, with a model started that can be stopped.
        case running(turnID: String)
        /// It ended, or was left over, and Firefly hasn't acknowledged that.
        case unsaved
        /// Firefly won't take it. Its conversation waits for the owner.
        case blocked(String)
        /// It can't be read, or isn't this app's or this server's to settle. Nothing waits for it.
        case stray(String)
    }

    let requestID: String
    private let sentTo: String
    var phase = Phase.sending
    /// Newer than the file only when the file couldn't be written.
    var record: PendingTurn?
    private(set) var active: DirectTurnCoordinator.Active?
    var cancelRequested = false
    /// True while `send` waits to hear whether its own reply was saved.
    var isDelivering = false
    var settling: Task<DirectReceipt?, any Error>?
    var onActivity: ((DirectTurnCoordinator.Active) -> Void)?

    init(requestID: String, sessionID: String) {
        (self.requestID, sentTo) = (requestID, sessionID)
    }

    /// One that an earlier launch left.
    convenience init(left: PendingTurnStore.Left) {
        self.init(requestID: left.requestID, sessionID: "")
        record = left.record
        phase = left.record == nil ? .stray("BT can't read a reply it still had to save.") : .unsaved
    }

    /// Empty for a new conversation, until Firefly has named it.
    var sessionID: String { record?.reserved?.sessionID ?? record?.sessionID ?? sentTo }

    var isRunning: Bool {
        switch phase {
        case .sending, .running: true
        case .unsaved, .blocked, .stray: false
        }
    }
    var isLeftOver: Bool { !isRunning }
    var isStray: Bool { if case .stray = phase { true } else { false } }

    var problem: DirectTurnCoordinator.Problem? {
        switch phase {
        case .sending, .running, .unsaved: nil
        case .blocked(let reason): .init(requestID: requestID, sessionID: sessionID.isEmpty ? nil : sessionID, reason: reason)
        case .stray(let reason): .init(requestID: requestID, sessionID: nil, reason: reason)
        }
    }

    func show(_ new: DirectTurnCoordinator.Active) {
        active = new
        onActivity?(new)
    }

    func settle(_ callID: String, worked: Bool) {
        guard var shown = active else { return }
        shown.steps = shown.steps.settling(callID, worked: worked)
        if shown != active { show(shown) }
    }

    /// The model is done: takes back what it still asked and returns what it did.
    func stop() -> [ActivityStep] {
        if var ended = active, !ended.asks.isEmpty {
            ended.asks = []
            show(ended)
        }
        defer { active = nil }
        return active?.steps ?? []
    }
}

// MARK: Running

extension DirectTurn {
    struct End {
        var status: String
        var text = ""
        var nativeRef: String?
        var code: String?
        var message: String?
        var resetAt: Date?
        var context: ContextUse?
    }

    /// Starts the model and follows it to its end.
    func play(
        _ turnID: String, _ body: [String: JSONValue], provider: String, access: FileAccess?, on runtime: any DirectRuntime, tools dispatcher: LocalToolDispatcher
    ) async -> End {
        defer { phase = .sending }
        do {
            let frames = try await runtime.run(id: turnID, body: body)
            phase = .running(turnID: turnID)
            if cancelRequested { await interrupt(turnID, on: runtime, tools: dispatcher) }
            for try await frame in frames {
                switch frame.type {
                case .delta:
                    guard case .string(let chunk)? = frame.body["text"], var shown = active else { continue }
                    shown.text += chunk
                    show(shown)
                case .activity:
                    guard var shown = active else { continue }
                    shown.steps = shown.steps.adding(frame.body)
                    show(shown)
                case .toolRequest:
                    if case .string(let name)? = frame.body["name"], var shown = active {
                        shown.steps.append(.tool(id: frame.id, name: name, worked: nil))
                        show(shown)
                    }
                    // Beside the loop, so a slow tool can't hold up the text or the end.
                    Task { await answer(frame, turnID: turnID, on: runtime, tools: dispatcher) }
                case .permissionRequest:
                    guard !cancelRequested, var shown = active, let ask = PermissionAsk(frame, provider: provider, access: access) else {
                        await runtime.answerPermission(id: frame.id, allow: false, reason: nil, always: false)
                        continue
                    }
                    shown.asks.append(ask)
                    show(shown)
                case .ended:
                    return end(frame.body)
                default:
                    return End(status: "failed", text: active?.text ?? "", code: "crashed")
                }
            }
        } catch {}
        // The runtime stopped without an end. What it had said is kept.
        return End(status: cancelRequested ? "interrupted" : "failed", text: active?.text ?? "", code: "crashed")
    }

    private func end(_ body: [String: JSONValue]) -> End {
        func string(_ key: String) -> String? { if case .string(let value)? = body[key] { value } else { nil } }
        var end = End(
            status: string("status") ?? "failed", text: string("text") ?? active?.text ?? "", nativeRef: string("native_ref"),
            code: string("code"), message: string("message"), context: ContextUse(body["context"])
        )
        if case .number(let seconds)? = body["reset_at"] { end.resetAt = Date(timeIntervalSince1970: seconds) }
        return end
    }

    private func answer(_ frame: RuntimeFrame, turnID: String, on runtime: any DirectRuntime, tools dispatcher: LocalToolDispatcher) async {
        guard case .string(let name)? = frame.body["name"] else { return }
        do {
            let arguments = try JSONEncoder().encode(frame.body["arguments"] ?? [:])
            let content = try await dispatcher.call(turnID: turnID, callID: frame.id, name: name, arguments: arguments)
            settle(frame.id, worked: true)
            await runtime.answerTool(id: frame.id, ok: true, content: content)
        } catch {
            settle(frame.id, worked: false)
            await runtime.answerTool(id: frame.id, ok: false, content: error.localizedDescription)
        }
    }

    /// The owner's answer. Only the first one counts, and only while the turn waits for it.
    func answer(_ askID: String, allow: Bool, reason: String?, always: Bool, on runtime: any DirectRuntime) async {
        guard var shown = active, let ask = shown.asks.first(where: { $0.id == askID }) else { return }
        shown.asks.removeAll { $0.id == askID }
        shown.steps.append(allow ? .file(id: ask.call, kind: ask.kind, worked: nil) : .refused(kind: ask.kind))
        show(shown)
        await runtime.answerPermission(id: askID, allow: allow, reason: reason, always: always)
    }

    func cancel(on runtime: any DirectRuntime, tools dispatcher: LocalToolDispatcher) async {
        guard isRunning, !cancelRequested else { return }
        cancelRequested = true
        if case .running(let turnID) = phase { await interrupt(turnID, on: runtime, tools: dispatcher) }
    }

    private func interrupt(_ turnID: String, on runtime: any DirectRuntime, tools dispatcher: LocalToolDispatcher) async {
        // First, so a tool call already on its way finds the turn over.
        dispatcher.end(turnID: turnID)
        for ask in active?.asks ?? [] { await answer(ask.id, allow: false, reason: nil, always: false, on: runtime) }
        await runtime.interrupt(id: turnID)
    }
}
