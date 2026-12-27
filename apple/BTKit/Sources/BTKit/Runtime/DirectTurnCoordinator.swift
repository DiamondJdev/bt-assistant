import Foundation
import OSLog

public struct RuntimeReport: Equatable, Sendable {
    public let status: ProviderStatus
    /// Nil when the runtime couldn't list them, for example while it's signed out.
    public let models: [RuntimeModel]?
    /// What the provider can do and how much of it is used. Nil when the runtime sent no record.
    public let capabilities: ProviderCapabilities?
    /// Why it can't run a temporary chat. Nil only when the runtime said it can.
    public var temporaryProblem: String? = "This build's runtime can't run temporary chats."

    var defaultModel: String? { models?.first(where: \.isDefault)?.id }
}

/// Whether a message fits the model it's for, in tokens, with room for a reply.
public struct RuntimeFit: Decodable, Equatable, Sendable {
    public let fits: Bool
    public let needed: Int
    public let window: Int
}

/// The runtime that runs a turn on this Mac. `CompanionService`, or a fake in tests.
public protocol DirectRuntime: Sendable {
    /// `refresh` asks the CLI again instead of using what it said in the last few minutes.
    func report(on provider: String, refresh: Bool) async throws -> RuntimeReport
    func fit(_ body: [String: JSONValue]) async throws -> RuntimeFit
    /// Has a provider shorten its own session. Returns once it's done, with how full it is then.
    func compact(_ body: [String: JSONValue]) async throws -> [String: JSONValue]
    func run(id: String, body: [String: JSONValue]) async throws -> AsyncThrowingStream<RuntimeFrame, Error>
    func interrupt(id: String) async
    func answerTool(id: String, ok: Bool, content: String) async
    func answerPermission(id: String, allow: Bool, reason: String?, always: Bool) async
}

/// Runs turns on this Mac that Firefly reserves and stores.
///
/// Firefly holds the conversation, so a turn starts only with its ticket and ends only with its receipt. The
/// record on disk covers everything between: whatever is lost on the way, one message is stored once, one
/// model start happens at most, and nothing new starts until the last turn is settled.
@MainActor
public final class DirectTurnCoordinator {
    public enum Failure: LocalizedError, Equatable {
        case offline
        /// Firefly may have the message, and can't be asked yet.
        case unsure
        case busy
        /// The conversation has turns this Mac hasn't seen.
        case changed
        /// An earlier turn needs the owner before a new one can start.
        case blocked(String)
        case refused(String)
        /// Firefly doesn't have one of the files, or it belongs to another conversation.
        case attachmentMissing

        public var errorDescription: String? {
            switch self {
            case .offline: "BT's server isn't answering. Your message is still here; try again when it's back."
            case .unsure: "The connection dropped while your message was being sent. BT will check whether it arrived."
            case .busy: "BT is still answering."
            case .changed: "This conversation changed somewhere else. BT reloaded it; send your message again."
            case .attachmentMissing: "BT's server doesn't have a file on this message any more. It's being uploaded again; send the message when that's done."
            case .blocked(let reason), .refused(let reason): reason
            }
        }
    }

    public struct Active: Equatable {
        public let sessionID: String
        public let branchID: String
        public fileprivate(set) var text = ""
        /// What BT has done so far besides writing.
        public fileprivate(set) var steps: [ActivityStep] = []
        /// What it needs the owner's yes for, oldest first.
        public fileprivate(set) var asks: [PermissionAsk] = []
    }

    public struct Outcome: Equatable, Sendable {
        public let sessionID: String
        public let branchID: String
        /// completed, failed or interrupted
        public let status: String
        public let text: String
        public let code: String?
        public let message: String?
        public let resetAt: Date?
        /// The conversation's length once Firefly has the reply. Nil while it's still waiting to be saved.
        public let revision: Int?
        /// The stored reply. Nil when there is none, or it isn't saved yet.
        public var replyID: String?
        public var steps: [ActivityStep] = []
        /// How full the provider's copy of the conversation is now, if it said.
        public var context: ContextUse?
    }

    /// Where a message was to start a new version.
    public struct Edit: Equatable {
        public let branchID: String
        /// The turn before the message it replaces. Nil for the first message.
        public let after: String?
    }

    /// How a turn that was left over ended.
    public enum Settled: Equatable {
        /// Its reply reached Firefly.
        case saved(sessionID: String)
        /// Firefly has the message, but no reply will come.
        case closed(sessionID: String)
        /// The message never reached Firefly.
        case neverSent(sessionID: String, text: String, files: [ChatFile], edit: Edit?)
    }

    private static let logger = Logger(subsystem: "BTKit", category: "Runtime")
    private let runtime: any DirectRuntime
    private let dispatcher: LocalToolDispatcher
    private let profile: RuntimeProfile
    private let store: PendingTurnStore
    private let channel: DirectChannel
    private let backoff: [Duration]
    /// A connection that lasted this long was a good one, so the next is made at once.
    private static let steady = Duration.seconds(30)
    /// What Firefly shares with every app: conversations' lengths, approval requests and so on.
    let changes: ChangeFeed
    /// Chats deleted here that Firefly may not have deleted yet.
    let deletions: ChatDeletions

    private(set) var server: URL?
    private var keepingConnected: Task<Void, Never>?
    private var connecting: Task<Void, any Error>?
    private var settling: Task<DirectReceipt?, any Error>?

    /// Newer than the file only when the file couldn't be written.
    private var record: PendingTurn?
    private var isSending = false
    /// True while `send` is still working through the record itself, so a reconnect leaves it alone.
    private var ownsRecord = false
    private var isDelivering = false
    private var runningID: String?
    private var cancelRequested = false

    public private(set) var active: Active?
    /// Why the last turn can't be settled. New ones wait until it is, or until the owner discards it.
    public private(set) var conflict: String? {
        didSet { if conflict != oldValue { onConflict?(conflict) } }
    }

    var isConnected: Bool { channel.isReady }
    var onActivity: ((Active) -> Void)?
    var onConnection: ((Bool) -> Void)?
    var onSettled: ((Settled) -> Void)?
    var onConflict: ((String?) -> Void)?
    /// Firefly sent a new list of what Claude models take, and the runtime has it.
    var onModels: (() -> Void)?
    /// The message being sent is safe on disk.
    var onRecorded: (() -> Void)?
    var root: URL { profile.root }
    func profileID() throws -> String { try store.profileID(prefix: profile.id) }
    /// The files of the message still on its way. Nil if that can't be read.
    var pendingFiles: [ChatFile]? { do { return try store.load()?.files ?? [] } catch { return nil } }

    public convenience init(runtime: any DirectRuntime, dispatcher: LocalToolDispatcher, profile: RuntimeProfile) {
        self.init(
            runtime: runtime, dispatcher: dispatcher, profile: profile,
            channel: DirectChannel { URLSessionDirectSocket(url: $0) },
            backoff: [.seconds(1), .seconds(2), .seconds(5), .seconds(15), .seconds(30)]
        )
    }

    init(
        runtime: any DirectRuntime, dispatcher: LocalToolDispatcher, profile: RuntimeProfile, channel: DirectChannel,
        backoff: [Duration]
    ) {
        self.runtime = runtime
        self.dispatcher = dispatcher
        self.profile = profile
        self.channel = channel
        self.backoff = backoff
        store = PendingTurnStore(root: profile.root)
        changes = ChangeFeed(root: profile.root)
        deletions = ChatDeletions(root: profile.root)
        channel.onChanges = { [changes] in changes.receive($0) }
    }

    // MARK: Connection

    /// Connects to `server` and stays connected. Nil disconnects.
    func use(server: URL?) {
        guard server != self.server else { return }
        self.server = server
        keepingConnected?.cancel()
        connecting?.cancel()
        connecting = nil
        channel.close()
        guard server != nil else { return }
        stayConnected()
    }

    private func stayConnected() {
        keepingConnected = Task { [weak self] in await self?.keepConnected() }
    }

    private func keepConnected() async {
        var failures = 0
        while !Task.isCancelled {
            var connected: ContinuousClock.Instant?
            do {
                try await reconnect()
                connected = .now
            } catch Failure.blocked where channel.isReady {
                connected = .now  // only the leftover turn is stuck
            } catch Failure.refused {
                // It speaks another version, and asking again won't change that. A send still tries, and starts this again.
                guard !Task.isCancelled else { return }
                keepingConnected = nil
                onConnection?(false)
                return
            } catch {}
            if connected != nil {
                await channel.untilClosed()
                guard !Task.isCancelled else { return }
            }
            onConnection?(false)
            // One that ends right after it's made is a failure too, or a server that drops each one is asked without a pause.
            if let connected, .now - connected >= Self.steady {
                failures = 0
                continue
            }
            try? await Task.sleep(for: backoff[min(failures, backoff.count - 1)])
            failures += 1
        }
    }

    /// Connects if there is no connection, then settles whatever turn was left over.
    public func reconnect() async throws {
        try await connect()
        _ = try await settle()
    }

    /// Finds a connection that went quiet without closing: with no answer, it's dropped and made again.
    func checkConnection() async {
        _ = try? await channel.request(.requestStatus(requestID: "ping"))
    }

    private func connect() async throws {
        guard let server else { throw Failure.offline }
        guard !channel.isReady else { return }
        let task = connecting ?? Task {
            defer { if self.server == server { connecting = nil } }
            try Task.checkCancellation()  // the address changed before this began
            try await channel.connect(to: server, profileID: store.profileID(prefix: profile.id))
            keepModels()
            Task { await followChanges() }  // beside the turn work
        }
        connecting = task
        do {
            try await task.value
        } catch let refusal as DirectRefusal {
            throw Failure.refused(refusal.message)
        } catch where error is DirectChannel.Lost || error is CancellationError {
            throw Failure.offline
        } catch {
            throw Failure.blocked("BT can't read its own folder: \(error.localizedDescription)")
        }
        guard self.server == server else { throw Failure.offline }
        onConnection?(true)
        if keepingConnected == nil { stayConnected() }  // the server was updated since it was refused
    }

    /// Saves Firefly's list where the runtime looks for it (`bt/llm/claude_models.py`), so it lasts while Firefly is away.
    /// The runtime checks it and has its own copy, so a list that can't be saved doesn't hold up the connection.
    private func keepModels() {
        guard let models = channel.claudeModels else { return }
        let folder = profile.root.appendingPathComponent("companion", isDirectory: true)
        let file = folder.appendingPathComponent("claude-models.json")
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys  // the same list is always the same bytes
        do {
            let data = try encoder.encode(models)
            guard data != (try? Data(contentsOf: file)) else { return }
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try data.write(to: file, options: .atomic)
            onModels?()
        } catch {
            Self.logger.error("model list not saved: \(error.localizedDescription, privacy: .public)")
        }
    }

    /// Firefly sends nothing by itself until a sync has reached the end, so one it refuses is tried again.
    /// If the connection goes instead, the next one starts this over from the same place.
    private func followChanges() async {
        var failures = 0
        while channel.isReady {
            do {
                return try await changes.sync(over: channel)
            } catch is DirectRefusal {
                try? await Task.sleep(for: backoff[min(failures, backoff.count - 1)])
                failures += 1
            } catch {
                return
            }
        }
    }

    /// One request on the open connection. It never connects first, so nothing chosen offline goes out later.
    func request(_ request: DirectRequest) async throws -> DirectReply { try await channel.request(request) }

    // MARK: Sending

    /// A branch and its length on Firefly, which a new turn must name. Without a branch, the active one.
    func place(in sessionID: String, branchID: String? = nil) async throws -> (branchID: String, revision: Int, actions: [JSONValue]?) {
        try await reconnect()
        let status = try await status(.sessionStatus(sessionID: sessionID, branchID: branchID))
        return (status.branchID, status.revision, status.actions)
    }

    /// Changes something on Firefly once, and returns what it did. A lost answer is asked for, never sent again.
    func command(_ name: String, _ args: [String: JSONValue]) async throws -> [String: JSONValue] {
        let requestID = UUID().uuidString.lowercased()
        do {
            try await connect()
        } catch Failure.offline {
            throw Failure.refused("BT's server isn't answering. Try again when it's back.")
        }
        do {
            return try await result(of: .command(requestID: requestID, name: name, args: args))
        } catch let refusal as DirectRefusal {
            throw Failure.refused(refusal.message)
        } catch {}
        do {
            try await connect()
            return try await result(of: .commandStatus(requestID: requestID))
        } catch let refusal as DirectRefusal where refusal.code == "not_found" {
            throw Failure.refused("The connection dropped before BT could do that. Try again.")
        } catch {
            throw Failure.refused("The connection dropped, so BT can't tell whether that worked. Check before you try again.")
        }
    }

    private func result(of request: DirectRequest) async throws -> [String: JSONValue] {
        guard case .commandReceipt(let receipt) = try await channel.request(request) else { throw DirectChannel.Lost() }
        return receipt.result
    }

    /// Asked before Firefly stores the message, so one that is too large stays a draft.
    private func checkFit(
        _ text: String, files: [ChatFile], choice: ModelChoice, context: String?, revision: Int, actions: [JSONValue]?
    ) async throws {
        var body: [String: JSONValue] = [
            "provider": .string(choice.provider), "model": .string(choice.model), "text": .string(text),
            "tools": Self.tools(dispatcher.offer(with: ownTools(sessionID: "", revision: revision + 1, turnID: ""))),
        ]
        body["context"] = context.map(JSONValue.string)
        body["actions"] = actions.map(JSONValue.array)
        body["attachments"] = attachments(files)
        let fit: RuntimeFit
        do { fit = try await runtime.fit(body) } catch { throw Failure.refused(error.localizedDescription) }
        guard !fit.fits else { return }
        throw Failure.refused(
            "This message is too large: it needs about \(fit.needed.formatted()) tokens and the model holds \(fit.window.formatted()). Shorten it\(files.isEmpty ? "" : ", remove a file") or pick another model."
        )
    }

    private func attachments(_ files: [ChatFile]) -> JSONValue? {
        files.isEmpty ? nil : .array(files.compactMap { file in
            file.url(in: root).map { ["name": .string(file.name), "media_type": .string(file.mediaType), "path": .string($0.path)] }
        })
    }

    private static func tools(_ offered: [ToolDefinition]) -> JSONValue {
        .array(offered.map { ["name": .string($0.name), "description": .string($0.description), "parameters": $0.parameters] })
    }

    /// The tools made for one turn, which work on its own conversation.
    private func ownTools(sessionID: String, revision: Int, turnID: String) -> [any ToolModule] {
        let drafting = SkillDrafting { [weak self] tool, words in
            guard let self else { throw DirectChannel.Lost() }
            let result = try await command(tool, words.mapValues(JSONValue.string).merging(["session_id": .string(sessionID)]) { $1 })
            guard case .string(let message)? = result["message"] else { throw DirectChannel.Lost() }
            return message
        }
        let library = LibraryTools(
            read: { [weak self] tool, args in try await self?.read(.library(turnID: turnID, tool: tool, args: args)) ?? "" },
            save: { [weak self] words in
                guard case .string(let name)? = try await self?.command("save_memory", words)["memory_id"] else { throw DirectChannel.Lost() }
                return name
            }
        )
        guard revision > 1 else { return [drafting, library] }  // nothing to read back
        return [drafting, library, ConversationReader { [weak self] at, count, textOffset in
            try await self?.read(.read(turnID: turnID, at: at, count: count, textOffset: textOffset)) ?? ""
        }]
    }

    /// Text for the model, on the open connection only.
    private func read(_ request: DirectRequest) async throws -> String {
        guard case .read(let text) = try await channel.request(request) else { throw DirectChannel.Lost() }
        return text
    }

    /// What `provider` can do on this Mac, or why that isn't known.
    func report(on provider: String, refresh: Bool = false) async -> SourceState<RuntimeReport> {
        do { return .available(try await runtime.report(on: provider, refresh: refresh)) } catch { return .unavailable(error.localizedDescription) }
    }

    /// `wanted`, unchanged, or else the runtime's default model, once `provider` is ready to answer.
    func choice(for provider: String, wanted: ModelChoice? = nil) async throws -> ModelChoice {
        try await reconnect()
        let report: RuntimeReport
        do { report = try await runtime.report(on: provider, refresh: false) } catch { throw Failure.refused(error.localizedDescription) }
        let name = BTLive.providerName(provider) ?? provider
        // A limit may have passed without saying when, and only a turn that works clears it.
        guard report.status.status != "error" else {
            throw Failure.refused(report.status.message ?? "\(name) isn't ready on this Mac.")
        }
        if let wanted {
            // The runtime checks this too, but by then Firefly has stored the message.
            guard let model = report.models?.named(wanted.model) else {
                throw Failure.refused("\(name) doesn't offer that model now. Pick another one.")
            }
            guard wanted.effort.map(model.efforts.contains) ?? true else {
                throw Failure.refused("\(model.name) doesn't offer that reasoning level now. Pick another one.")
            }
            return ModelChoice(provider: wanted.provider, model: model.id, effort: wanted.effort)
        }
        guard let model = report.defaultModel else { throw Failure.refused("\(name) didn't say which models it has.") }
        return ModelChoice(provider: provider, model: model)
    }

    /// Runs one turn. Throws only when no model was started; anything later is in the outcome.
    @discardableResult
    func send(
        sessionID: String, branchID: String = DirectRequest.mainBranch, revision: Int, choice: ModelChoice, text: String,
        files: [ChatFile] = [], context: String? = nil, fork: DirectFork? = nil, actions: [JSONValue]? = nil, access: FileAccess? = nil
    ) async throws -> Outcome {
        guard !isSending else { throw Failure.busy }
        isSending = true
        cancelRequested = false
        defer { isSending = false }
        try await reconnect()
        try await checkFit(text, files: files, choice: choice, context: context, revision: revision, actions: actions)
        guard !cancelRequested else { throw CancellationError() }
        guard let server else { throw Failure.offline }
        ownsRecord = true
        defer { ownsRecord = false }

        var turn: PendingTurn
        do {
            turn = PendingTurn(
                requestID: UUID().uuidString.lowercased(), hub: server.absoluteString,
                profileID: try store.profileID(prefix: profile.id), sessionID: sessionID,
                branchID: branchID, fork: fork, revision: revision, choice: choice, text: text, files: files
            )
            try keep(turn)
        } catch {
            try? forget()
            throw Failure.refused("BT couldn't save your message on this Mac: \(error.localizedDescription)")
        }
        onRecorded?()
        let ticket = try await reserve(turn)
        turn.reserved = .init(turnID: ticket.turnID, sessionID: ticket.sessionID, revision: ticket.revision)
        do {
            try keep(turn)
        } catch {
            // Without the mark, a restart couldn't tell that the model had started. So it doesn't start.
            ownsRecord = false
            try? await reconnect()
            throw Failure.refused("BT couldn't save your message on this Mac: \(error.localizedDescription)")
        }

        let end = await run(ticket, files: files, choice: choice, context: context, access: access)
        if var ended = active, !ended.asks.isEmpty { ended.asks = []; show(ended) }
        let steps = active?.steps ?? []
        active = nil
        turn.result = .init(status: end.status, text: end.text, nativeRef: end.nativeRef, steps: SavedStep.all(steps))
        // If the disk is full, the copy in memory still gets sent.
        try? keep(turn)
        ownsRecord = false
        isDelivering = true
        defer { isDelivering = false }
        // Lost or refused, the record stays, and the next connection or send tries again.
        try? await connect()
        let receipt = try? await settle()
        return Outcome(
            sessionID: ticket.sessionID, branchID: ticket.branchID, status: end.status, text: end.text, code: end.code, message: end.message,
            resetAt: end.resetAt, revision: receipt?.revision, replyID: receipt?.replyID, steps: steps, context: end.context
        )
    }

    /// Has the provider shorten its own session on a branch. Firefly's copy stays whole. Nothing is sent meanwhile,
    /// and it isn't done until the runtime says so.
    func compact(sessionID: String, branchID: String?, choice: ModelChoice, access: FileAccess? = nil) async throws -> ContextUse? {
        guard !isSending else { throw Failure.busy }
        isSending = true
        defer { isSending = false }
        try await reconnect()
        let name = BTLive.providerName(choice.provider) ?? choice.provider
        guard let ref = try await status(.sessionStatus(sessionID: sessionID, branchID: branchID)).resumeRefs?[choice.provider] else {
            throw Failure.refused("\(name) has no session to compact here. Send a message first.")
        }
        do {
            var body: [String: JSONValue] = [
                "provider": .string(choice.provider), "model": .string(choice.model), "session_id": .string(sessionID), "resume_ref": .string(ref),
            ]
            body["files"] = access?.json
            return ContextUse(try await runtime.compact(body)["context"])
        } catch {
            throw Failure.refused("\(name) couldn't compact this conversation. \(error.localizedDescription)")
        }
    }

    /// Stops the running turn. It still ends once, through `send`.
    public func cancel() async {
        guard isSending, !cancelRequested else { return }
        cancelRequested = true
        if let runningID { await interrupt(runningID) }
    }

    private func interrupt(_ turnID: String) async {
        // First, so a tool call already on its way finds the turn over.
        dispatcher.end(turnID: turnID)
        for ask in active?.asks ?? [] { await answer(ask.id, allow: false) }
        await runtime.interrupt(id: turnID)
    }

    // MARK: Reserving

    private func reserve(_ turn: PendingTurn) async throws -> DirectTicket {
        do {
            return try await begin(turn)
        } catch is DirectChannel.Lost {
            return try await recoverTicket(turn)
        } catch let refusal as DirectRefusal {
            try? forget()
            switch refusal.code {
            case "conflict": throw Failure.changed
            case "attachment_missing": throw Failure.attachmentMissing
            default: throw Failure.refused(refusal.message)
            }
        }
    }

    private func begin(_ turn: PendingTurn) async throws -> DirectTicket {
        let request = DirectRequest.begin(
            sessionID: turn.sessionID, branchID: turn.branchID, requestID: turn.requestID, revision: turn.revision, provider: turn.choice.provider,
            text: turn.text, attachmentIDs: turn.files.map(\.id), fork: turn.fork
        )
        do {
            return try await ticket(request)
        } catch let refusal as DirectRefusal where refusal.code == "busy" {
            // This Mac runs nothing now, so a turn of its own that is still open lost its record. Left
            // open, it would lock the conversation for good.
            guard case .status(let status)? = try? await channel.request(.sessionStatus(sessionID: turn.sessionID)),
                  let own = status.ticket else { throw refusal }
            _ = try await channel.request(.cancel(turnID: own.turnID))
            return try await ticket(request)
        }
    }

    private func ticket(_ request: DirectRequest) async throws -> DirectTicket {
        guard case .ticket(let ticket) = try await channel.request(request) else { throw DirectChannel.Lost() }
        return ticket
    }

    /// Begin's answer was lost. This process hasn't started the model, so a ticket found now is still good.
    private func recoverTicket(_ turn: PendingTurn) async throws -> DirectTicket {
        do {
            try await connect()
            guard server?.absoluteString == turn.hub else { throw Failure.unsure }
            guard case .status(let status) = try await channel.request(.requestStatus(requestID: turn.requestID)),
                  let ticket = status.ticket, status.receipt == nil else { throw Failure.unsure }
            return ticket
        } catch let refusal as DirectRefusal where refusal.code == "not_found" {
            try? forget()
            throw Failure.offline
        } catch {
            throw Failure.unsure
        }
    }

    // MARK: Running

    private struct End {
        var status: String
        var text = ""
        var nativeRef: String?
        var code: String?
        var message: String?
        var resetAt: Date?
        var context: ContextUse?
    }

    private func run(_ ticket: DirectTicket, files: [ChatFile], choice: ModelChoice, context: String?, access: FileAccess?) async -> End {
        let end = await play(ticket, files: files, choice: choice, context: context, access: access, resumeRef: ticket.resumeRef, seen: ticket.seenRevision)
        guard end.code == "resume_failed", ticket.resumeRef != nil, !cancelRequested else { return end }
        // The provider lost that conversation before it answered. Once more, with the history instead.
        return await play(ticket, files: files, choice: choice, context: context, access: access, resumeRef: nil, seen: 0)
    }

    private func play(
        _ ticket: DirectTicket, files: [ChatFile], choice: ModelChoice, context: String?, access: FileAccess?, resumeRef: String?, seen: Int
    ) async -> End {
        show(Active(sessionID: ticket.sessionID, branchID: ticket.branchID))
        guard !cancelRequested else { return End(status: "interrupted") }
        let turnID = ticket.turnID
        let tools = dispatcher.begin(turnID: turnID, with: ownTools(sessionID: ticket.sessionID, revision: ticket.revision, turnID: turnID))
        defer {
            dispatcher.end(turnID: turnID)
            runningID = nil
        }
        var body: [String: JSONValue] = [
            "provider": .string(choice.provider), "model": .string(choice.model), "session_id": .string(ticket.sessionID),
            "history": .array(ticket.history.map { message in
                .object(["role": .string(message.role), "text": .string(message.text)]
                    .merging(message.attachments.map { ["attachments": .array($0.map(JSONValue.string))] } ?? [:]) { $1 })
            }),
            "revision": .number(Double(ticket.revision)), "seen_revision": .number(Double(seen)),
            "resume_ref": resumeRef.map(JSONValue.string) ?? .null,
            "tools": Self.tools(tools),
        ]
        body["effort"] = choice.effort.map(JSONValue.string)
        body["context"] = context.map(JSONValue.string)
        let library = [ticket.library, resumeRef == nil ? ticket.titles : nil].compactMap { $0 }.filter { !$0.isEmpty }
        body["library"] = library.isEmpty ? nil : .string(library.joined(separator: " "))
        body["actions"] = ticket.actions.map(JSONValue.array)
        body["attachments"] = attachments(files)
        body["files"] = access?.json
        do {
            let frames = try await runtime.run(id: turnID, body: body)
            runningID = turnID
            if cancelRequested { await interrupt(turnID) }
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
                    Task { await answer(frame, turnID: turnID) }
                case .permissionRequest:
                    guard !cancelRequested, var shown = active, let ask = PermissionAsk(frame, provider: choice.provider, access: access) else {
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

    private func answer(_ frame: RuntimeFrame, turnID: String) async {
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
    func answer(_ askID: String, allow: Bool, reason: String? = nil, always: Bool = false) async {
        guard var shown = active, let ask = shown.asks.first(where: { $0.id == askID }) else { return }
        shown.asks.removeAll { $0.id == askID }
        shown.steps.append(allow ? .file(id: ask.call, kind: ask.kind, worked: nil) : .refused(kind: ask.kind))
        show(shown)
        await runtime.answerPermission(id: askID, allow: allow, reason: reason, always: always)
    }

    private func settle(_ callID: String, worked: Bool) {
        guard var shown = active else { return }
        shown.steps = shown.steps.settling(callID, worked: worked)
        if shown != active { show(shown) }
    }

    private func show(_ active: Active) {
        self.active = active
        onActivity?(active)
    }

    // MARK: Settling

    /// Gives up on a turn that can't be settled, so new ones can start. Its unsaved reply is lost.
    public func discard() async {
        guard conflict != nil, !isSending else { return }
        if let turn = record ?? (try? store.load()), let reserved = turn.reserved, turn.hub == server?.absoluteString {
            // Best effort: if it stays open, the next send to that conversation closes it.
            _ = try? await channel.request(.cancel(turnID: reserved.turnID))
        }
        do {
            try forget()
            conflict = nil
        } catch {
            conflict = "BT couldn't remove the unsaved reply: \(error.localizedDescription)"
        }
    }

    private func settle() async throws -> DirectReceipt? {
        let task = settling ?? Task {
            defer { settling = nil }
            // Checked as it runs: a send can take the record while this waits for the main actor.
            guard !ownsRecord else { return nil }
            return try await settleRecord()
        }
        settling = task
        return try await task.value
    }

    /// Takes the leftover turn to its end on Firefly. Never starts a model, whatever Firefly says is running.
    private func settleRecord() async throws -> DirectReceipt? {
        let turn: PendingTurn
        do {
            guard let left = try record ?? store.load() else {
                conflict = nil
                return nil
            }
            turn = left
        } catch {
            throw block("BT can't read the reply it still had to save.")
        }
        guard turn.hub == server?.absoluteString else {
            throw block("A reply is waiting to be saved on another server. Switch back to it in Settings, or discard the reply.")
        }
        guard turn.profileID == (try? store.profileID(prefix: profile.id)) else {
            throw block("A reply is waiting that another copy of BT started.")
        }
        do {
            let (receipt, settled): (DirectReceipt?, Settled)
            do { (receipt, settled) = try await close(turn) } catch let refusal as DirectRefusal where refusal.code == "not_found" {
                // Its chat was deleted, maybe by another Mac, so the reply has nowhere to go.
                (receipt, settled) = (nil, .closed(sessionID: turn.reserved?.sessionID ?? turn.sessionID))
            }
            try forget()
            conflict = nil
            if !isDelivering { onSettled?(settled) }
            return receipt
        } catch let refusal as DirectRefusal where refusal.code != "failed" {
            throw block("BT's server wouldn't take the last reply: \(refusal.message)")
        } catch is CocoaError {
            throw block("BT couldn't remove a reply it had already saved.")
        } catch {
            // Its database failed, or the connection did. A new connection is what makes BT try again.
            channel.close()
            throw Failure.offline
        }
    }

    private func close(_ turn: PendingTurn) async throws -> (DirectReceipt?, Settled) {
        guard let reserved = turn.reserved else {
            do {
                guard case .status(let status) = try await channel.request(.requestStatus(requestID: turn.requestID)) else {
                    throw DirectChannel.Lost()
                }
                if status.receipt == nil, let ticket = status.ticket { _ = try await receipt(for: ticket.turnID, .cancel(turnID: ticket.turnID)) }
                return (status.receipt, .closed(sessionID: status.sessionID))
            } catch let refusal as DirectRefusal where refusal.code == "not_found" {
                return (nil, .neverSent(
                    sessionID: turn.sessionID, text: turn.text, files: turn.files, edit: turn.fork.map { Edit(branchID: turn.branchID, after: $0.turnID) }
                ))
            }
        }
        guard let result = turn.result else {
            return (try await receipt(for: reserved.turnID, .cancel(turnID: reserved.turnID)), .closed(sessionID: reserved.sessionID))
        }
        let saved = try await receipt(for: reserved.turnID, .finish(
            turnID: reserved.turnID, revision: reserved.revision, status: result.status, text: result.text, nativeRef: result.nativeRef,
            steps: result.steps
        ))
        return (saved, .saved(sessionID: reserved.sessionID))
    }

    /// Only this turn's receipt counts.
    private func receipt(for turnID: String, _ request: DirectRequest) async throws -> DirectReceipt {
        guard case .receipt(let receipt) = try await channel.request(request), receipt.turnID == turnID else {
            throw DirectChannel.Lost()
        }
        return receipt
    }

    private func status(_ request: DirectRequest) async throws -> DirectStatus {
        do {
            guard case .status(let status) = try await channel.request(request) else { throw DirectChannel.Lost() }
            return status
        } catch let refusal as DirectRefusal {
            throw Failure.refused(refusal.message)
        } catch {
            throw Failure.offline
        }
    }

    private func block(_ reason: String) -> Failure {
        conflict = reason
        return .blocked(reason)
    }

    private func keep(_ turn: PendingTurn) throws {
        record = turn
        try store.save(turn)
    }

    private func forget() throws {
        try store.clear()
        record = nil
    }
}
