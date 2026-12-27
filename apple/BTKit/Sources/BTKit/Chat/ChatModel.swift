import Foundation
import Observation

/// Conversation list, history and one streaming socket for the BT pane.
/// The socket opens on the first send and reopens on the next send after it drops.
@MainActor
@Observable
public final class ChatModel {
    static let lostConnection = "Lost connection to BT. Try again."
    static let sendFailed = "Couldn't reach BT. Check the server address and try again."

    /// Setting a new address resets state and reloads the list.
    public var serverAddress = "" {
        didSet {
            guard serverAddress != oldValue else { return }
            reset()
            // Session ids belong to the old server.
            selectedSessionID = nil
            listed = []
            found = nil
            chatLimit = Self.chatPage
            hasLoadedSessions = false
            memories = []
            serverRequests = []
            requestFrames += 1
            if direct == nil { providers = [] }  // or they're this Mac's own
            (pastActivity, ended) = ([:], [:])
            (renames, renameProblem) = ([:], nil)
            isReachable = nil
            files?.forgetServer()
            connectDirect()
            Task { await loadSessions() }
        }
    }

    public var endpoints: ChatEndpoints? { makeEndpoints(serverAddress) }

    /// Whether the server answered last time. Nil until it has been asked.
    public internal(set) var isReachable: Bool?

    /// The server's list, which may still have chats deleted here.
    var listed: [ChatSessionSummary] = []
    /// How many conversations were asked for.
    var chatLimit = ChatModel.chatPage
    var isLoadingChats = false
    /// The one a search opened, which may be too old to be in `sessions`.
    var found: ChatSessionSummary?
    /// Names the owner gave here, each with the feed's revision of the one it replaced.
    var renames: [String: (id: UUID, title: String, after: Int?)] = [:]
    /// Why the last name wasn't kept.
    var renameProblem: (chatID: String, text: String)?
    /// Until then, an empty list doesn't mean there are no conversations.
    private(set) var hasLoadedSessions = false
    /// The server's memory index, for "BT remembers".
    public private(set) var memories: [ServerMemory] = []
    public var selectedSessionID: String? {
        didSet {
            // A new chat getting its id is still the same conversation.
            guard selectedSessionID != oldValue, oldValue != nil else { return }
            // The provider frames described the old conversation.
            framed = (nil, nil)
            picked = nil
            notice = nil
        }
    }
    /// Both subscriptions' readiness, for the composer switch.
    public internal(set) var providers: [ProviderStatus] = []
    /// Why another provider answered the last turn; cleared on the next send.
    public internal(set) var notice: String?
    /// The owner's switch, sent with the next message.
    var picked: String?
    /// What each provider said it can do on this Mac. Empty until asked.
    var runtimes: [String: SourceState<RuntimeReport>] = [:]
    var selection: ModelSelection
    var contexts: ContextReadings
    let permissions: ChatPermissions
    @ObservationIgnored var providerLoads = 0
    /// Which load each provider's report came from.
    @ObservationIgnored var shownLoads: [String: Int] = [:]
    let defaults: UserDefaults?
    /// The last message, when a usage limit is why it got no answer.
    var limited: (provider: String, text: String, files: [ChatFile])?
    /// The provider and fallback note from the last session or done frame.
    var framed: (provider: String?, fallbackFrom: String?) = (nil, nil)
    /// The conversation's provider; nil for a new chat until the server names its default.
    public var provider: String? { picked ?? framed.provider ?? currentSummary?.provider }
    public var fallbackFrom: String? {
        if picked != nil { return nil }
        return framed.provider != nil ? framed.fallbackFrom : currentSummary?.fallbackFrom
    }

    /// The end of the conversation, without gaps.
    public internal(set) var turns: [ChatTurn] = []
    /// Whether there may be messages before the first of `turns`.
    var hasEarlier = false
    var isLoadingEarlier = false
    /// The message to scroll to. The thread clears it.
    var target: String?
    /// The branch on screen. Nil until the server has named it.
    public internal(set) var branchID: String?
    public var draft = "" { didSet { if draft != oldValue { draftChanged() } } }
    var draftFiles: [ChatFile] = [] { didSet { if draftFiles != oldValue { saveDraft() } } }
    /// This Mac's copies and uploads. Nil where turns run on the server, which take no files.
    let files: ComposerFiles?
    /// How many drops or pastes are being read. Their files aren't on the draft yet.
    var readingFiles = 0
    /// Why the last file couldn't be attached.
    var attachProblem: String?
    @ObservationIgnored var savingDraft: Task<Void, Never>?
    /// Every chat's queued message. Nil where turns run on the server.
    let followUps: FollowUps?
    /// What was in the box before the queued message was moved there to change it.
    var draftBeforeFollowUp: ChatDraft?
    /// Chat's draft while Inbox borrows the box.
    var draftBeforeVisit: ChatDraft?
    /// The message the draft will replace, on a new branch.
    public internal(set) var editing: ChatTurn?
    /// What was in the box before that.
    var draftBeforeEdit = ChatDraft()
    var isCopying = false
    /// The replies running on this Mac, oldest first, whichever conversations they're in.
    var replies: [Reply] = []
    /// How replies ended while another chat was open. Opening theirs clears it, and so does a restart.
    var ended: [String: EndedReply] = [:]
    /// The text so far of a reply that the server runs, over the socket.
    private var socketText: String? {
        didSet { if (socketText != nil) != isSocketAnswering { isSocketAnswering.toggle() } }
    }
    private var isSocketAnswering = false
    /// Non-nil while a reply arrives in the conversation on screen; holds its text so far.
    public var streamingText: String? { reply.map { $0.isArriving ? $0.text : nil } ?? socketText }
    /// Whether `streamingText` is set. A view that reads only this isn't drawn again for every piece of the reply.
    var isStreaming: Bool { reply?.isArriving ?? isSocketAnswering }
    /// What BT has done so far for that reply.
    var activity: [ActivityStep] { reply.map { $0.isArriving ? $0.steps : [] } ?? [] }
    /// The same for replies finished since launch, by turn. Unlike the server's copy, it says what the model thought.
    var pastActivity: [String: (sessionID: String, steps: [ActivityStep])] = [:]
    /// The provider that is shortening its copy, by conversation. Over only when it says so.
    var compacting: [String: String] = [:]
    public internal(set) var errorMessage: String?
    /// Whether the conversation on screen can't take a message yet. The others don't matter.
    public var isSending: Bool { isStreaming || running != nil || isCompacting }
    /// Modules whose tools are offered in `hello` and whose snapshots, in this order, become each
    /// message's context. Set by the app once the sidebar exists.
    public var modules: [any ToolModule] = []
    public private(set) var pendingApprovals: [ToolApproval] = []
    /// The server's saved approval requests, oldest first, from every conversation and outside agents.
    public private(set) var serverRequests: [ServerRequest] = []
    /// Bumped by every socket frame about requests, so an older HTTP list never overwrites them.
    private var requestFrames = 0
    /// Answers on their way, for requests nobody else has answered yet.
    private var decisionsSending: Set<String> = []
    private enum LoadPart { case sessions, memories, providers, requests }
    /// Numbers each load and check.
    private var lastAsk = 0
    /// The newest load that has delivered each part. An older load's answer for that part is then dropped.
    private var landed: [LoadPart: Int] = [:]

    /// Whether this load's answer for a part is still news; if so, older ones no longer are.
    private func lands(_ part: LoadPart, _ ask: Int, from asked: ChatEndpoints) -> Bool {
        guard endpoints == asked, ask > landed[part, default: 0] else { return false }
        landed[part] = ask
        return true
    }

    /// Runs this Mac's own turns. Nil in the installed BT, whose turns run on the server.
    let direct: DirectTurnCoordinator?
    /// Changes whenever another conversation takes the screen, so a turn knows whether it is still shown.
    private(set) var view = 0
    /// By request, those that may or may not have reached Firefly. They stay shown until that's known.
    var unsettled: [String: SentTurn] = [:]
    /// Replies that can't be saved. Each stops its own conversation until it is, or until it's discarded.
    var stuck: [DirectTurnCoordinator.Problem] = []

    let makeAPI: (ChatEndpoints) -> any ChatAPI
    private let makeSocket: (URL) -> any ChatSocket
    private let makeEndpoints: (String) -> ChatEndpoints?
    private var socket: (any ChatSocket)?
    #if BT_DIAGNOSTICS
    private(set) var diagnosticsRequested = false
    private var diagnosticTurnID: String?
    private var approvalStarts: [String: Double] = [:]

    public func enableDiagnostics() {
        diagnosticsRequested = true
    }
    #endif
    /// What each pending approval needs to run once the owner answers.
    private var waitingCalls: [String: WaitingCall] = [:]
    private var approvingCalls: [String: WaitingCall] = [:]

    public convenience init(
        direct: DirectTurnCoordinator? = nil,
        defaults: UserDefaults? = nil,
        makeAPI: @escaping (ChatEndpoints) -> any ChatAPI = URLSessionChatAPI.init,
        makeSocket: @escaping (URL) -> any ChatSocket = URLSessionChatSocket.init,
        makeEndpoints: @escaping (String) -> ChatEndpoints? = ChatEndpoints.init(serverAddress:)
    ) {
        self.init(
            direct: direct, defaults: defaults, makeAPI: makeAPI, makeSocket: makeSocket, makeEndpoints: makeEndpoints,
            makeAttachmentAPI: { URLSessionAttachmentAPI(endpoints: $0) }
        )
    }

    init(
        direct: DirectTurnCoordinator?,
        defaults: UserDefaults? = nil,
        makeAPI: @escaping (ChatEndpoints) -> any ChatAPI,
        makeSocket: @escaping (URL) -> any ChatSocket = URLSessionChatSocket.init,
        makeEndpoints: @escaping (String) -> ChatEndpoints? = ChatEndpoints.init(serverAddress:),
        makeAttachmentAPI: @escaping (ChatEndpoints) -> any AttachmentAPI
    ) {
        self.makeEndpoints = makeEndpoints
        self.direct = direct
        followUps = direct.map { FollowUps(root: $0.root, sent: Set($0.turns.map(\.requestID))) }
        files = direct.map { direct in ComposerFiles(root: direct.root) { try direct.profileID() } }
        self.defaults = defaults
        (selection, contexts, permissions) = (.load(defaults), .load(defaults), ChatPermissions(defaults: defaults))
        self.makeAPI = makeAPI
        self.makeSocket = makeSocket
        guard let direct else { return }
        follow(direct)
        files?.makeAPI = { [weak self] in self?.endpoints.map(makeAttachmentAPI) }
        restoreDraft(keeping: direct.pendingFiles)
        saveDraftOnQuit()
    }

    public func loadSessions() async { await loadSessions(clearsError: true) }

    /// `clearsError` is false when another chat's reply is why, and the error on screen isn't about that.
    func loadSessions(clearsError: Bool) async {
        connectDirect()
        guard let asked = endpoints else { return }
        // Frames that arrive while this loads are newer than the request list it fetches.
        let seen = requestFrames
        lastAsk += 1
        let ask = lastAsk
        let before = errorMessage
        do {
            let api = makeAPI(asked)
            let limit = chatLimit
            let fetched = try await api.sessions(matching: "", limit: limit)
            // The address may have changed while this waited; the old server's answer is no use then.
            guard lands(.sessions, ask, from: asked) else { return }
            if limit == chatLimit { listed = fetched }  // or a longer list came meanwhile
            hasLoadedSessions = true
            // A turn on this Mac needs the open connection, so an answer over HTTP isn't enough there.
            isReachable = direct?.isConnected ?? true
            // One that came while this loaded isn't about the list, and is still news.
            if clearsError, errorMessage == before { errorMessage = nil }
            // Any other failure says nothing about what the server remembers, so what was read before stays.
            var remembered: [ServerMemory]?
            do { remembered = try await api.memories() } catch let error as ChatServerError where error.status == 404 {
                remembered = []  // a server from before /memories
            } catch {}
            if let remembered, !Task.isCancelled, lands(.memories, ask, from: asked) { memories = remembered }
            // An older server has no /providers; keep what the socket last said.
            if direct == nil, let statuses = try? await api.providers(), !statuses.isEmpty,
               lands(.providers, ask, from: asked) { providers = statuses }
            // Agents queue requests while no socket is open; an older server has no /requests.
            if let requests = try? await api.requests(), requestFrames == seen,
               lands(.requests, ask, from: asked) { serverRequests = requests }
        } catch {
            guard !Task.isCancelled, lands(.sessions, ask, from: asked) else { return }
            isReachable = false
            errorMessage = error.localizedDescription
        }
    }

    /// Asks whether the server answers, and reloads everything when it has just come back.
    func checkConnection() async {
        guard let asked = endpoints else { return isReachable = nil }
        // The open connection already says so, unless it went quiet.
        if let direct { return await direct.checkConnection() }
        lastAsk += 1
        let ask = lastAsk
        let answered = (try? await makeAPI(asked).sessions(matching: "", limit: 1)) != nil
        // The address may have changed, or a newer load answered, while this waited.
        guard endpoints == asked, ask > landed[.sessions, default: 0] else { return }
        if answered, isReachable == false { return await loadSessions() }
        isReachable = answered
    }

    func open(_ id: String?, branch: String?, limit: Int = ChatModel.historyPage) async {
        #if BT_DIAGNOSTICS
        let historyStart = ProcessInfo.processInfo.systemUptime
        defer { DiagnosticsRecorder.shared.sample(.history, milliseconds: (ProcessInfo.processInfo.systemUptime - historyStart) * 1000) }
        #endif
        reset()
        let id = id.flatMap { isDeleted($0) ? nil : $0 }
        selectedSessionID = id
        openFollowUpEdit()
        branchID = branch
        guard let id, let endpoints else { return }
        let shown = view
        do {
            let history = try await makeAPI(endpoints).history(sessionID: id, branchID: branch, limit: limit)
            // Ignore history that arrives after the owner picked another conversation or version.
            guard view == shown else { return }
            put(history, limit: limit)
            showEnding(of: id)
        } catch {
            if view == shown { errorMessage = error.localizedDescription }
        }
    }

    public func startNewConversation() {
        connectDirect()
        reset()
        selectedSessionID = nil
        permissions.startNew()
    }

    /// Sends the draft, or `message` typed somewhere else, which leaves the draft alone.
    public func send(_ message: String? = nil) async { await send(message, files: []) }

    func send(_ message: String?, files given: [ChatFile]) async {
        let text = (message ?? draft).trimmingCharacters(in: .whitespacesAndNewlines)
        // Return in the box gets here even while the button is off.
        if message == nil, filesProblem != nil { return }
        let files = message == nil ? draftFiles : given
        if message == nil, await sendsFromBox(text) { return }
        guard !text.isEmpty else { return }
        if message == nil, let ask = asks.first { return await replied(to: ask) }
        guard !isSending, let endpoints else {
            // The other box has already let go of it.
            if message != nil { takeBack(text, given, shownAs: nil) }
            return
        }
        if message == nil, let edited = editing {
            cancelEdit()
            return await replace(edited, with: text, files: files, isEdit: true)
        }
        if message == nil { currentDraft = ChatDraft() }
        let sending = SentTurn(view: view, turnID: showSending(text, files).id)
        if let direct { return await sendDirect(OutgoingMessage(text, files: files, from: self), shownAs: sending, over: direct) }
        socketText = ""
        do {
            let fragments = modules.map(\.snapshot)
            let context = contextSnapshot(fragments)
            let provider = picked
            var frame = ClientFrame.message(text: text, context: context, provider: provider)
            #if BT_DIAGNOSTICS
            if diagnosticsRequested, DiagnosticsRecorder.shared.enabled {
                let turnID = UUID().uuidString.lowercased()
                diagnosticTurnID = turnID
                DiagnosticsRecorder.shared.begin(
                    turnID: turnID, contextChars: context?.unicodeScalars.count ?? 0,
                    omittedSnapshots: omittedSnapshotCount(fragments)
                )
                frame = .message(text: text, context: context, turnID: turnID, diagnostics: true, provider: provider)
            }
            #endif
            try await connectedSocket(endpoints).send(frame)
        } catch {
            // Opening another chat closed the connection. What that chat does now isn't this message's to end.
            guard sending.view == view else { return takeBack(text, [], shownAs: sending) }
            #if BT_DIAGNOSTICS
            finishDiagnosticTurn(.failed)
            #endif
            dropSocket()
            takeBack(text, [], shownAs: sending)
            socketText = nil
            errorMessage = Self.sendFailed
        }
    }

    func showSending(_ text: String, _ files: [ChatFile]) -> ChatTurn {
        let local = ChatTurn(id: UUID().uuidString, ts: Date().timeIntervalSince1970, role: "user", text: text, compute: nil, attachments: files)
        turns.append(local)
        (errorMessage, notice, limited, attachProblem) = (nil, nil, nil, nil)
        return local
    }

    private func connectedSocket(_ endpoints: ChatEndpoints) async throws -> any ChatSocket {
        if let socket { return socket }
        let socket = makeSocket(endpoints.socketURL(sessionID: selectedSessionID))
        self.socket = socket
        #if BT_DIAGNOSTICS
        if let diagnosticTurnID { DiagnosticsRecorder.shared.event(.connected, turnID: diagnosticTurnID) }
        #endif
        Task { await receiveLoop(socket) }
        // The server keeps tools per connection, so every new socket offers them first.
        try await socket.send(.hello(tools: modules.flatMap(\.tools)))
        return socket
    }

    /// Answers a saved request over the open socket, or over HTTP when there is none.
    public func answer(_ id: String, _ decision: String) async {
        let (asked, place) = (endpoints, serverRequests.firstIndex { $0.id == id })
        let request = place.map { serverRequests.remove(at: $0) }
        requestFrames += 1
        decisionsSending.insert(id)
        defer { decisionsSending.remove(id) }
        let frame = ClientFrame.decision(requestID: id, decision: decision, feedback: nil)
        if let socket {
            guard await !reply(frame, on: socket) else { return }
            errorMessage = Self.lostConnection
        } else if let asked {
            do {
                return try await makeAPI(asked).answer(requestID: id, decision: decision, feedback: nil)
            } catch {
                errorMessage = error.localizedDescription
                if (error as? ChatServerError)?.status == 409 { return }  // it was answered somewhere else
            }
        }
        // The server is still waiting for this one.
        guard let request, let place, endpoints == asked, decisionsSending.contains(id), !serverRequests.contains(where: { $0.id == id }) else { return }
        serverRequests.insert(request, at: min(place, serverRequests.count))
    }

    /// Requests server confirmation before running an approved call.
    public func approve(_ id: String) async {
        guard let call = takeWaitingCall(id) else { return }
        approvingCalls[id] = call
        await reply(.toolApproval(id: id), on: call.socket)
    }

    /// Tells the server the owner declined a waiting call. Does nothing once the card is gone.
    public func deny(_ id: String) async {
        guard let call = takeWaitingCall(id) else { return }
        await reply(.toolResult(id: id, ok: false, content: "The owner declined this action."), on: call.socket)
    }

    private func takeWaitingCall(_ id: String) -> WaitingCall? {
        #if BT_DIAGNOSTICS
        if let started = approvalStarts.removeValue(forKey: id) {
            DiagnosticsRecorder.shared.sample(.approvalWait, milliseconds: (ProcessInfo.processInfo.systemUptime - started) * 1000)
            if let diagnosticTurnID { DiagnosticsRecorder.shared.event(.approvalResolved, turnID: diagnosticTurnID) }
        }
        #endif
        pendingApprovals.removeAll { $0.id == id }
        return waitingCalls.removeValue(forKey: id)
    }

    private func handleToolCall(id: String, name: String, args: JSONValue, from socket: any ChatSocket) async {
        guard let module = modules.first(where: { $0.tools.contains { $0.name == name } }),
              let tool = module.tools.first(where: { $0.name == name })
        else {
            await reply(.toolResult(id: id, ok: false, content: ToolError.unknownTool(name).localizedDescription), on: socket)
            return
        }
        guard tool.needsApproval else {
            await run(module, name, args, id: id, socket: socket)
            return
        }
        waitingCalls[id] = WaitingCall(module: module, name: name, args: args, socket: socket)
        #if BT_DIAGNOSTICS
        if let diagnosticTurnID {
            approvalStarts[id] = ProcessInfo.processInfo.systemUptime
            DiagnosticsRecorder.shared.event(.approvalRequested, turnID: diagnosticTurnID)
        }
        #endif
        pendingApprovals.append(ToolApproval(id: id, toolName: name, summary: tool.description, arguments: argumentLines(args)))
    }

    private func run(_ module: any ToolModule, _ name: String, _ args: JSONValue, id: String, socket: any ChatSocket) async {
        #if BT_DIAGNOSTICS
        let started = ProcessInfo.processInfo.systemUptime
        let turnID = diagnosticTurnID
        if let turnID { DiagnosticsRecorder.shared.event(.toolStarted, turnID: turnID) }
        defer {
            if let turnID {
                DiagnosticsRecorder.shared.sample(.toolExecution, milliseconds: (ProcessInfo.processInfo.systemUptime - started) * 1000)
                DiagnosticsRecorder.shared.event(.toolFinished, turnID: turnID)
            }
        }
        #endif
        let result: ClientFrame
        do {
            let prose = try await module.call(name, arguments: JSONEncoder().encode(args))
            result = .toolResult(id: id, ok: true, content: prose)
        } catch {
            result = .toolResult(id: id, ok: false, content: error.localizedDescription)
        }
        await reply(result, on: socket)
    }

    /// Sends on the socket the call came from; a result for a dropped socket has nowhere to go.
    /// False when it didn't go out.
    @discardableResult
    private func reply(_ frame: ClientFrame, on socket: any ChatSocket) async -> Bool {
        guard self.socket === socket else { return false }
        // A failed write means the socket is going; the receive loop reports the lost connection.
        return (try? await socket.send(frame)) != nil
    }

    private func clearApprovals() {
        #if BT_DIAGNOSTICS
        approvalStarts.removeAll()
        #endif
        pendingApprovals = []
        waitingCalls = [:]
        approvingCalls = [:]
    }

    private func receiveLoop(_ socket: any ChatSocket) async {
        while true {
            let frame: ServerFrame
            do {
                frame = try await socket.receive()
            } catch {
                guard self.socket === socket else { return }
                dropSocket()  // a frame that can't be read leaves it open
                #if BT_DIAGNOSTICS
                finishDiagnosticTurn(.disconnected)
                #endif
                clearApprovals()
                if isSending {
                    socketText = nil
                    errorMessage = Self.lostConnection
                }
                return
            }
            guard self.socket === socket else { return }
            await handle(frame, from: socket)
        }
    }

    private func handle(_ frame: ServerFrame, from socket: any ChatSocket) async {
        switch frame {
        case .session(let id, let requests, let provider, let fallbackFrom, let providers):
            if selectedSessionID == nil { selectedSessionID = id }
            requestFrames += 1
            serverRequests = requests
            decisionsSending.formIntersection(requests.map(\.id))
            // A message sent before this frame already named its provider.
            if framed.provider == nil { framed = (provider, fallbackFrom) }
            if !providers.isEmpty { self.providers = providers }
        case .providers(let changed):
            providers = providers.map { old in changed.first { $0.key == old.key } ?? old }
                + changed.filter { new in !providers.contains { $0.key == new.key } }
        case .fallback(let from, let to, let kind, let resetAt):
            notice = BTLive.fallbackNotice(from: from, to: to, kind: kind, resetAt: resetAt, now: Date(), calendar: .current)
        case .request(let request):
            requestFrames += 1
            if !serverRequests.contains(where: { $0.id == request.id }) { serverRequests.append(request) }
        case .requestResolved(let id):
            requestFrames += 1
            serverRequests.removeAll { $0.id == id }
            decisionsSending.remove(id)
        case .delta(let text):
            #if BT_DIAGNOSTICS
            if isSending, !text.isEmpty, let diagnosticTurnID { DiagnosticsRecorder.shared.event(.firstText, turnID: diagnosticTurnID) }
            #endif
            BTPerformance.measure(.frameHandling) {
                socketText? += text
            }
        case .done(let text, let compute, _, let turnID, let metrics, let provider, let fallbackFrom):
            // The server answered, so the pick was taken; a rejected send keeps it for the next one.
            if let provider { framed = (provider, fallbackFrom); picked = nil }
            #if BT_DIAGNOSTICS
            if let diagnosticTurnID {
                if let metrics, turnID == diagnosticTurnID { DiagnosticsRecorder.shared.update(turnID: diagnosticTurnID, metrics: metrics) }
                // A reply that arrives whole (no streamed deltas) shows its first text here.
                if streamingText?.isEmpty ?? true, !text.isEmpty {
                    DiagnosticsRecorder.shared.event(.firstText, turnID: diagnosticTurnID)
                }
            }
            finishDiagnosticTurn(.completed)
            #endif
            turns.append(ChatTurn(id: UUID().uuidString, ts: Date().timeIntervalSince1970, role: "bt", text: text, compute: compute))
            socketText = nil
            // The server stopped waiting; a late answer would go nowhere.
            clearApprovals()
            // Beside this loop, which has to read the next reply.
            Task { await loadSessions() }
        case .error(let message, let turnID, let metrics, let resetAt, let failures):
            // A fallback that then failed too did not answer.
            notice = nil
            #if BT_DIAGNOSTICS
            if let diagnosticTurnID, turnID == diagnosticTurnID, let metrics {
                DiagnosticsRecorder.shared.update(turnID: diagnosticTurnID, metrics: metrics)
            }
            finishDiagnosticTurn(.failed)
            #endif
            let now = Date()
            errorMessage = ([BTFormat.usageLimit(message, resetAt: resetAt, now: now, calendar: .current)]
                + failures.map { BTFormat.usageLimit($0.message, resetAt: $0.resetAt, now: now, calendar: .current) })
                .joined(separator: " ")
            socketText = nil
            clearApprovals()
            // A rejected message may not have been saved; the server's history is the truth.
            guard let id = selectedSessionID, let endpoints else { return }
            let (shown, before) = (view, turns)
            Task {
                let history = try? await makeAPI(endpoints).history(sessionID: id, branchID: nil, limit: max(Self.historyPage, before.count))
                // A message sent since isn't in it.
                if let history, view == shown, turns == before { turns = history }
            }
        case .toolCall(let id, let name, let args):
            await handleToolCall(id: id, name: name, args: args, from: socket)
        case .toolApproved(let id):
            if let call = approvingCalls.removeValue(forKey: id) {
                await run(call.module, call.name, call.args, id: id, socket: call.socket)
            }
        case .toolCancelled(let id):
            _ = takeWaitingCall(id)
            approvingCalls.removeValue(forKey: id)
        case .unknown:
            break
        case .metrics(let turnID, let metrics):
            #if BT_DIAGNOSTICS
            if turnID == diagnosticTurnID { DiagnosticsRecorder.shared.update(turnID: turnID, metrics: metrics) }
            #endif
        }
    }

    private func dropSocket() {
        socket?.close()
        socket = nil
    }

    private func reset() {
        view += 1
        #if BT_DIAGNOSTICS
        finishDiagnosticTurn(.cancelled)
        #endif
        dropSocket()
        clearApprovals()
        leaveFollowUpEdit()
        leaveEdit(forAnotherChat: true)
        branchID = nil
        turns = []
        (hasEarlier, target) = (false, nil)
        socketText = nil
        errorMessage = nil
        limited = nil
        picked = nil
        framed = (nil, nil)
        notice = nil
    }

    #if BT_DIAGNOSTICS
    private func finishDiagnosticTurn(_ status: DiagnosticTurnStatus) {
        guard let diagnosticTurnID else { return }
        DiagnosticsRecorder.shared.finish(turnID: diagnosticTurnID, status: status)
        self.diagnosticTurnID = nil
    }
    #endif
}
