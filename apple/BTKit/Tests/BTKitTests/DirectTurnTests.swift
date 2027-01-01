import Foundation
import Testing
@testable import BTKit

/// Firefly's side of `/runtime/v1/ws`, with the same rules as `bt/transcript/direct.py`: a repeated begin or
/// finish answers as the first did, and one that differs is a conflict.
@MainActor
final class FakeHub {
    struct Row { var ticket: [String: JSONValue]; let profile, request, session, text: String; let revision: Int; let key: String
        var state = "running", reply: String?, ref: String?, final: Int? }

    var history: [String: [(role: String, text: String)]] = [:]
    /// Branches other than main, whose paths are in `history` under `key(session, branch)`.
    var forks: [String: (parent: String, at: Int)] = [:]
    var rows: [String: Row] = [:]
    var commands: [String: String] = [:]
    /// Files that are ready, and the ones each message has.
    var uploads: [String: ChatFile] = [:]
    var turnFiles: [String: [ChatFile]] = [:]
    /// The steps each reply was finished with.
    var turnSteps: [String: JSONValue] = [:]
    var received: [String] = []
    var isUp = true
    /// Acts on the next request of this type, then loses the connection instead of answering.
    var dropReplyTo: String?
    /// Acts on the next request of this type, but its answer comes only after BT has given up and asked again.
    /// BT gives up because the send fails here, which ends the connection just as the timeout does.
    var delayReplyTo: String?
    private var late: (() -> Void)?
    /// Loses the connection before acting on the next request of this type.
    var dropRequest: String?
    /// Answers the next request of this type with an error of this code.
    var refuse: (type: String, code: String)?
    /// This turn is never let finish.
    var refusedTurn: String?
    var refusedCode = "conflict"
    var version = 2
    /// Sent with `ready`. Nil is a server from before the list.
    var claudeModels: JSONValue?
    /// On every ticket and status.
    var actions: [JSONValue]?
    /// Every `library` request, and what a ticket says of the library.
    var opened: [[String: JSONValue]] = []
    var library: JSONValue?
    var titles: JSONValue?
    /// Answers to `sync`, in order. Once they run out, there is nothing new.
    var pages: [JSONValue] = []
    var syncs: [JSONValue] = []
    /// Sent right behind the next answer to `sync`.
    var pushAfterSync: JSONValue?
    /// Overrides the fake hub’s command replies for Inbox tests.
    var onCommand: (([String: JSONValue]) -> [String: JSONValue])?
    /// Runs as a request of this type arrives.
    var onRequest: [String: () -> Void] = [:]
    /// Runs before the list of conversations is answered.
    var onSessions: (@MainActor () async -> Void)?
    private(set) var sockets: [FakeSocket] = []
    private(set) var urls: [URL] = []

    func key(_ session: String, _ branch: String) -> String { branch == "main" ? session : "\(session)#\(branch)" }
    func branch(_ key: String) -> String { key.split(separator: "#").dropFirst().first.map(String.init) ?? "main" }
    /// The branch the last message went to.
    func activeKey(_ session: String) -> String {
        rows.filter { $0.value.session == session }.max { $0.key.localizedStandardCompare($1.key) == .orderedAscending }?.value.key ?? session
    }
    /// A turn a branch inherited keeps its id.
    func turnID(_ key: String, _ index: Int) -> String {
        guard let fork = forks[key], index < fork.at else { return "\(key)-\(index)" }
        return turnID(fork.parent, index)
    }
    func turns(_ key: String) -> [ChatTurn] {
        history[key, default: []].enumerated().map { index, turn in
            let last = index == 0 ? nil : turnID(key, index - 1)
            let others = forks.filter { ($0.value.at == 0 ? nil : turnID($0.value.parent, $0.value.at - 1)) == last }.keys.sorted().map(branch)
            let origin = last.map { branch(String($0[..<$0.lastIndex(of: "-")!])) } ?? "main"
            let id = turnID(key, index)
            return ChatTurn(
                id: id, ts: 1, role: turn.role, text: turn.text, compute: turn.role == "bt" ? "claude" : nil,
                branchID: branch(String(id[..<id.lastIndex(of: "-")!])), alternatives: others.isEmpty ? [] : [origin] + others, attachments: turnFiles[id] ?? [],
                steps: turnSteps[id].flatMap { try? JSONDecoder().decode([SavedStep].self, from: JSONEncoder().encode($0)) }
            )
        }
    }

    func count(_ type: String) -> Int { received.count { $0 == type } }

    func connect(_ url: URL) -> any DirectSocket {
        let socket = FakeSocket(hub: self)
        sockets.append(socket)
        urls.append(url)
        if !isUp { socket.close() }
        return socket
    }

    var isConnected: Bool { sockets.contains { $0.isOpen } }
    func goDown() { isUp = false; sockets.forEach { $0.close() } }

    func answer(_ text: String, on socket: FakeSocket) throws {
        guard case .object(let asked) = try JSONDecoder().decode(JSONValue.self, from: Data(text.utf8)) else { return }
        func string(_ key: String) -> String { if case .string(let value)? = asked[key] { value } else { "" } }
        let type = string("type")
        received.append(type)
        if type != "hello" { late?(); late = nil }
        if dropRequest == type { dropRequest = nil; return socket.close() }
        var reply = refuse?.type == type ? error(refuse!.code) : handle(type, string, asked, socket)
        if refuse?.type == type { refuse = nil }
        if dropReplyTo == type { dropReplyTo = nil; return socket.close() }
        reply["v"] = .number(Double(version))
        let data = try JSONEncoder().encode(JSONValue.object(reply))
        guard delayReplyTo == type else {
            socket.push(data)
            if type == "sync", let pushed = pushAfterSync { pushAfterSync = nil; socket.push(try JSONEncoder().encode(pushed)) }
            return
        }
        delayReplyTo = nil
        socket.lingers = true
        late = { socket.push(data) }
        throw DirectChannel.Lost()
    }

    private func error(_ code: String) -> [String: JSONValue] {
        ["type": "error", "code": .string(code), "message": .string("Refused: \(code)")]
    }

    private func handle(_ type: String, _ string: (String) -> String, _ asked: [String: JSONValue], _ socket: FakeSocket) -> [String: JSONValue] {
        switch type {
        case "hello":
            if version != 2 { return error("unsupported_version") }
            socket.profile = string("profile_id")
            return ["type": "ready", "profile_id": .string(socket.profile), "providers": ["claude", "codex"]].merging(claudeModels.map { ["claude_models": $0] } ?? [:]) { $1 }
        case "sync":
            syncs.append(.object(asked))
            if !pages.isEmpty, case .object(let page) = pages.removeFirst() { return page }
            return ["type": "changes", "live": false, "epoch": asked["epoch"]!, "seq": asked["after"]!, "reset": false, "more": false, "entries": []]
        case "begin":
            onRequest["begin"]?()
            if let known = rows.values.first(where: { $0.profile == socket.profile && $0.request == string("request_id") }) {
                return known.text == string("text") ? ticket(known) : error("conflict")
            }
            let session = string("session_id").isEmpty ? "s-\(history.count + 1)" : string("session_id")
            var key = key(session, string("branch_id"))
            guard key == session || history[key] != nil else { return error("not_found") }
            if rows.values.contains(where: { $0.session == session && $0.state == "running" }) { return error("busy") }
            var files: [ChatFile] = []
            if case .array(let ids)? = asked["attachment_ids"] {
                files = ids.compactMap { if case .string(let id) = $0 { uploads[id] } else { nil } }
                guard files.count == ids.count else { return error("attachment_missing") }
            }
            if case .object(let fork)? = asked["fork"], case .number(let at)? = asked["revision"] {
                let expected = at == 0 ? JSONValue.null : .string(turnID(key, Int(at) - 1))
                guard fork["turn_id"] == expected, Int(at) < history[key, default: []].count else { return error("not_found") }
                let made = self.key(session, "b-\(forks.count + 1)")
                forks[made] = (key, Int(at))
                history[made] = Array(history[key]!.prefix(Int(at)))
                key = made
            }
            guard asked["revision"] == .number(Double(history[key, default: []].count)) else { return error("conflict") }
            history[key, default: []].append(("user", string("text")))
            turnFiles[turnID(key, history[key]!.count - 1)] = files
            let turn = "turn-\(rows.count + 1)"
            let earlier = rows.values.filter { $0.key == key && $0.ref != nil }.max { $0.final! < $1.final! }
            rows[turn] = Row(ticket: [
                "turn_id": .string(turn), "session_id": .string(session), "branch_id": .string(branch(key)), "revision": .number(Double(history[key]!.count)),
                "provider": .string(string("provider")),
                "history": .array(history[key]!.map { ["role": .string($0.role), "text": .string($0.text)] }),
                "resume_ref": earlier?.ref.map(JSONValue.string) ?? .null, "seen_revision": .number(Double(earlier?.final ?? 0)),
            ], profile: socket.profile, request: string("request_id"), session: session, text: string("text"), revision: history[key]!.count, key: key)
            return ticket(rows[turn]!)
        case "finish", "cancel":
            onRequest[type]?()
            let id = string("turn_id")
            guard var row = rows[id] else { return error("not_found") }
            guard row.profile == socket.profile, !(type == "finish" && id == refusedTurn) else { return error(id == refusedTurn ? refusedCode : "conflict") }
            var ref: String?
            if case .string(let value)? = asked["native_ref"] { ref = value }
            if row.state != "running" {
                let same = type == "cancel" || (row.state, row.reply, row.ref) == (string("status"), string("text"), ref)
                return same ? receipt(id) : error("conflict")
            }
            if type == "finish" {
                guard asked["revision"] == .number(Double(row.revision)) else { return error("conflict") }
                (row.state, row.reply, row.ref) = (string("status"), string("text"), ref)
                if row.state == "completed" {
                    history[row.key]!.append(("bt", row.reply!))
                    turnSteps[turnID(row.key, history[row.key]!.count - 1)] = asked["steps"]
                }
            } else { row.state = "cancelled" }
            row.final = history[row.key]!.count
            rows[id] = row
            return receipt(id)
        case "status":
            let byRequest = !string("request_id").isEmpty
            let row = rows.first { $0.value.profile == socket.profile
                && (byRequest ? $0.value.request == string("request_id") : $0.value.session == string("session_id") && $0.value.state == "running") }
            guard let session = row?.value.session ?? (byRequest ? nil : string("session_id")) else { return error("not_found") }
            let key = byRequest ? row!.value.key : string("branch_id").isEmpty ? activeKey(session) : key(session, string("branch_id"))
            guard let turns = history[key] else { return error("not_found") }
            return ["type": "status", "session_id": .string(session), "branch_id": .string(branch(key)), "revision": .number(Double(turns.count)),
                    "actions": actions.map(JSONValue.array) ?? .null, "ticket": row.map { .object(ticket($0.value)) } ?? .null,
                    "resume_refs": rows.values.first { $0.key == key && $0.ref != nil }.map { ["claude": .string($0.ref!)] } ?? [:],
                    "receipt": row.flatMap { $0.value.state == "running" ? nil : .object(receipt($0.key)) } ?? .null]
        case "read":
            guard let row = rows[string("turn_id")], row.state == "running" else { return error("conflict") }
            return ["type": "read", "turn_id": asked["turn_id"]!, "text": .string("read \(branch(row.key))")]
        case "library":
            guard let row = rows[string("turn_id")], row.state == "running" else { return error("conflict") }
            opened.append(asked)
            return ["type": "read", "turn_id": asked["turn_id"]!, "text": .string("opened \(string("tool"))")]
        case "command":
            if let onCommand { return onCommand(asked) }
            guard case .object(let args)? = asked["args"], case .string(let session)? = args["session_id"], case .string(let branch)? = args["branch_id"],
                  case .string(let turn)? = args["turn_id"] else { return error("invalid") }
            let key = key(session, branch), id = string("request_id")
            guard let at = turns(key).firstIndex(where: { $0.id == turn }) else { return error("not_found") }
            if commands[id] == nil {
                commands[id] = "copy-\(commands.count + 1)"
                history[commands[id]!] = Array(history[key]!.prefix(at + 1))
            }
            return commandReceipt(id)
        case "command_status":
            if let onCommand { return onCommand(asked) }
            return commands[string("request_id")] == nil ? error("not_found") : commandReceipt(string("request_id"))
        default: return error("invalid")
        }
    }

    private func commandReceipt(_ id: String) -> [String: JSONValue] {
        ["type": "command_receipt", "request_id": .string(id), "name": "fork_conversation", "result": ["session_id": .string(commands[id]!)]]
    }

    private func ticket(_ row: Row) -> [String: JSONValue] {
        row.ticket.merging(["type": "ticket", "state": .string(row.state), "actions": actions.map(JSONValue.array) ?? .null, "library": library ?? .null, "titles": titles ?? .null]) { $1 }
    }

    private func receipt(_ id: String) -> [String: JSONValue] {
        let row = rows[id]!
        return ["type": "receipt", "turn_id": .string(id), "session_id": .string(row.session), "branch_id": .string(branch(row.key)), "status": .string(row.state),
                "revision": .number(Double(row.final!)), "reply_id": row.state == "completed" ? .string(turnID(row.key, row.final! - 1)) : .null]
    }
}

@MainActor
final class FakeSocket: DirectSocket {
    private weak var hub: FakeHub?
    var profile = ""
    private var iterator: AsyncThrowingStream<Data, any Error>.AsyncIterator
    private let inbox: AsyncThrowingStream<Data, any Error>.Continuation
    private(set) var isOpen = true
    /// Can still deliver after BT closes it.
    nonisolated(unsafe) var lingers = false

    /// Without a hub, nothing sent is ever answered.
    init(hub: FakeHub?) {
        self.hub = hub
        let (stream, continuation) = AsyncThrowingStream<Data, any Error>.makeStream()
        iterator = stream.makeAsyncIterator()
        inbox = continuation
    }

    func push(_ data: Data) { inbox.yield(data) }
    func send(_ text: String) async throws {
        guard isOpen else { throw DirectChannel.Lost() }
        try hub?.answer(text, on: self)
    }
    func receive() async throws -> Data {
        nonisolated(unsafe) var reading = iterator
        guard let data = try await reading.next() else { throw DirectChannel.Lost() }
        return data
    }
    nonisolated func close() {
        if !lingers { inbox.finish(throwing: DirectChannel.Lost()) }
        Task { @MainActor in isOpen = false }
    }
}

/// The runtime on this Mac. Each start plays the next script; `hold` keeps a turn open until it's interrupted.
@MainActor
final class FakeRuntime: DirectRuntime {
    var starts: Int { bodies.count }
    var bodies: [[String: JSONValue]] = []
    var scripts: [[RuntimeFrame]] = []
    var hold = false, crash = false
    /// An interrupted turn goes on until `finish`.
    var stopsSlowly = false
    var ready = true
    var limited = false
    var signedOut: Set<String> = []
    var refreshes: [Bool] = []
    var capabilities: ProviderCapabilities?
    /// What the runtime says against a temporary chat, by provider.
    var temporaryProblems: [String: String] = [:]
    var listsNoModels: Set<String> = []
    var extraModels: [RuntimeModel] = []
    var onReport: (() async -> Void)?
    var fit = RuntimeFit(fits: true, needed: 1, window: 2)
    var interrupts = 0
    var answers: [String: String] = [:]
    var onStart: (() -> Void)?
    /// The turns `hold` keeps open, oldest first.
    private var open: [(id: String, stream: AsyncThrowingStream<RuntimeFrame, any Error>.Continuation)] = []

    static func ended(_ body: [String: JSONValue] = [:]) -> RuntimeFrame {
        RuntimeFrame(.ended, id: "t", body: ["status": "completed", "text": "Hello!", "native_ref": "native-1"].merging(body) { $1 })
    }
    static func delta(_ text: String) -> RuntimeFrame { RuntimeFrame(.delta, id: "t", body: ["text": .string(text)]) }

    func report(on provider: String, refresh: Bool) async throws -> RuntimeReport {
        refreshes.append(refresh)
        await onReport?()
        let ready = ready && !signedOut.contains(provider)
        return RuntimeReport(status: ProviderStatus(
            key: provider, installed: true, version: "1", signedIn: ready, accountLabel: nil, status: !ready ? "error" : limited ? "limited" : "ready",
            resetAt: nil, message: ready ? nil : "Claude is signed out."
        ), models: ready && !listsNoModels.contains(provider) ? [
            RuntimeModel(id: "opus", name: "Opus", isDefault: true, efforts: ["low", "high", "max"], context: nil),
            RuntimeModel(id: "sonnet", name: "Sonnet", isDefault: false, efforts: ["low", "high"], context: nil),
        ] + extraModels : nil, capabilities: capabilities, temporaryProblem: temporaryProblems[provider])
    }

    var fitted: [[String: JSONValue]] = [], compacted: [[String: JSONValue]] = []
    /// Holds each compaction until it's called.
    var onCompact: (() async throws -> Void)?
    var compactAnswer: [String: JSONValue] = [:]
    func compact(_ body: [String: JSONValue]) async throws -> [String: JSONValue] { compacted.append(body); try await onCompact?(); return compactAnswer }

    var onFit: (() async -> Void)?
    func fit(_ body: [String: JSONValue]) async throws -> RuntimeFit { fitted.append(body); await onFit?(); return fit }

    func run(id: String, body: [String: JSONValue]) async throws -> AsyncThrowingStream<RuntimeFrame, any Error> {
        bodies.append(body)
        onStart?()
        let (stream, continuation) = AsyncThrowingStream<RuntimeFrame, any Error>.makeStream()
        for frame in scripts.isEmpty ? [Self.delta("Hel"), Self.delta("lo")] + (hold || crash ? [] : [Self.ended()]) : scripts.removeFirst() {
            continuation.yield(frame)
        }
        if hold { open.append((id, continuation)) } else if crash { continuation.finish(throwing: DirectChannel.Lost()) } else { continuation.finish() }
        return stream
    }

    func interrupt(id: String) async {
        interrupts += 1
        guard !stopsSlowly else { return }
        finish(Self.ended(["status": "interrupted", "text": "Hel"]), turn: id)
    }
    func answerTool(id: String, ok: Bool, content: String) async { answers[id] = "\(ok) \(content)" }
    /// Answers to permission questions, in order.
    var permissions: [String] = []
    func answerPermission(id: String, allow: Bool, reason: String?, always: Bool) async {
        permissions.append("\(id) \(allow) \(reason ?? "-")\(always ? " always" : "")")
    }
    /// A piece of a reply that `hold` keeps open. Without a turn, the oldest one's.
    func push(_ frame: RuntimeFrame, turn: String) { open.first { $0.id == turn }?.stream.yield(frame) }
    func say(_ text: String, turn: String? = nil) { open.first { turn == nil || $0.id == turn }?.stream.yield(Self.delta(text)) }
    func finish(_ frame: RuntimeFrame, turn: String? = nil) {
        guard let index = open.firstIndex(where: { turn == nil || $0.id == turn }) else { return }
        let stream = open.remove(at: index).stream
        stream.yield(frame)
        stream.finish()
    }
}

/// Ends a wait that would never end. Other tests can keep the main actor busy for seconds, so no healthy
/// step may race a shorter limit.
private let hangGuard = Duration.seconds(60)

@MainActor
final class DirectSetup {
    let hub = FakeHub()
    let provider = FakeRuntime()
    let root = FileManager.default.temporaryDirectory.appendingPathComponent("BT direct \(UUID().uuidString)", isDirectory: true)
    let url = URL(string: "ws://127.0.0.1:8081/runtime/v1/ws")!
    let module = DirectReadModule()
    var settled: [DirectTurnCoordinator.Settled] = []
    let claude = ModelChoice(provider: "claude", model: "opus", effort: "high")
    var backoff: [Duration] = [.milliseconds(20)]
    var store: PendingTurnStore { PendingTurnStore(root: root.appendingPathComponent("BT Dev")) }
    var records: [PendingTurn] { ((try? store.load()) ?? []).compactMap(\.record) }
    var pending: PendingTurn? { records.first }
    var history: [(role: String, text: String)] { hub.history["s-1"] ?? [] }

    /// A new one is a new launch of the app: only the files carry over.
    func coordinator() throws -> DirectTurnCoordinator {
        let hub = hub
        let made = DirectTurnCoordinator(
            runtime: provider, dispatcher: LocalToolDispatcher(modules: [module]),
            profile: try RuntimeProfile.resolve(bundleID: "com.diamondjdev.bt.dev", support: root),
            channel: DirectChannel(timeout: hangGuard) { hub.connect($0) }, backoff: backoff
        )
        made.onSettled = { [weak self] in self?.settled.append($1) }
        return made
    }

    func connected() async throws -> DirectTurnCoordinator {
        let made = try coordinator()
        made.use(server: url)
        try await eventually { made.isConnected }
        return made
    }
}

extension DirectTurnCoordinator {
    /// For tests with one turn or one problem.
    var active: Active? { turns.compactMap(\.active).first }
    func active(in sessionID: String) -> Active? { turns.compactMap(\.active).first { $0.sessionID == sessionID } }
    var conflict: String? { problems.first?.reason }
    func cancel() async { for turn in turns { await cancel(turn.requestID) } }
    func discard() async { for problem in problems { await discard(problem.requestID) } }
}

@MainActor
final class DirectReadModule: ToolModule {
    let id = "calendar"
    let snapshot: String? = nil
    let tools = [ToolDefinition(name: "calendar_list_events", description: "List.")]
    var calls = 0
    func call(_ name: String, arguments: Data) async throws -> String { calls += 1; return "Events: none." }
}

@MainActor
func eventually(_ condition: @MainActor () -> Bool) async throws {
    let deadline = ContinuousClock.now + hangGuard
    while !condition() {
        guard ContinuousClock.now < deadline else { throw DirectChannel.Lost() }
        try await Task.sleep(for: .milliseconds(5))
    }
}

@MainActor
@Suite struct DirectTurnTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }

    @Test func theModelHearsWhatBTAlreadyDid() async throws {
        let direct = try await setup.connected()
        hub.history["s-1"] = [("user", "Hi"), ("bt", "Hello")]
        let done: JSONValue = ["id": "a-1", "kind": "ledger", "summary": "Move Gym", "state": "succeeded", "outcome": .null, "branch_id": "b-1"]
        hub.actions = [done]
        #expect(try await direct.place(in: "s-1").actions == [done])
        var measured: JSONValue?
        provider.onFit = { [provider] in measured = provider.fitted.last?["actions"] }
        try await direct.send(sessionID: "s-1", revision: 2, choice: setup.claude, text: "Again", actions: [done])
        #expect(measured == [done] && provider.bodies.first?["actions"] == [done])
    }

    @Test func framesMatchTheSharedFixture() throws {
        struct Fixture: Decodable { struct Exchange: Decodable { let name: String, send: JSONValue, receive: JSONValue }; let exchanges: [Exchange] }
        let root = URL(fileURLWithPath: #filePath).pathComponents.dropLast(5).joined(separator: "/")
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: URL(fileURLWithPath: root + "/server/tests/fixtures/direct/v2.json")))
        let ours: [String: DirectRequest] = [
            "hello": .hello(profileID: "mac-dev-1"),
            "begin a branch": .begin(
                sessionID: "session-1", branchID: "main", requestID: "req-6", revision: 0, provider: "claude", text: "Hello again", fork: DirectFork(turnID: nil)
            ),
            "begin with a file that isn't there": .begin(
                sessionID: "session-1", branchID: "main", requestID: "req-7", revision: 3, provider: "claude", text: "Look", attachmentIDs: ["file-1"]
            ),
            "read": .read(turnID: "turn-3", at: 1, count: 1, textOffset: 0), "status of a branch": .sessionStatus(sessionID: "session-1", branchID: "main"),
            "begin a new conversation": .begin(sessionID: "", branchID: "main", requestID: "req-1", revision: 0, provider: "claude", text: "Hello"),
            "finish": .finish(
                turnID: "turn-1", revision: 1, status: "completed", text: "Hi there", nativeRef: "native-1",
                steps: [SavedStep(kind: "reasoning"), SavedStep(kind: "tool", name: "memory_search", worked: false)]
            ),
            "cancel": .cancel(turnID: "turn-2"), "status of a request": .requestStatus(requestID: "req-1"),
            "status of a conversation": .sessionStatus(sessionID: "session-1"),
            "first sync": .sync(epoch: "", after: 0), "status of a command": .commandStatus(requestID: "cmd-1"),
            "library": .library(turnID: "turn-3", tool: "memory_search", args: ["query": "zebra"]),
            "command": .command(requestID: "cmd-1", name: "example", args: ["note": "Hi"]),
        ]
        var checked = 0
        for exchange in fixture.exchanges {
            let reply = try JSONDecoder().decode(DirectReply.self, from: JSONEncoder().encode(exchange.receive))
            if let request = ours[exchange.name] { #expect(request.json == exchange.send); checked += 1 }
            switch exchange.name {
            case "hello": #expect(reply == .ready(profileID: "mac-dev-1", claudeModels: ["claude-new-1": ["images": ["bytes": 7_500_000, "tokens": 4784], "summaries": true]]))
            case "begin again, resuming":
                guard case .ticket(let ticket) = reply else { Issue.record("not a ticket"); break }
                #expect(ticket.branchID == "main" && ticket.resumeRef == "native-1" && ticket.seenRevision == 2 && ticket.history.count == 3 && ticket.library == "About: Hello And now?")
            case "finish", "cancel": if case .receipt = reply {} else { Issue.record("not a receipt") }
            case "begin a branch":
                guard case .ticket(let ticket) = reply else { Issue.record("not a ticket"); break }
                #expect(ticket.branchID == "branch-2" && ticket.revision == 1 && ticket.resumeRef == nil)
            case "read": #expect(reply == .read("[message 1] Pilot: Hello again\n(This is the start of the conversation.)"))
            case "library": #expect(reply == .read("No stored memory matches zebra."))
            case "status of a request", "status of a conversation", "status of a branch": if case .status = reply {} else { Issue.record("not a status") }
            case "first sync":
                guard case .changes(let page) = reply else { Issue.record("not changes"); break }
                #expect(page.epoch == "epoch-1" && page.seq == 4 && page.reset && !page.more && !page.live)
                #expect(page.entries.map(\.id) == ["session-1/main", "session-1/branch-2"] && page.entries.first?.revision == 3)
            case "command", "status of a command":
                #expect(reply == .commandReceipt(DirectCommandReceipt(requestID: "cmd-1", name: "example", result: ["noted": "Hi"])))
            case "unsupported version":
                // Sent in the asker's version, so an app of any version can read why.
                #expect(reply == .error(DirectRefusal(code: "unsupported_version", message: "This server speaks version 2.")))
            case "busy": #expect(reply == .error(DirectRefusal(code: "busy", message: "Another reply is still open in this conversation.", revision: 1)))
            default: break
            }
        }
        #expect(checked == ours.count)
        // Finish needs the key even without a reference, and whole numbers must not gain a decimal point.
        let sent = String(decoding: try JSONEncoder().encode(DirectRequest.finish(turnID: "t", revision: 3, status: "failed", text: "", nativeRef: nil).json), as: UTF8.self)
        #expect(sent.contains(#""native_ref":null"#) && sent.contains(#""revision":3"#) && !sent.contains("3.0"))
        #expect(!sent.contains("steps"))  // a server from before steps would refuse the reply
    }

    @Test func aTurnIsReservedRunAndSavedOnce() async throws {
        let turns = try await setup.connected()
        var seen: [String] = []
        turns.onActivity = { seen.append($0.text) }
        var stage: PendingTurn?
        provider.onStart = { stage = setup.pending }
        let outcome = try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi", context: "Tuesday")
        #expect(outcome.status == "completed" && outcome.text == "Hello!" && outcome.revision == 2 && outcome.sessionID == "s-1")
        #expect(setup.history.map(\.role) == ["user", "bt"] && seen == ["", "Hel", "Hello"])
        #expect(stage?.reserved?.turnID == "turn-1" && setup.pending == nil && turns.active == nil)
        let body = try #require(provider.bodies.first)
        #expect(body["provider"] == "claude" && body["model"] == "opus" && body["effort"] == "high" && body["context"] == "Tuesday")
        #expect(body["session_id"] == "s-1" && body["revision"] == 1 && body["seen_revision"] == 0 && body["resume_ref"] == .null)
        // The Python tests read the same frame.
        #expect(try Set(body.keys) == Set(CompanionServiceTests.fixture("start").keys).union(["context"]))
        guard case .array(let offered)? = body["tools"] else { Issue.record("no tools"); return }
        #expect(offered.first == ["name": "calendar_list_events", "description": "List.", "parameters": ToolDefinition.noParameters])
        let names = offered.compactMap { tool -> JSONValue? in if case .object(let fields) = tool { fields["name"] } else { nil } }
        #expect(names == ["calendar_list_events", "draft_skill", "propose_skill_deletion", "memory_search", "memory_read", "load_skill", "memory_write", "draft_schedule", "list_schedules", "set_schedule"])

        _ = try await turns.send(sessionID: "s-1", revision: 2, choice: setup.claude, text: "Again")
        #expect(provider.bodies[1]["resume_ref"] == "native-1" && provider.bodies[1]["seen_revision"] == 2)
    }

    @Test func lostAcknowledgementAcrossRestart() async throws {
        let first = try await setup.connected()
        hub.dropReplyTo = "finish"
        hub.isUp = false  // stays away once the connection drops
        let outcome = try await first.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        #expect(outcome.text == "Hello!" && outcome.revision == nil)
        let kept = try #require(setup.pending)
        #expect(kept.result == .init(status: "completed", text: "Hello!", nativeRef: "native-1"))
        first.use(server: nil)

        hub.isUp = true
        let second = try setup.coordinator()
        second.use(server: setup.url)
        try await eventually { setup.pending == nil }
        #expect(provider.starts == 1)
        #expect(setup.history.map(\.role) == ["user", "bt"])
        #expect(setup.pending == nil)
        #expect(setup.settled == [.saved(sessionID: "s-1")] && hub.count("finish") == 2)
    }

    @Test func offlineBeforeStart() async throws {
        hub.isUp = false
        let turns = try setup.coordinator()
        turns.use(server: setup.url)
        await #expect(throws: DirectTurnCoordinator.Failure.offline) {
            try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        }
        await #expect(throws: DirectTurnCoordinator.Failure.offline) { try await turns.choice(for: "claude") }
        #expect(provider.starts == 0 && setup.pending == nil && hub.received.isEmpty)
    }

    @Test func aLostTicketIsFoundAgainAndStartedOnce() async throws {
        let turns = try await setup.connected()
        hub.dropReplyTo = "begin"
        let outcome = try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        #expect(outcome.status == "completed" && provider.starts == 1 && hub.count("begin") == 1)
        #expect(setup.history.map(\.role) == ["user", "bt"] && setup.pending == nil)
    }

    @Test(arguments: ["begin", "finish"])
    func aLateAnswerIsNotTakenForAnother(type: String) async throws {
        let turns = try await setup.connected()
        hub.delayReplyTo = type
        let outcome = try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        try await eventually { setup.pending == nil }
        #expect(outcome.text == "Hello!" && provider.starts == 1 && setup.history.map(\.text) == ["Hi", "Hello!"])
        #expect(hub.count("begin") == 1 && hub.count("finish") == (type == "finish" ? 2 : 1))
        // The answers still line up with the questions.
        let next = try await turns.send(sessionID: "s-1", revision: 2, choice: setup.claude, text: "More")
        #expect(next.revision == 4 && provider.starts == 2)
    }

    @Test(.timeLimit(.minutes(1)))
    func aServerThatNeverAnswersIsGivenUp() async throws {
        let socket = FakeSocket(hub: nil)
        let channel = DirectChannel(timeout: .milliseconds(10)) { _ in socket }
        await #expect(throws: DirectChannel.Lost.self) { try await channel.connect(to: setup.url, profileID: "p") }
        try await eventually { !socket.isOpen }
        #expect(!channel.isReady)
    }

    /// `bt/llm/claude_models.py` reads the file, strictly: a number there has to be a whole one.
    @Test func theServersModelListIsKeptForTheRuntime() async throws {
        let file = setup.root.appendingPathComponent("BT Dev/companion/claude-models.json")
        hub.claudeModels = ["claude-new-1": ["images": ["bytes": 7_500_000, "tokens": 4784], "summaries": true]]
        let turns = try setup.coordinator()
        var changes = 0
        turns.onModels = { changes += 1 }
        turns.use(server: setup.url)
        try await eventually { turns.isConnected && changes == 1 }
        let kept = #"{"claude-new-1":{"images":{"bytes":7500000,"tokens":4784},"summaries":true}}"#
        #expect(try String(contentsOf: file, encoding: .utf8) == kept)

        // The same list again, then a server that sends none.
        for models in [hub.claudeModels, nil] {
            hub.claudeModels = models
            let before = hub.count("hello")
            hub.goDown()
            hub.isUp = true
            try await eventually { hub.count("hello") > before && turns.isConnected }
            #expect(try String(contentsOf: file, encoding: .utf8) == kept && changes == 1)
        }
    }

    /// A reconnect that looked just before a send began must not settle, and so cancel, the turn being sent.
    @Test func aReconnectLeavesATurnThatJustStarted() async throws {
        let turns = try await setup.connected()
        let sending = Task { try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        // The second hop puts this after the send's own look for a leftover turn. Holding the main actor then
        // queues the send's next step first, so the reconnect looks before it and acts after it.
        let reconnecting = Task {
            await Task { usleep(100_000); try? await turns.reconnect() }.value
        }
        #expect(try await sending.value.revision == 2)
        await reconnecting.value
        #expect(hub.rows["turn-1"]?.state == "completed" && hub.count("cancel") == 0 && hub.count("status") == 0)
    }

    /// Firefly answered hello, but the connection went before `connect` could act on the answer.
    @Test func aConnectionThatWentWithItsHelloIsNotReady() async throws {
        @MainActor final class Socket: DirectSocket {
            var onHello: (() -> Void)?
            func send(_ text: String) async throws {}
            func receive() async throws -> Data {
                guard let onHello else { throw DirectChannel.Lost() }
                self.onHello = nil
                onHello()
                return Data(#"{"v":1,"type":"ready","profile_id":"p","providers":[]}"#.utf8)
            }
            nonisolated func close() {}
        }
        let socket = Socket()
        let channel = DirectChannel(timeout: hangGuard) { _ in socket }
        // Holding the main actor queues the answer first, so the close lands between it and `connect`.
        socket.onHello = { Task { usleep(100_000); Task { channel.close() } } }
        await #expect(throws: DirectChannel.Lost.self) { try await channel.connect(to: setup.url, profileID: "p") }
        #expect(!channel.isReady)
    }

    @Test func aBeginThatNeverArrivedStartsNothing() async throws {
        let turns = try await setup.connected()
        hub.dropRequest = "begin"
        await #expect(throws: DirectTurnCoordinator.Failure.offline) {
            try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        }
        #expect(provider.starts == 0 && setup.pending == nil && setup.history.isEmpty)
    }

    /// The reply to begin was lost and so was the app, before it could ask again.
    @Test(arguments: [true, false])
    func aRestartNeverStartsAReservedTurn(reserved: Bool) async throws {
        let first = try await setup.connected()
        if reserved { hub.dropReplyTo = "begin" } else { hub.dropRequest = "begin" }
        hub.isUp = false
        await #expect(throws: DirectTurnCoordinator.Failure.unsure) {
            try await first.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        }
        #expect(setup.pending?.reserved == nil && setup.pending != nil)
        first.use(server: nil)
        hub.isUp = true
        let second = try await setup.connected()
        try await eventually { setup.pending == nil }
        #expect(provider.starts == 0 && hub.rows.values.allSatisfy { $0.state == "cancelled" })
        #expect(setup.settled == [reserved ? .closed(sessionID: "s-1") : .neverSent(sessionID: "", text: "Hi", files: [], edit: nil)])
        _ = second
    }

    @Test func aCrashBeforeFinishIsClosedWithoutAnotherStart() async throws {
        let first = try await setup.connected()
        provider.hold = true
        let sending = Task { try await first.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        try await eventually { first.active?.text == "Hello" }
        first.use(server: nil)  // that process is gone; its record isn't
        let second = try await setup.connected()
        try await eventually { setup.pending == nil }
        #expect(provider.starts == 1 && setup.history.map(\.role) == ["user"] && hub.rows["turn-1"]?.state == "cancelled")
        #expect(setup.settled == [.closed(sessionID: "s-1")] && second.conflict == nil)
        sending.cancel()
    }

    @Test func aLongOutageFinishesHereAndSavesLater() async throws {
        let turns = try await setup.connected()
        provider.hold = true
        let sending = Task { try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        try await eventually { turns.active?.text == "Hello" }
        hub.goDown()
        provider.finish(FakeRuntime.ended())
        let outcome = try await sending.value
        #expect(outcome.text == "Hello!" && outcome.revision == nil && setup.pending != nil)
        await #expect(throws: DirectTurnCoordinator.Failure.offline) {
            try await turns.send(sessionID: "s-1", revision: 1, choice: setup.claude, text: "More")
        }
        #expect(provider.starts == 1)
        hub.isUp = true
        try await eventually { setup.pending == nil }
        #expect(setup.history.map(\.text) == ["Hi", "Hello!"])
        provider.hold = false
        #expect(try await turns.send(sessionID: "s-1", revision: 2, choice: setup.claude, text: "More").status == "completed")
    }

    @Test func repeatedCancelEndsTheTurnOnce() async throws {
        let turns = try await setup.connected()
        provider.hold = true
        let sending = Task { try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        try await eventually { turns.active?.text == "Hello" }
        await #expect(throws: DirectTurnCoordinator.Failure.busy) {
            try await turns.send(sessionID: "s-1", revision: 1, choice: setup.claude, text: "Two")
        }
        async let one: Void = turns.cancel()
        async let two: Void = turns.cancel()
        _ = await (one, two)
        let outcome = try await sending.value
        await turns.cancel()
        #expect(outcome.status == "interrupted" && provider.interrupts == 1 && provider.starts == 1)
        #expect(hub.rows["turn-1"]?.state == "interrupted" && setup.history.map(\.role) == ["user"] && setup.pending == nil)
    }

    @Test func aRuntimeCrashIsOneFailedTurn() async throws {
        let turns = try await setup.connected()
        provider.crash = true
        let outcome = try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        #expect(outcome.status == "failed" && hub.rows["turn-1"]?.reply == "Hello" && setup.history.count == 1 && setup.pending == nil)
    }

    @Test(arguments: ["usage_limit", "auth"])
    func aFailureNeverSwitchesProviders(code: String) async throws {
        let turns = try await setup.connected()
        provider.scripts = [[FakeRuntime.ended(["status": "failed", "code": .string(code), "message": "No.", "text": "", "native_ref": .null, "reset_at": 1_900_000_000])]]
        let outcome = try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        #expect(outcome.status == "failed" && outcome.code == code && outcome.message == "No." && outcome.resetAt == Date(timeIntervalSince1970: 1_900_000_000))
        #expect(provider.starts == 1 && hub.count("begin") == 1 && setup.pending == nil)
    }

    @Test func aDeadReferenceIsRetriedOnceWithoutIt() async throws {
        let turns = try await setup.connected()
        _ = try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        hub.library = "coffee: black"
        hub.titles = "desk: oak"
        let dead = FakeRuntime.ended(["status": "failed", "code": "resume_failed", "text": "", "native_ref": .null])
        provider.scripts = [[dead], [FakeRuntime.ended(["native_ref": "native-2"])]]
        #expect(try await turns.send(sessionID: "s-1", revision: 2, choice: setup.claude, text: "Again").status == "completed")
        #expect(provider.starts == 3 && provider.bodies[2]["resume_ref"] == .null && provider.bodies[2]["seen_revision"] == 0)
        #expect(hub.count("begin") == 2 && hub.count("finish") == 2)
        // The titles go to each new session once.
        #expect(provider.bodies[1]["library"] == "coffee: black" && provider.bodies[2]["library"] == "coffee: black desk: oak")

        provider.scripts = [[dead], [dead]]
        #expect(try await turns.send(sessionID: "s-1", revision: 4, choice: setup.claude, text: "More").status == "failed")
        #expect(provider.starts == 5)
    }

    @Test func aReadToolRunsThroughTheGrants() async throws {
        let turns = try await setup.connected()
        func call(_ id: String, _ name: String) -> RuntimeFrame {
            RuntimeFrame(.toolRequest, id: id, body: ["turn": "t", "name": .string(name), "arguments": [:]])
        }
        provider.scripts = [[call("c1", "calendar_list_events"), call("c2", "calendar_delete_event")]]
        provider.hold = true
        let sending = Task { try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        try await eventually { provider.answers.count == 2 }
        #expect(provider.answers["c1"] == "true Events: none." && provider.answers["c2"]?.hasPrefix("false") == true && setup.module.calls == 1)
        provider.finish(FakeRuntime.ended())
        _ = try await sending.value
    }

    @Test func theModelHearsAndUsesFireflysMemoriesAndSkills() async throws {
        let turns = try await setup.connected()
        func call(_ id: String, _ name: String, _ arguments: JSONValue) -> RuntimeFrame {
            RuntimeFrame(.toolRequest, id: id, body: ["turn": "t", "name": .string(name), "arguments": arguments])
        }
        let fact: JSONValue = ["name": "tea", "description": "Drinks tea.", "body": "Green.", "type": "user"]
        var saved: [[String: JSONValue]] = []
        hub.library = "coffee: black"
        hub.titles = "desk: oak"
        hub.onCommand = { saved.append($0); return ["type": "command_receipt", "request_id": $0["request_id"]!, "name": "save_memory", "result": ["memory_id": "tea"]] }
        provider.scripts = [[
            call("c1", "memory_search", ["query": "coffee"]), call("c2", "load_skill", [:]), call("c3", "memory_write", fact),
            call("c4", "memory_write", ["name": "tea", "description": "Drinks tea.", "body": "", "type": "secret"]),
        ]]
        provider.hold = true
        let sending = Task { try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        try await eventually { provider.answers.count == 4 }
        #expect(provider.bodies.first?["library"] == "coffee: black desk: oak")
        #expect(provider.answers["c1"] == "true opened memory_search" && provider.answers["c2"] == "true opened load_skill")
        #expect(hub.opened.first?["args"] == ["query": "coffee"] && hub.opened.first?["turn_id"] == "turn-1")
        #expect(provider.answers["c3"] == "true Saved as tea." && provider.answers["c4"]?.hasPrefix("false") == true)
        #expect(saved.count == 1 && saved.first?["name"] == "save_memory" && saved.first?["args"] == fact)
        provider.finish(FakeRuntime.ended())
        _ = try await sending.value
    }

    /// A save is never sent twice: a lost answer is asked for.
    @Test func aSaveWhoseAnswerWasLostIsAskedAbout() async throws {
        let turns = try await setup.connected()
        hub.onCommand = { ["type": "command_receipt", "request_id": $0["request_id"]!, "name": "save_memory", "result": ["memory_id": "tea"]] }
        hub.dropReplyTo = "command"
        provider.scripts = [[RuntimeFrame(.toolRequest, id: "c1", body: [
            "turn": "t", "name": "memory_write", "arguments": ["name": "tea", "description": "Drinks tea.", "body": ""],
        ])]]
        provider.hold = true
        let sending = Task { try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        try await eventually { !provider.answers.isEmpty }
        #expect(provider.answers["c1"] == "true Saved as tea." && hub.count("command") == 1 && hub.count("command_status") == 1)
        provider.finish(FakeRuntime.ended())
        _ = try await sending.value
    }

    @Test func aChangedConversationKeepsNothingPending() async throws {
        hub.history["s-1"] = [("user", "x"), ("bt", "y"), ("user", "z")]
        let turns = try await setup.connected()
        #expect(try await turns.place(in: "s-1").revision == 3)
        await #expect(throws: DirectTurnCoordinator.Failure.changed) {
            try await turns.send(sessionID: "s-1", revision: 2, choice: setup.claude, text: "Hi")
        }
        #expect(provider.starts == 0 && setup.pending == nil && setup.history.count == 3)
    }

    @Test func aConflictKeepsTheReplyUntilTheOwnerDiscardsIt() async throws {
        let turns = try await setup.connected()
        hub.refuse = ("finish", "conflict")
        let outcome = try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        #expect(outcome.revision == nil && turns.conflict != nil && setup.pending?.result?.text == "Hello!")
        hub.refuse = ("finish", "conflict")
        await #expect(throws: DirectTurnCoordinator.Failure.self) {
            try await turns.send(sessionID: "s-1", revision: 1, choice: setup.claude, text: "More")
        }
        #expect(provider.starts == 1)
        await turns.discard()
        #expect(setup.pending == nil && turns.conflict == nil && hub.rows["turn-1"]?.state == "cancelled")
        #expect(try await turns.send(sessionID: "s-1", revision: 1, choice: setup.claude, text: "More").status == "completed")
    }

    /// Another Mac can delete the chat while its reply is on the way.
    @Test func aReplyToADeletedChatIsDroppedAndHoldsNothingUp() async throws {
        let turns = try await setup.connected()
        hub.refuse = ("finish", "not_found")
        let outcome = try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        #expect(outcome.revision == nil && turns.conflict == nil && setup.pending == nil)
    }

    @Test func anotherProfileOrHubNeverTouchesTheRecord() async throws {
        let first = try await setup.connected()
        hub.dropReplyTo = "finish"
        hub.isUp = false
        _ = try await first.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        first.use(server: nil)
        hub.isUp = true
        let kept = try #require(setup.pending)

        let elsewhere = try setup.coordinator()
        elsewhere.use(server: URL(string: "ws://127.0.0.1:9999/runtime/v1/ws")!)
        try await eventually { elsewhere.conflict != nil }
        #expect(setup.pending == kept && hub.count("finish") == 1)
        elsewhere.use(server: nil)

        try FileManager.default.removeItem(at: setup.root.appendingPathComponent("BT Dev/direct/profile-id"))
        let renamed = try setup.coordinator()
        renamed.use(server: setup.url)
        try await eventually { renamed.conflict != nil }
        #expect(setup.pending == kept && hub.count("finish") == 1 && provider.starts == 1)
    }

    @Test func aLostRecordDoesNotLockTheConversation() async throws {
        let first = try await setup.connected()
        provider.hold = true
        let sending = Task { try await first.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        try await eventually { first.active?.text == "Hello" }
        first.use(server: nil)
        try setup.store.clear(#require(setup.pending).requestID)
        provider.hold = false
        let second = try await setup.connected()
        #expect(try await second.send(sessionID: "s-1", revision: 1, choice: setup.claude, text: "Again").status == "completed")
        #expect(hub.rows["turn-1"]?.state == "cancelled")
        sending.cancel()
    }

    @Test func stepsOutliveACrashBeforeTheReplyIsSaved() async throws {
        let first = try await setup.connected()
        provider.scripts = [[
            RuntimeFrame(.activity, id: "t", body: ["step": "reasoning", "item": "a", "text": "private thought"]),
            RuntimeFrame(.activity, id: "t", body: ["step": "file", "kind": "command", "worked": false, "call": "c1"]), FakeRuntime.ended(),
        ]]
        hub.dropRequest = "finish"
        hub.isUp = false
        _ = try await first.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        first.use(server: nil)
        let steps = [SavedStep(kind: "reasoning"), SavedStep(kind: "file", name: "command", worked: false)]
        #expect(setup.pending?.result?.steps == steps)
        let file = setup.root.appendingPathComponent("BT Dev/direct/turns/\(try #require(setup.pending).requestID).json")
        #expect(try !String(contentsOf: file, encoding: .utf8).contains("private thought"))
        hub.isUp = true
        _ = try await setup.connected()
        try await eventually { setup.pending == nil }
        #expect(hub.turns("s-1").last?.steps == steps)
    }

    @Test func aResultFromBeforeStepsStillDecodes() throws {
        let old = Data(#"{"status":"completed","text":"Hello!"}"#.utf8)
        #expect(try JSONDecoder().decode(PendingTurn.Result.self, from: old) == .init(status: "completed", text: "Hello!", nativeRef: nil))
    }

    @Test func savedStepsStayWithinWhatTheServerTakes() {
        #expect(SavedStep.all([]) == nil)
        let long = SavedStep.all([.declined(String(repeating: "🙂", count: 200))] + Array(repeating: .compacted, count: 600))
        #expect(long?.count == 500 && long?.first?.name?.unicodeScalars.count == 128)
        let steps: [ActivityStep] = [
            .tool(id: "", name: "x", worked: nil), .tool(id: "", name: "x", worked: true), .declined("command"),
            .file(id: "", kind: "edit", worked: false), .refused(kind: "command"), .unconfirmed("x"), .compacted, .reasoning(item: "", text: ""),
        ]
        #expect(SavedStep.all(steps)?.compactMap(\.step) == steps)
    }

    @Test func anUnreadableRecordStaysUntilItsDiscardedAndHoldsNothingUp() async throws {
        try setup.store.save(PendingTurn(requestID: "r", hub: "h", profileID: "p", sessionID: "", revision: 0, choice: setup.claude, text: "x"))
        let file = setup.root.appendingPathComponent("BT Dev/direct/turns/r.json")
        #expect(try FileManager.default.attributesOfItem(atPath: file.path)[.posixPermissions] as? Int == 0o600)
        #expect(try FileManager.default.attributesOfItem(atPath: file.deletingLastPathComponent().path)[.posixPermissions] as? Int == 0o700)
        try Data("{".utf8).write(to: file)
        let turns = try await setup.connected()
        #expect(turns.pendingFiles == nil)
        #expect(try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi").status == "completed")
        #expect(turns.problems.map(\.requestID) == ["r"] && turns.problems.first?.sessionID == nil && FileManager.default.fileExists(atPath: file.path))
        await turns.discard("r")
        #expect(turns.problems.isEmpty && !FileManager.default.fileExists(atPath: file.path))
    }

    /// The reply on disk is still wanted, so its open turn must not be cancelled to make room.
    @Test func repliesThatCannotBeReadAtLaunchAreSavedOnceTheyCan() async throws {
        let first = try await setup.connected()
        hub.dropRequest = "finish"
        hub.onRequest["finish"] = { [hub] in hub.isUp = false }
        _ = try await first.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        first.use(server: nil)
        hub.onRequest = [:]
        let folder = setup.root.appendingPathComponent("BT Dev/direct/turns").path
        try FileManager.default.setAttributes([.posixPermissions: 0o300], ofItemAtPath: folder)
        hub.isUp = true
        let second = try await setup.connected()
        #expect(second.problems.count == 1 && second.pendingFiles == nil)
        await #expect(throws: DirectTurnCoordinator.Failure.busy) {
            try await second.send(sessionID: "s-1", revision: 1, choice: setup.claude, text: "More")
        }
        #expect(hub.count("cancel") == 0)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder)
        try await second.reconnect()
        #expect(second.problems.isEmpty && setup.records.isEmpty && setup.history.map(\.text) == ["Hi", "Hello!"])
    }

    /// Another server was set meanwhile, and then the first one's database failed.
    @Test func aReplyIsStillWantedAfterItsServerIsBack() async throws {
        let first = try await setup.connected()
        (hub.refusedTurn, hub.refusedCode) = ("turn-1", "failed")
        _ = try await first.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        first.use(server: URL(string: "ws://127.0.0.1:9999/runtime/v1/ws")!)
        try await eventually { first.conflict != nil }
        first.use(server: setup.url)
        try await eventually { first.isConnected && first.conflict == nil }
        await #expect(throws: DirectTurnCoordinator.Failure.busy) {
            try await first.send(sessionID: "s-1", revision: 1, choice: setup.claude, text: "More")
        }
        #expect(hub.count("cancel") == 0)
        hub.refusedTurn = nil
        try await eventually { setup.records.isEmpty }
        #expect(setup.history.map(\.text) == ["Hi", "Hello!"])
    }

    // MARK: Several at once

    /// Starts a turn in each conversation and waits until both are answering.
    private func two(_ turns: DirectTurnCoordinator) async throws -> (Task<DirectTurnCoordinator.Outcome, any Error>, Task<DirectTurnCoordinator.Outcome, any Error>) {
        for id in ["a", "b"] { hub.history[id] = [("user", "Old"), ("bt", "Reply")] }
        provider.hold = true
        let a = Task { try await turns.send(requestID: "to-a", sessionID: "a", revision: 2, choice: setup.claude, text: "To a") }
        try await eventually { turns.active(in: "a")?.text == "Hello" }
        let b = Task { try await turns.send(requestID: "to-b", sessionID: "b", revision: 2, choice: setup.claude, text: "To b") }
        try await eventually { turns.active(in: "b")?.text == "Hello" }
        return (a, b)
    }

    @Test func twoTurnsFinishOutOfOrder() async throws {
        let turns = try await setup.connected()
        let (a, b) = try await two(turns)
        #expect(setup.records.map(\.requestID) == ["to-a", "to-b"])
        provider.finish(FakeRuntime.ended(["text": "For b"]), turn: "turn-2")
        #expect(try await b.value.revision == 4 && setup.records.map(\.requestID) == ["to-a"])
        #expect(turns.active(in: "a")?.text == "Hello" && turns.active(in: "b") == nil)
        provider.finish(FakeRuntime.ended(["text": "For a"]), turn: "turn-1")
        #expect(try await a.value.revision == 4 && setup.records.isEmpty && turns.turns.isEmpty)
        #expect(hub.history["a"]?.last?.text == "For a" && hub.history["b"]?.last?.text == "For b" && hub.count("cancel") == 0)
    }

    @Test func stoppingOneLeavesTheOther() async throws {
        let turns = try await setup.connected()
        let (a, b) = try await two(turns)
        await turns.cancel("to-a")
        #expect(try await a.value.status == "interrupted" && turns.active(in: "b")?.text == "Hello")
        provider.finish(FakeRuntime.ended(), turn: "turn-2")
        #expect(try await b.value.status == "completed" && provider.interrupts == 1)
    }

    @Test func aRestartSettlesEveryTurn() async throws {
        let first = try await setup.connected()
        let (a, b) = try await two(first)
        hub.history["c"] = [("user", "Old"), ("bt", "Reply")]
        let c = Task { try await first.send(requestID: "to-c", sessionID: "c", revision: 2, choice: setup.claude, text: "To c") }
        try await eventually { first.active(in: "c")?.text == "Hello" }
        hub.goDown()
        for turn in ["turn-1", "turn-2"] { provider.finish(FakeRuntime.ended(), turn: turn) }
        #expect(try await a.value.revision == nil)
        #expect(try await b.value.revision == nil)
        first.use(server: nil)  // the third never ended
        hub.isUp = true
        let second = try await setup.connected()
        try await eventually { setup.records.isEmpty }
        #expect(setup.settled == [.saved(sessionID: "a"), .saved(sessionID: "b"), .closed(sessionID: "c")] && provider.starts == 3)
        #expect(hub.history["a"]?.last?.text == "Hello!" && hub.history["b"]?.last?.text == "Hello!" && second.problems.isEmpty)
        c.cancel()
    }

    @Test func aRefusedReplyHoldsUpOnlyItsOwnConversation() async throws {
        let turns = try await setup.connected()
        let (a, b) = try await two(turns)
        hub.refusedTurn = "turn-1"
        provider.finish(FakeRuntime.ended(), turn: "turn-1")
        #expect(try await a.value.revision == nil && turns.problems.map(\.sessionID) == ["a"])
        await #expect(throws: DirectTurnCoordinator.Failure.blocked(try #require(turns.conflict))) {
            try await turns.send(sessionID: "a", revision: 3, choice: setup.claude, text: "More")
        }
        provider.finish(FakeRuntime.ended(), turn: "turn-2")
        #expect(try await b.value.revision == 4)
        provider.hold = false
        #expect(try await turns.send(sessionID: "b", revision: 4, choice: setup.claude, text: "More").revision == 6)
        #expect(turns.problems.map(\.sessionID) == ["a"] && setup.records.map(\.requestID) == ["to-a"])
    }

    /// The server's own error, which can pass. Closing the connection for it would take every chat offline.
    @Test func aReplyTheServerCannotSaveYetIsTriedAgainAndHoldsUpNobody() async throws {
        let turns = try await setup.connected()
        let (a, b) = try await two(turns)
        (hub.refusedTurn, hub.refusedCode) = ("turn-1", "failed")
        provider.finish(FakeRuntime.ended(), turn: "turn-1")
        #expect(try await a.value.revision == nil)
        provider.finish(FakeRuntime.ended(), turn: "turn-2")
        #expect(try await b.value.revision == 4)
        provider.hold = false
        #expect(try await turns.send(sessionID: "b", revision: 4, choice: setup.claude, text: "More").revision == 6)
        #expect(turns.isConnected && hub.count("hello") == 1 && turns.problems.isEmpty)
        hub.refusedTurn = nil
        try await eventually { setup.records.isEmpty }
        #expect(hub.history["a"]?.last?.text == "Hello!")
    }

    /// A new conversation shows up in the list before this Mac has its ticket, so a message can reach it that early.
    @Test func aTurnThatIsStillStartingIsNotTakenForALostOne() async throws {
        let turns = try await setup.connected()
        provider.hold = true
        var second: Task<DirectTurnCoordinator.Outcome, any Error>?
        hub.onRequest["begin"] = { [hub] in
            hub.onRequest["begin"] = nil
            second = Task { try await turns.send(sessionID: "s-1", revision: 1, choice: setup.claude, text: "Too early") }
        }
        let first = Task { try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        try await eventually { second != nil && (hub.count("status") > 0 || provider.starts > 1) }
        provider.hold = false
        try await eventually { turns.active(in: "s-1")?.text == "Hello" }
        for _ in 0..<2 { provider.finish(FakeRuntime.ended()) }  // the second only when it wrongly started
        await #expect(throws: DirectTurnCoordinator.Failure.busy) { try await second?.value }
        #expect(try await first.value.revision == 2 && hub.count("cancel") == 0)
    }

    /// BT from before several chats could answer at once kept one record.
    @Test(arguments: [true, false])
    func theOldRecordIsMovedAndSettled(readable: Bool) async throws {
        let first = try await setup.connected()
        hub.dropReplyTo = "finish"
        hub.isUp = false
        _ = try await first.send(requestID: "old", sessionID: "", revision: 0, choice: setup.claude, text: "Hi")
        first.use(server: nil)
        let folder = setup.root.appendingPathComponent("BT Dev/direct")
        let old = folder.appendingPathComponent("pending-turn.json")
        try FileManager.default.moveItem(at: folder.appendingPathComponent("turns/old.json"), to: old)
        if !readable { try Data("{".utf8).write(to: old) }
        hub.isUp = true
        let second = try await setup.connected()
        #expect(!FileManager.default.fileExists(atPath: old.path))
        if readable {
            try await eventually { setup.records.isEmpty }
            #expect(setup.settled == [.saved(sessionID: "s-1")] && second.problems.isEmpty)
        } else {
            #expect(second.problems.count == 1)
            await second.discard()
            #expect(try second.problems.isEmpty && setup.store.load().isEmpty)
        }
    }

    @Test func signedOutStopsBeforeAnythingIsReserved() async throws {
        let turns = try await setup.connected()
        #expect(try await turns.choice(for: "claude") == ModelChoice(provider: "claude", model: "opus"))
        provider.ready = false
        await #expect(throws: DirectTurnCoordinator.Failure.refused("Claude is signed out.")) { try await turns.choice(for: "claude") }
        #expect(hub.count("begin") == 0)
    }

    /// Only a turn that works clears a limit without a reset time, so one has to be allowed to try.
    @Test func aLimitedProviderMayStillBeTried() async throws {
        let turns = try await setup.connected()
        provider.limited = true
        #expect(try await turns.choice(for: "claude").provider == "claude")
    }

    @Test func aFolderThatCannotBeUsedDoesNotSpin() async throws {
        let folder = setup.root.appendingPathComponent("BT Dev")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try Data().write(to: folder.appendingPathComponent("direct"))  // a file where the folder goes
        let turns = try setup.coordinator()
        var downs = 0
        turns.onConnection = { if !$0 { downs += 1 } }
        let began = ContinuousClock.now
        turns.use(server: setup.url)
        try await eventually { downs > 4 }
        // Tries are at least 20 ms apart, however slow the machine is.
        #expect(ContinuousClock.now - began >= .milliseconds(80) && hub.received.isEmpty)
        turns.use(server: nil)
    }

    /// This version can't read what that server sends, so each connection ends as soon as it's made.
    @Test func aServerThatDropsEachConnectionIsNotHammered() async throws {
        hub.pages = Array(repeating: ["type": "changes", "v": 2], count: 1000)
        setup.backoff = [.milliseconds(20), .seconds(60)]
        let turns = try setup.coordinator()
        turns.use(server: setup.url)
        try await eventually { hub.count("hello") == 2 }
        try await Task.sleep(for: .milliseconds(200))
        #expect(hub.count("hello") == 2)
        turns.use(server: nil)
    }

    @Test func changingServersNeverLandsOnTheOldOne() async throws {
        let turns = try setup.coordinator()
        let next = URL(string: "ws://127.0.0.1:9999/runtime/v1/ws")!
        turns.use(server: setup.url)
        await Task.yield()
        turns.use(server: next)
        try await eventually { turns.isConnected }
        #expect(hub.urls.last == next)
    }

    @Test func anOlderServerIsNotAskedAgain() async throws {
        hub.version = 1
        let turns = try setup.coordinator()
        turns.use(server: setup.url)
        try await eventually { hub.count("hello") == 1 }
        try await Task.sleep(for: .milliseconds(150))
        #expect(hub.count("hello") == 1 && !turns.isConnected)
    }

    @Test func aServerThatWasUpdatedIsFollowedAgain() async throws {
        hub.version = 1
        let turns = try setup.coordinator()
        var isUp: Bool?
        turns.onConnection = { isUp = $0 }
        turns.use(server: setup.url)
        try await eventually { isUp == false }
        hub.version = 2
        try await turns.reconnect()  // as a send does
        #expect(isUp == true)
        hub.goDown()
        try await eventually { isUp == false }
        hub.isUp = true
        try await eventually { isUp == true && turns.isConnected }
    }

    /// Saved by a version of BT from before branches.
    @Test func aRecordWithoutABranchIsOnTheMainOne() throws {
        let old = #"{"requestID":"r","hub":"h","profileID":"p","sessionID":"s","revision":1,"choice":{"provider":"claude","model":"opus"},"text":"x"}"#
        #expect(try JSONDecoder().decode(PendingTurn.self, from: Data(old.utf8)).branchID == "main")
    }
}
