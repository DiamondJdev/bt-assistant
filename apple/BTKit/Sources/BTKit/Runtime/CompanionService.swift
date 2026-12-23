#if os(macOS)
import Foundation

/// Questions to this Mac's own runtime and their answers, matched by id. Starts the runtime when it's first needed.
public actor CompanionService: CodexSignInAPI, DirectRuntime {
    public struct Failure: LocalizedError, Equatable {
        public let code: String

        public var errorDescription: String? {
            switch code {
            case "notPackaged": "This build has no local runtime. Run `make companion`, then build again."
            case "unavailable": "Could not reach the CLI on this Mac. Check that it's installed."
            default: "BT's local runtime didn't answer. Try again."
            }
        }
    }

    private let process: CompanionProcess
    private let profile: RuntimeProfile
    private var starting: Task<Void, Error>?
    private var waiting: [String: CheckedContinuation<RuntimeFrame, Error>] = [:]
    /// Turns that haven't ended, by the id they were started with.
    private var turns: [String: AsyncThrowingStream<RuntimeFrame, Error>.Continuation] = [:]

    public init(process: CompanionProcess = CompanionProcess(launcher: CompanionProcess.bundledLauncher), profile: RuntimeProfile) {
        self.process = process
        self.profile = profile
    }

    public func providers() async throws -> [ProviderStatus] {
        [try await status(of: "codex")]
    }

    public func status(of provider: String) async throws -> ProviderStatus {
        let body = try await request(.status, ["provider": .string(provider)])
        return try decode(body["provider"] ?? .null)
    }

    public func report(on provider: String, refresh: Bool) async throws -> RuntimeReport {
        let body = try await request(.status, ["provider": .string(provider), "refresh": .bool(refresh)])
        let known: ProviderCapabilities? = try decode(body["capabilities"] ?? .null)
        var report = RuntimeReport(status: try decode(body["provider"] ?? .null), models: known?.models, capabilities: known)
        if case .object(let temporary)? = body["temporary"] {
            switch temporary["problem"] {
            case .null?: report.temporaryProblem = nil
            case .string(let why)?: report.temporaryProblem = why
            default: break
            }
        }
        return report
    }

    public func fit(_ body: [String: JSONValue]) async throws -> RuntimeFit {
        try decode(.object(try await request(.fit, body)))
    }

    /// The turn's frames, tool calls included. Ends after `ended`, and throws if the runtime stops first.
    public func run(id: String, body: [String: JSONValue]) async throws -> AsyncThrowingStream<RuntimeFrame, Error> {
        try await start()
        let (stream, continuation) = AsyncThrowingStream<RuntimeFrame, Error>.makeStream()
        turns[id] = continuation
        do {
            try await process.send(RuntimeFrame(.start, id: id, body: body))
        } catch {
            turns[id] = nil
            throw Failure(code: "stopped")
        }
        return stream
    }

    public func interrupt(id: String) async {
        // If the runtime is gone, so is the turn, and its stream says so.
        try? await process.send(RuntimeFrame(.interrupt, id: id))
    }

    public func answerTool(id: String, ok: Bool, content: String) async {
        try? await process.send(RuntimeFrame(.toolResult, id: id, body: ["ok": .bool(ok), "content": .string(content)]))
    }

    public func startCodexLogin() async throws -> CodexLogin { try await login("start") }
    public func codexLogin() async throws -> CodexLogin { try await login("poll") }
    public func cancelCodexLogin() async throws -> CodexLogin { try await login("cancel") }

    public func stop() async {
        await process.stop()
    }

    private func login(_ action: String) async throws -> CodexLogin {
        try decode(.object(try await request(.auth, ["provider": "codex", "action": .string(action)])))
    }

    private func decode<Value: Decodable>(_ json: JSONValue) throws -> Value {
        try ChatJSON.decoder.decode(Value.self, from: JSONEncoder().encode(json))
    }

    private func request(_ kind: RuntimeFrame.Kind, _ body: [String: JSONValue]) async throws -> [String: JSONValue] {
        try await start()
        let id = UUID().uuidString
        let answer = try await withCheckedThrowingContinuation { continuation in
            waiting[id] = continuation
            Task {
                do { try await process.send(RuntimeFrame(kind, id: id, body: body)) } catch { finish(id, .failure(Failure(code: "stopped"))) }
            }
        }
        guard answer.type != .error else {
            guard case .string(let code)? = answer.body["code"] else { throw Failure(code: "failed") }
            throw Failure(code: code)
        }
        return answer.body
    }

    /// Callers that arrive together share one start.
    private func start() async throws {
        if starting == nil {
            starting = Task {
                do {
                    try await process.start(profile: profile)
                } catch CompanionProcess.Failure.notPackaged {
                    throw Failure(code: "notPackaged")
                } catch {
                    throw Failure(code: "stopped")  // `CompanionProcess` logged why
                }
                let events = await process.events
                Task { await read(events) }
            }
        }
        do {
            try await starting?.value
        } catch {
            starting = nil
            throw error
        }
    }

    private func read(_ events: AsyncThrowingStream<RuntimeFrame, Error>) async {
        do {
            for try await frame in events { route(frame) }
        } catch {
            // `CompanionProcess` logged why. Everyone still waiting is told below.
        }
        starting = nil
        for id in Array(waiting.keys) { finish(id, .failure(Failure(code: "stopped"))) }
        for turn in turns.values { turn.finish(throwing: Failure(code: "stopped")) }
        turns = [:]
    }

    private func route(_ frame: RuntimeFrame) {
        if frame.type == .toolRequest {
            // It has the call's own id; the turn it belongs to is inside.
            if case .string(let turn)? = frame.body["turn"] { turns[turn]?.yield(frame) }
        } else if let turn = turns[frame.id] {
            turn.yield(frame)
            guard frame.type != .delta else { return }
            turns[frame.id] = nil
            turn.finish()
        } else {
            finish(frame.id, .success(frame))
        }
    }

    private func finish(_ id: String, _ result: Result<RuntimeFrame, Error>) {
        waiting.removeValue(forKey: id)?.resume(with: result)
    }
}
#endif
