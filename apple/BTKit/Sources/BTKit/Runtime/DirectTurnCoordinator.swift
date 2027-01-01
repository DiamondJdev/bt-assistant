import Foundation
import OSLog

/// Runs turns on this Mac that Firefly reserves and stores.
///
/// Firefly holds the conversations, so a turn starts only with its ticket and ends only with its receipt. A
/// record on disk covers everything between: whatever is lost on the way, one message is stored once, one
/// model start happens at most, and nothing new starts in a conversation until its last turn is settled.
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
        public let requestID: String
        public let sessionID: String
        public let branchID: String
        public internal(set) var text = ""
        /// What BT has done so far besides writing.
        public internal(set) var steps: [ActivityStep] = []
        /// What it needs the owner's yes for, oldest first.
        public internal(set) var asks: [PermissionAsk] = []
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

    /// A turn that can't be settled.
    public struct Problem: Equatable {
        public let requestID: String
        /// The conversation that waits for it. Nil when nothing does.
        public let sessionID: String?
        public let reason: String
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
    private var retrying: Task<Void, Never>?
    private var retries = 0

    /// Every message on its way and every turn that isn't settled. At most one for each conversation.
    private(set) var turns: [DirectTurn] = []
    /// Conversations whose provider is shortening its copy.
    private var compacting: Set<String> = []

    /// What needs the owner before it can be settled.
    public private(set) var problems: [Problem] = [] {
        didSet { if problems != oldValue { onProblems?(problems) } }
    }

    var isConnected: Bool { channel.isReady }
    var onActivity: ((Active) -> Void)?
    var onConnection: ((Bool) -> Void)?
    /// With the request that ended.
    var onSettled: ((String, Settled) -> Void)?
    var onProblems: (([Problem]) -> Void)?
    /// Firefly sent a new list of what Claude models take, and the runtime has it.
    var onModels: (() -> Void)?
    /// The message with this request is safe on disk.
    var onRecorded: ((String) -> Void)?
    var root: URL { profile.root }
    func profileID() throws -> String { try store.profileID(prefix: profile.id) }
    /// The files of the messages still on their way. Nil if a record can't be read.
    var pendingFiles: [ChatFile]? {
        let records = turns.compactMap(\.record)
        return records.count == turns.count ? records.flatMap(\.files) : nil
    }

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
        loadTurns()
    }

    /// Stands for the records at launch while their folder can't be read. Discarding it goes on without them.
    private static let unread = "unread"
    private var hasUnreadTurns: Bool { turns.contains { $0.requestID == Self.unread } }

    /// The folder may be readable by now. Its replies are then settled like any others.
    private func loadUnreadTurns() {
        guard hasUnreadTurns, let left = try? store.load() else { return }
        turns = turns.filter { $0.requestID != Self.unread }
        turns += left.filter { left in !turns.contains { $0.requestID == left.requestID } }.map(DirectTurn.init(left:))
        listProblems()
    }

    private func loadTurns() {
        do {
            turns = try store.load().map(DirectTurn.init(left:))
        } catch {
            Self.logger.error("turns not read: \(error.localizedDescription, privacy: .public)")
            let unknown = DirectTurn(requestID: Self.unread, sessionID: "")
            unknown.phase = .stray("BT can't read the replies it still had to save: \(error.localizedDescription)")
            turns = [unknown]
        }
        listProblems()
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

    /// Connects if there is no connection, then settles whatever turns were left over, one after another.
    /// One that Firefly refuses holds up only its own conversation.
    public func reconnect() async throws {
        try await connect()
        loadUnreadTurns()
        for turn in turns where turn.isLeftOver { _ = try await settle(turn) }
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
        let change = { @MainActor [weak self] (tool: String, words: [String: JSONValue]) async throws -> String in
            guard case .string(let message)? = try await self?.command(tool, words)["message"] else { throw DirectChannel.Lost() }
            return message
        }
        let asker: [String: JSONValue] = ["session_id": .string(sessionID)]
        let drafting = SkillDrafting { tool, words in try await change(tool, words.mapValues(JSONValue.string).merging(asker) { $1 }) }
        let library = LibraryTools(
            read: { [weak self] tool, args in try await self?.read(.library(turnID: turnID, tool: tool, args: args)) ?? "" },
            save: { [weak self] words in
                guard case .string(let name)? = try await self?.command("save_memory", words)["memory_id"] else { throw DirectChannel.Lost() }
                return name
            }
        )
        let schedules = ScheduleTools(
            list: { [weak self] in try await self?.read(.library(turnID: turnID, tool: ScheduleTools.list, args: [:])) ?? "" },
            change: { tool, words in try await change(tool, tool == ScheduleTools.draft ? words.merging(asker) { $1 } : words) }
        )
        guard revision > 1 else { return [drafting, library, schedules] }  // nothing to read back
        return [drafting, library, schedules, ConversationReader { [weak self] at, count, textOffset in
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

    /// Why nothing can be sent in a conversation now.
    private func obstacle(in sessionID: String, besides turn: DirectTurn? = nil) -> Failure? {
        if compacting.contains(sessionID) { return .busy }
        return turns.first { $0 !== turn && !$0.isStray && !sessionID.isEmpty && $0.sessionID == sessionID }.map { other in
            if case .blocked(let reason) = other.phase { .blocked(reason) } else { .busy }
        }
    }

    /// Runs one turn. Throws only when no model was started; anything later is in the outcome.
    @discardableResult
    func send(
        requestID: String = UUID().uuidString.lowercased(), sessionID: String, branchID: String = DirectRequest.mainBranch, revision: Int,
        choice: ModelChoice, text: String, files: [ChatFile] = [], context: String? = nil, fork: DirectFork? = nil, actions: [JSONValue]? = nil,
        access: FileAccess? = nil
    ) async throws -> Outcome {
        // One that was left over is settled below, if it can be.
        if let turn = turns.first(where: { $0.isRunning && $0.sessionID == sessionID }), !turn.sessionID.isEmpty { throw Failure.busy }
        let turn = DirectTurn(requestID: requestID, sessionID: sessionID)
        turn.onActivity = { [weak self] in self?.onActivity?($0) }
        turns.append(turn)
        let ticket: DirectTicket
        do {
            ticket = try await reserve(
                turn, branchID: branchID, revision: revision, choice: choice, text: text, files: files, context: context, fork: fork, actions: actions
            )
        } catch {
            // Anything with a record stays until it's settled.
            if turn.record == nil { remove(turn) }
            throw error
        }

        let end = await run(turn, ticket, files: files, choice: choice, context: context, access: access)
        let steps = turn.stop()
        turn.record?.result = .init(status: end.status, text: end.text, nativeRef: end.nativeRef, steps: SavedStep.all(steps))
        // If the disk is full, the copy in memory still gets sent.
        if let record = turn.record { try? store.save(record) }
        turn.phase = .unsaved
        turn.isDelivering = true
        defer { turn.isDelivering = false }
        // Lost or refused, the record stays, and the next connection or send tries again.
        try? await connect()
        let receipt = try? await settle(turn)
        return Outcome(
            sessionID: ticket.sessionID, branchID: ticket.branchID, status: end.status, text: end.text, code: end.code, message: end.message,
            resetAt: end.resetAt, revision: receipt?.revision, replyID: receipt?.replyID, steps: steps, context: end.context
        )
    }

    /// Saves the message here, then on Firefly. Firefly's ticket lets one model start.
    private func reserve(
        _ turn: DirectTurn, branchID: String, revision: Int, choice: ModelChoice, text: String, files: [ChatFile], context: String?,
        fork: DirectFork?, actions: [JSONValue]?
    ) async throws -> DirectTicket {
        try await reconnect()
        if let obstacle = obstacle(in: turn.sessionID, besides: turn) { throw obstacle }
        try await checkFit(text, files: files, choice: choice, context: context, revision: revision, actions: actions)
        guard !turn.cancelRequested else { throw CancellationError() }
        guard let server else { throw Failure.offline }
        let record: PendingTurn
        do {
            record = PendingTurn(
                requestID: turn.requestID, hub: server.absoluteString, profileID: try store.profileID(prefix: profile.id), sessionID: turn.sessionID,
                branchID: branchID, fork: fork, revision: revision, choice: choice, text: text, files: files
            )
            try store.save(record)
        } catch {
            try? store.clear(turn.requestID)
            throw Failure.refused("BT couldn't save your message on this Mac: \(error.localizedDescription)")
        }
        turn.record = record
        onRecorded?(turn.requestID)
        let ticket = try await reserve(turn, record)
        turn.record?.reserved = .init(turnID: ticket.turnID, sessionID: ticket.sessionID, revision: ticket.revision)
        do {
            if let marked = turn.record { try store.save(marked) }
        } catch {
            // Without the mark, a restart couldn't tell that the model had started. So it doesn't start.
            turn.phase = .unsaved
            try? await reconnect()
            throw Failure.refused("BT couldn't save your message on this Mac: \(error.localizedDescription)")
        }
        return ticket
    }

    /// Has the provider shorten its own session on a branch. Firefly's copy stays whole. Nothing is sent there
    /// meanwhile, and it isn't done until the runtime says so.
    func compact(sessionID: String, branchID: String?, choice: ModelChoice, access: FileAccess? = nil) async throws -> ContextUse? {
        if turns.contains(where: { $0.isRunning && $0.sessionID == sessionID }) { throw Failure.busy }
        guard compacting.insert(sessionID).inserted else { throw Failure.busy }
        defer { compacting.remove(sessionID) }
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

    /// Stops a turn. It still ends once, through `send`.
    public func cancel(_ requestID: String) async {
        await turns.first { $0.requestID == requestID }?.cancel(on: runtime, tools: dispatcher)
    }

    // MARK: Reserving

    private func reserve(_ turn: DirectTurn, _ record: PendingTurn) async throws -> DirectTicket {
        do {
            return try await begin(turn, record)
        } catch is DirectChannel.Lost {
            return try await recoverTicket(turn, record)
        } catch let refusal as DirectRefusal {
            giveUp(turn)
            switch refusal.code {
            case "conflict": throw Failure.changed
            case "attachment_missing": throw Failure.attachmentMissing
            default: throw Failure.refused(refusal.message)
            }
        } catch {
            giveUp(turn)
            throw error
        }
    }

    /// Firefly doesn't have the message. If the record can't be removed, settling finds that out again.
    private func giveUp(_ turn: DirectTurn) {
        do { try forget(turn) } catch { turn.phase = .unsaved }
    }

    private func begin(_ turn: DirectTurn, _ record: PendingTurn) async throws -> DirectTicket {
        let request = DirectRequest.begin(
            sessionID: record.sessionID, branchID: record.branchID, requestID: record.requestID, revision: record.revision, provider: record.choice.provider,
            text: record.text, attachmentIDs: record.files.map(\.id), fork: record.fork
        )
        do {
            return try await ticket(request)
        } catch let refusal as DirectRefusal where refusal.code == "busy" {
            guard case .status(let status)? = try? await channel.request(.sessionStatus(sessionID: record.sessionID)),
                  let own = status.ticket else { throw refusal }
            // A new conversation doesn't have its id here until its ticket arrives, so a message that waits for one may be this turn.
            guard !turns.contains(where: { other in
                other !== turn && !other.isStray
                    && (other.sessionID == record.sessionID || other.isRunning && other.sessionID.isEmpty)
            }) else { throw Failure.busy }
            guard !hasUnreadTurns else { throw Failure.busy }  // its reply may be in there
            // A turn of this Mac's own that is open, with nothing here to finish it, lost its record. Left
            // open, it would lock the conversation for good.
            _ = try await channel.request(.cancel(turnID: own.turnID))
            return try await ticket(request)
        }
    }

    private func ticket(_ request: DirectRequest) async throws -> DirectTicket {
        guard case .ticket(let ticket) = try await channel.request(request) else { throw DirectChannel.Lost() }
        return ticket
    }

    /// Begin's answer was lost. This process hasn't started the model, so a ticket found now is still good.
    private func recoverTicket(_ turn: DirectTurn, _ record: PendingTurn) async throws -> DirectTicket {
        do {
            try await connect()
            guard server?.absoluteString == record.hub else { throw Failure.unsure }
            guard case .status(let status) = try await channel.request(.requestStatus(requestID: record.requestID)),
                  let ticket = status.ticket, status.receipt == nil else { throw Failure.unsure }
            return ticket
        } catch let refusal as DirectRefusal where refusal.code == "not_found" {
            giveUp(turn)
            throw Failure.offline
        } catch {
            turn.phase = .unsaved
            throw Failure.unsure
        }
    }

    // MARK: Running

    private func run(_ turn: DirectTurn, _ ticket: DirectTicket, files: [ChatFile], choice: ModelChoice, context: String?, access: FileAccess?) async -> DirectTurn.End {
        let end = await play(turn, ticket, files: files, choice: choice, context: context, access: access, resumeRef: ticket.resumeRef, seen: ticket.seenRevision)
        guard end.code == "resume_failed", ticket.resumeRef != nil, !turn.cancelRequested else { return end }
        // The provider lost that conversation before it answered. Once more, with the history instead.
        return await play(turn, ticket, files: files, choice: choice, context: context, access: access, resumeRef: nil, seen: 0)
    }

    private func play(
        _ turn: DirectTurn, _ ticket: DirectTicket, files: [ChatFile], choice: ModelChoice, context: String?, access: FileAccess?, resumeRef: String?, seen: Int
    ) async -> DirectTurn.End {
        turn.show(Active(requestID: turn.requestID, sessionID: ticket.sessionID, branchID: ticket.branchID))
        guard !turn.cancelRequested else { return DirectTurn.End(status: "interrupted") }
        let turnID = ticket.turnID
        let tools = dispatcher.begin(turnID: turnID, with: ownTools(sessionID: ticket.sessionID, revision: ticket.revision, turnID: turnID))
        defer { dispatcher.end(turnID: turnID) }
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
        return await turn.play(turnID, body, provider: choice.provider, access: access, on: runtime, tools: dispatcher)
    }

    /// The owner's answer. Only the first one counts, and only while the turn waits for it.
    func answer(_ askID: String, allow: Bool, reason: String? = nil, always: Bool = false) async {
        await turns.first { $0.active?.asks.contains { $0.id == askID } == true }?.answer(askID, allow: allow, reason: reason, always: always, on: runtime)
    }

    // MARK: Settling

    /// Gives up on a turn that can't be settled, so its conversation can go on. Its unsaved reply is lost.
    public func discard(_ requestID: String) async {
        guard let turn = turns.first(where: { $0.requestID == requestID }), turn.problem != nil else { return }
        if let record = turn.record, let reserved = record.reserved, record.hub == server?.absoluteString {
            // Best effort: if it stays open, the next send to that conversation closes it.
            _ = try? await channel.request(.cancel(turnID: reserved.turnID))
        }
        do {
            try forget(turn)
        } catch {
            turn.phase = turn.isStray ? .stray(Self.notRemoved(error)) : .blocked(Self.notRemoved(error))
            listProblems()
        }
    }

    private static func notRemoved(_ error: any Error) -> String { "BT couldn't remove the unsaved reply: \(error.localizedDescription)" }

    /// Takes a leftover turn to its end on Firefly. Never starts a model, whatever Firefly says is running.
    /// Throws when the connection went, and nothing else can be settled either.
    private func settle(_ turn: DirectTurn) async throws -> DirectReceipt? {
        let task = turn.settling ?? Task {
            defer { turn.settling = nil }
            // Checked as it runs: it may have been settled or discarded meanwhile.
            guard turn.isLeftOver, turns.contains(where: { $0 === turn }), let record = turn.record else { return nil }
            defer { listProblems() }
            return try await settle(turn, record)
        }
        turn.settling = task
        return try await task.value
    }

    /// One wait at a time, and longer after each. A new connection tries again too.
    private func retryLater() {
        guard retrying == nil else { return }
        let wait = backoff[min(retries, backoff.count - 1)]
        retries += 1
        retrying = Task { [weak self] in
            try? await Task.sleep(for: wait)
            guard let self else { return }
            retrying = nil
            do { try await reconnect() } catch { return }  // the next connection settles them
            if !turns.contains(where: { $0.phase == .unsaved }) { retries = 0 }
        }
    }

    private func settle(_ turn: DirectTurn, _ record: PendingTurn) async throws -> DirectReceipt? {
        guard record.hub == server?.absoluteString else {
            turn.phase = .stray("A reply is waiting to be saved on another server. Switch back to it in Settings, or discard the reply.")
            return nil
        }
        guard record.profileID == (try? store.profileID(prefix: profile.id)) else {
            turn.phase = .stray("A reply is waiting that another copy of BT started.")
            return nil
        }
        turn.phase = .unsaved  // it may have been a stray while another server was set
        do {
            let (receipt, settled): (DirectReceipt?, Settled)
            do { (receipt, settled) = try await close(record) } catch let refusal as DirectRefusal where refusal.code == "not_found" {
                // Its chat was deleted, maybe by another Mac, so the reply has nowhere to go.
                (receipt, settled) = (nil, .closed(sessionID: turn.sessionID))
            }
            try forget(turn)
            if !turn.isDelivering { onSettled?(turn.requestID, settled) }
            return receipt
        } catch let refusal as DirectRefusal where refusal.code != "failed" {
            turn.phase = .blocked("BT's server wouldn't take the last reply: \(refusal.message)")
            return nil
        } catch is DirectRefusal {
            // Its database failed. Only this turn waits: the others may still be saved.
            retryLater()
            return nil
        } catch is CocoaError {
            turn.phase = .blocked("BT couldn't remove a reply it had already saved.")
            return nil
        } catch {
            // A new connection is what makes BT try again.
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

    private func forget(_ turn: DirectTurn) throws {
        try store.clear(turn.requestID)
        turn.record = nil
        remove(turn)
    }

    private func remove(_ turn: DirectTurn) {
        turns.removeAll { $0 === turn }
        listProblems()
    }

    private func listProblems() { problems = turns.compactMap(\.problem) }
}
