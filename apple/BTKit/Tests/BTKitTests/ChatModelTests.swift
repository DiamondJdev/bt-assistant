import Foundation
import Testing
@testable import BTKit

@MainActor
struct ChatModelTests {
    private let api = FakeChatAPI()
    private let factory = FakeSocketFactory()

    private func makeModel() -> ChatModel {
        let api = api
        let factory = factory
        let model = ChatModel(makeAPI: { _ in api }, makeSocket: { factory.make($0) })
        model.serverAddress = "https://bt.example.ts.net"
        return model
    }

    private func sendHi(_ model: ChatModel) async -> FakeChatSocket {
        model.draft = "Hi"
        await model.send()
        return factory.made.last!
    }

    @Test func deltasAccumulateAndDoneReplacesThem() async throws {
        let model = makeModel()
        let socket = await sendHi(model)
        #expect(model.isSending && model.streamingText == "")

        socket.push(.delta("Hel"))
        socket.push(.delta("lo"))
        try await waitUntil { model.streamingText == "Hello" }
        socket.push(.done(text: "Hello!", compute: "ollama", toolsUsed: []))
        try await waitUntil { model.streamingText == nil }

        #expect(model.turns.map(\.role) == ["user", "bt"])
        #expect(model.turns.last?.text == "Hello!")
        #expect(model.turns.last?.compute == "ollama")
        try await waitUntil { model.sessions == api.summaries }
    }

    private static let request = ServerRequest(id: "r1", conversationID: "s1", provider: "claude", kind: "Bash",
                                               summary: "Bash {}", createdAt: 1)

    @Test func requestFramesAddAndRemoveCards() async throws {
        let model = makeModel()
        let socket = await sendHi(model)
        socket.push(.request(Self.request))
        try await waitUntil { model.serverRequests == [Self.request] }
        await model.answer("r1", "accept")
        #expect(model.serverRequests.isEmpty)
        #expect(socket.sent.last == .decision(requestID: "r1", decision: "accept", feedback: nil))

        socket.push(.request(Self.request))
        try await waitUntil { model.serverRequests.count == 1 }
        socket.push(.requestResolved(id: "r1"))
        try await waitUntil { model.serverRequests.isEmpty }

        socket.push(.session(id: "s1", requests: [Self.request]))
        try await waitUntil { model.serverRequests == [Self.request] }
    }

    @Test func pendingRequestsLoadWithTheListAndAnswerOverHTTPWithoutASocket() async throws {
        api.pendingRequests = [Self.request]
        let model = makeModel()
        try await waitUntil { model.serverRequests == [Self.request] }
        await model.answer("r1", "decline")
        #expect(model.serverRequests.isEmpty)
        #expect(api.answers.map(\.0) == ["r1"])
        #expect(api.answers.map(\.1) == ["decline"])
        #expect(factory.made.isEmpty)
    }

    @Test func anAnswerThatFailsLeavesOutWhatSomeoneElseAnsweredMeanwhile() async throws {
        api.pendingRequests = [Self.request]
        let model = makeModel()
        try await waitUntil { model.serverRequests.count == 1 }
        let socket = await sendHi(model)
        socket.sends = .untilClosed
        let answering = Task { await model.answer("r1", "accept") }
        try await waitUntil { model.serverRequests.isEmpty }
        socket.push(.requestResolved(id: "r1"))
        try await Task.sleep(for: .milliseconds(50))
        socket.close()
        await answering.value
        #expect(model.serverRequests.isEmpty)
    }

    @Test func anAnswerThatFailsKeepsTheCard() async throws {
        let other = ServerRequest(id: "r2", conversationID: "s1", provider: "claude", kind: "Bash", summary: "Bash {}", createdAt: 2)
        api.pendingRequests = [Self.request, other]
        api.answerError = SendFailed()
        let model = makeModel()
        try await waitUntil { model.serverRequests.count == 2 }
        await model.answer("r1", "accept")
        #expect(model.serverRequests == [Self.request, other] && model.errorMessage != nil)

        // Someone else answered it, so there is nothing left to ask.
        api.answerError = ChatServerError(status: 409, body: Data())
        await model.answer("r1", "accept")
        #expect(model.serverRequests == [other])

        let socket = await sendHi(model)
        socket.sends = .fail
        await model.answer("r2", "accept")
        #expect(model.serverRequests == [other] && model.errorMessage == ChatModel.lostConnection)
    }

    @Test func anotherServerStartsWithoutTheOldOnesRequests() async throws {
        api.pendingRequests = [Self.request]
        api.statuses = [Self.ready("claude"), Self.ready("codex")]
        let model = makeModel()
        try await waitUntil { !model.serverRequests.isEmpty && !model.providers.isEmpty }
        api.beforeSessions = { throw SendFailed() }
        model.serverAddress = "http://127.0.0.1:8080"
        #expect(model.serverRequests.isEmpty && model.providers.isEmpty)
        try await waitUntil { model.isReachable == false }
        #expect(model.serverRequests.isEmpty)
    }

    @Test func onlyAnOlderServerHasNoMemories() async throws {
        let model = makeModel()
        try await waitUntil { !model.memories.isEmpty }
        api.memoriesError = ChatServerError(status: 500, body: Data())
        await model.loadSessions()
        #expect(model.memories == api.memories)
        api.memoriesError = ChatServerError(status: 404, body: Data())
        await model.loadSessions()
        #expect(model.memories.isEmpty)
    }

    @Test func theNextReplyDoesNotWaitForTheListToReload() async throws {
        let model = makeModel()
        try await waitUntil { !model.memories.isEmpty }
        let socket = await sendHi(model)
        let gate = Gate()
        api.beforeMemories = { await gate.wait() }
        socket.push(.done(text: "Hello!", compute: "claude", toolsUsed: []))
        try await waitUntil { gate.isWaiting }
        _ = await sendHi(model)
        socket.push(.delta("Hel"))
        try await waitUntil { model.streamingText == "Hel" }
        gate.open()
    }

    @Test func aMessageSentAgainAfterAnErrorStaysOnScreen() async throws {
        let model = makeModel()
        await model.select("s1")
        let socket = await sendHi(model)
        let gate = Gate()
        api.beforeHistory = { await gate.wait() }
        socket.push(.error("Response failed. Try again."))
        try await waitUntil { gate.isWaiting }
        model.draft = "Again"
        await model.send()
        socket.push(.delta("Hel"))
        gate.open()
        try await waitUntil { model.streamingText == "Hel" }
        try await Task.sleep(for: .milliseconds(50))
        #expect(model.turns.last?.text == "Again" && model.isSending)
    }

    @Test func aSendThatFailsAfterAnotherChatOpenedLeavesThatChatAlone() async throws {
        let model = makeModel()
        await model.select("s1")
        factory.sends = .untilClosed
        model.draft = "One"
        let sending = Task { await model.send() }
        try await waitUntil { factory.made.count == 1 }
        await model.select("s2")
        factory.sends = .work
        // Not through the box: "One" may already be back in it.
        await model.send("Two")
        await sending.value
        #expect(model.isSending && model.errorMessage == nil && !factory.made[1].isClosed)
        #expect(model.turns.last?.text == "Two" && model.draft == "One")
    }

    @Test func aSocketThatFailsIsClosed() async throws {
        let model = makeModel()
        let socket = await sendHi(model)
        socket.fail()  // as a frame that can't be decoded does, with the connection still open
        try await waitUntil { model.errorMessage == ChatModel.lostConnection }
        #expect(socket.isClosed)
    }

    @Test func aSlowRequestListDoesNotUndoNewerSocketFrames() async throws {
        api.pendingRequests = [Self.request]
        api.requestsDelay = .milliseconds(300)
        let model = makeModel()
        let socket = await sendHi(model)
        // The socket says r1 was answered while the older list is still loading.
        socket.push(.requestResolved(id: "r1"))
        try await Task.sleep(for: .milliseconds(500))
        #expect(model.serverRequests.isEmpty)
    }

    @Test func aLateFailedLoadDoesNotUndoANewerOne() async throws {
        let model = makeModel()
        try await waitUntil { model.isReachable == true }
        api.beforeSessions = { [api] in
            api.beforeSessions = nil
            await model.loadSessions()
            throw SendFailed()
        }
        await model.loadSessions()
        #expect(model.isReachable == true)
        #expect(model.errorMessage == nil)
    }

    @Test func aLateFailedCheckDoesNotUndoANewerLoad() async throws {
        let model = makeModel()
        try await waitUntil { model.isReachable == true }
        api.beforeSessions = { [api] in
            api.beforeSessions = nil
            await model.loadSessions()
            throw SendFailed()
        }
        await model.checkConnection()
        #expect(model.isReachable == true)
    }

    @Test func anOlderLoadsLateMemoriesDoNotReplaceNewerOnes() async throws {
        let model = makeModel()
        try await waitUntil { !model.memories.isEmpty }
        let newer = [ServerMemory(name: "tea", description: "Likes tea", type: "user", updated: "2026-10-22T18:05:00Z")]
        api.beforeMemories = { [api] in
            api.beforeMemories = nil
            let older = api.memories
            api.memories = newer
            await model.loadSessions()
            api.memories = older
        }
        await model.loadSessions()
        #expect(model.memories == newer)
    }

    @Test func aCancelledLoadDoesNotEmptyTheMemories() async throws {
        let model = makeModel()
        try await waitUntil { !model.memories.isEmpty }
        api.beforeMemories = { [api] in
            // The newer load is cancelled while it waits for its memories.
            api.beforeMemories = {
                api.beforeMemories = nil
                withUnsafeCurrentTask { $0?.cancel() }
            }
            await Task { await model.loadSessions() }.value
        }
        await model.loadSessions()
        #expect(model.memories == api.memories)
    }

    @Test func requestLabelsNameTheAsker() {
        #expect(BTLive.requestLabel(Self.request) == "Claude asks to run Bash")
        let agent = ServerRequest(id: "r2", conversationID: nil, provider: "mcp", kind: "memory_write", summary: "", createdAt: 1)
        #expect(BTLive.requestLabel(agent) == "An agent asks to run memory_write")
    }

    @Test func newConversationAdoptsTheServerSessionID() async throws {
        let model = makeModel()
        model.startNewConversation()
        let socket = await sendHi(model)
        #expect(factory.urls == [URL(string: "wss://bt.example.ts.net/chat/ws")!])

        socket.push(.session(id: "s9"))
        try await waitUntil { model.selectedSessionID == "s9" }
    }

    @Test func selectingLoadsHistoryAndSendsOnThatSession() async {
        let model = makeModel()
        await model.select("s1")
        #expect(model.turns == api.turns)

        _ = await sendHi(model)
        #expect(factory.urls == [URL(string: "wss://bt.example.ts.net/chat/ws?session_id=s1")!])
    }

    @Test func firstSendSendsHelloThenTheMessage() async {
        let model = makeModel()
        let socket = await sendHi(model)
        #expect(socket.sent == [.hello(tools: []), .message(text: "Hi", context: nil)])
        #expect(model.draft.isEmpty)
    }

    @Test func helloOffersEveryModuleToolAndMessageCarriesTheSnapshot() async {
        let model = makeModel()
        let tools = FakeToolModule(snapshot: "Tools ready")
        model.modules = [tools, FakeToolModule(id: "quiet", snapshot: nil)]
        let socket = await sendHi(model)
        #expect(socket.sent.first == .hello(tools: tools.tools + FakeToolModule(id: "quiet").tools))
        #expect(socket.sent.last == .message(text: "Hi", context: "Tools ready"))
    }

    #if BT_DIAGNOSTICS
    @Test func diagnosticTurnIsTaggedTimedAndMatchedToItsMetrics() async throws {
        let model = makeModel()
        model.enableDiagnostics()
        let socket = await sendHi(model)
        guard case .message(_, _, let turnID?, true, _) = socket.sent.last else {
            Issue.record("Expected a diagnostic message, got \(String(describing: socket.sent.last))")
            return
        }
        #expect(turnID == turnID.lowercased())
        socket.push(.metrics(turnID: turnID.lowercased(), metrics: ServerMetrics(durationMs: 21)))
        try await waitUntil { DiagnosticsRecorder.shared.snapshot().turns.first { $0.id == turnID }?.server?.durationMs == 21 }
        socket.push(.metrics(turnID: "someone-else", metrics: ServerMetrics(durationMs: 1)))
        socket.push(.delta("Hel"))
        socket.push(.delta("lo"))
        socket.push(.done(text: "Hello", compute: "ollama", toolsUsed: [], turnID: turnID.lowercased(), metrics: ServerMetrics(durationMs: 42)))
        try await waitUntil { model.streamingText == nil }

        let turn = try #require(DiagnosticsRecorder.shared.snapshot().turns.first { $0.id == turnID })
        #expect(turn.status == .completed)
        #expect(turn.chunks == 2)
        #expect(turn.firstTextMs != nil)
        #expect(turn.server?.durationMs == 42)
    }

    @Test(arguments: [true, false])
    func failedDiagnosticTurnRetainsOnlyMatchingServerMetrics(matches: Bool) async throws {
        let model = makeModel()
        model.enableDiagnostics()
        let socket = await sendHi(model)
        guard case .message(_, _, let turnID?, true, _) = socket.sent.last else {
            Issue.record("Expected diagnostic turn")
            return
        }
        let serverTurnID = matches ? turnID : "another-turn"
        let json = """
        {"type":"error","message":"Response failed.","turn_id":"\(serverTurnID)","metrics":{"duration_ms":73}}
        """
        socket.push(try ChatJSON.decoder.decode(ServerFrame.self, from: Data(json.utf8)))
        try await waitUntil { !model.isSending }
        let turn = try #require(DiagnosticsRecorder.shared.snapshot().turns.first { $0.id == turnID })
        #expect(turn.status == .failed)
        #expect(turn.server?.durationMs == (matches ? 73 : nil))
    }
    #endif

    @Test func plainModelSendsNoDiagnostics() async {
        let socket = await sendHi(makeModel())
        #expect(socket.sent.last == .message(text: "Hi", context: nil))
    }

    @Test func nonApprovalCallRunsAndRepliesOK() async throws {
        let model = makeModel()
        let module = FakeToolModule()
        model.modules = [module]
        let socket = await sendHi(model)
        socket.push(.toolCall(id: "c1", name: "fake_read", args: ["q": "x"]))
        try await waitUntil { socket.sent.count == 3 }
        #expect(socket.sent.last == .toolResult(id: "c1", ok: true, content: "read {\"q\":\"x\"}"))
        #expect(model.pendingApprovals.isEmpty)
    }

    @Test func approvalCallWaitsThenApproveReplies() async throws {
        let model = makeModel()
        let module = FakeToolModule()
        model.modules = [module]
        let socket = await sendHi(model)
        socket.push(.toolCall(id: "c1", name: "fake_write", args: ["title": "Lab", "n": 2]))
        try await waitUntil { !model.pendingApprovals.isEmpty }
        #expect(model.pendingApprovals == [
            ToolApproval(id: "c1", toolName: "fake_write", summary: "Write a thing.", arguments: ["n: 2", "title: Lab"]),
        ])
        #expect(socket.sent.count == 2)

        await model.approve("c1")
        #expect(model.pendingApprovals.isEmpty)
        #expect(module.calls.isEmpty)
        #expect(socket.sent.last == .toolApproval(id: "c1"))
        let acknowledgement = try ChatJSON.decoder.decode(ServerFrame.self, from: Data(#"{"type":"tool_approved","id":"c1"}"#.utf8))
        socket.push(acknowledgement)
        try await waitUntil { socket.sent.count == 4 }
        #expect(socket.sent.last == .toolResult(id: "c1", ok: true, content: "wrote"))
        socket.push(acknowledgement)
        socket.push(.delta("Done"))
        try await waitUntil { model.streamingText == "Done" }
        #expect(module.calls == ["fake_write"])
    }

    @Test(arguments: [true, false])
    func cancelledApprovalCannotRunBeforeTheTurnFinishes(approvalRequested: Bool) async throws {
        let model = makeModel()
        let module = FakeToolModule()
        model.modules = [module]
        let socket = await sendHi(model)
        socket.push(.toolCall(id: "c1", name: "fake_write", args: [:]))
        try await waitUntil { !model.pendingApprovals.isEmpty }
        if approvalRequested { await model.approve("c1") }
        #expect(module.calls.isEmpty)
        socket.push(try ChatJSON.decoder.decode(ServerFrame.self, from: Data(#"{"type":"tool_cancelled","id":"c1"}"#.utf8)))
        socket.push(try ChatJSON.decoder.decode(ServerFrame.self, from: Data(#"{"type":"tool_approved","id":"c1"}"#.utf8)))
        socket.push(.delta("Still responding"))
        try await waitUntil { model.streamingText == "Still responding" }
        await model.approve("c1")
        #expect(module.calls.isEmpty)
        #expect(model.pendingApprovals.isEmpty)
        #expect(socket.sent.count == (approvalRequested ? 3 : 2))
    }

    @Test func denyRepliesDeclined() async throws {
        let model = makeModel()
        let module = FakeToolModule()
        model.modules = [module]
        let socket = await sendHi(model)
        socket.push(.toolCall(id: "c1", name: "fake_write", args: [:]))
        try await waitUntil { !model.pendingApprovals.isEmpty }

        await model.deny("c1")
        #expect(model.pendingApprovals.isEmpty)
        #expect(socket.sent.last == .toolResult(id: "c1", ok: false, content: "The owner declined this action."))
        #expect(module.calls.isEmpty)
    }

    @Test func doneClearsAWaitingCardAndALateApproveSendsNothing() async throws {
        let model = makeModel()
        let module = FakeToolModule()
        model.modules = [module]
        let socket = await sendHi(model)
        socket.push(.toolCall(id: "c1", name: "fake_write", args: [:]))
        try await waitUntil { !model.pendingApprovals.isEmpty }
        socket.push(.done(text: "Timed out.", compute: "ollama", toolsUsed: []))
        try await waitUntil { model.pendingApprovals.isEmpty }

        await model.approve("c1")
        await model.deny("c1")
        #expect(socket.sent.count == 2)
        #expect(module.calls.isEmpty)
    }

    @Test func unknownToolRepliesNotOK() async throws {
        let model = makeModel()
        model.modules = [FakeToolModule()]
        let socket = await sendHi(model)
        socket.push(.toolCall(id: "c1", name: "nope", args: [:]))
        try await waitUntil { socket.sent.count == 3 }
        #expect(socket.sent.last == .toolResult(id: "c1", ok: false, content: "No tool named nope."))
    }

    @Test func throwingToolRepliesWithItsDescription() async throws {
        let model = makeModel()
        model.modules = [FakeToolModule()]
        let socket = await sendHi(model)
        socket.push(.toolCall(id: "c1", name: "fake_fail", args: [:]))
        try await waitUntil { socket.sent.count == 3 }
        #expect(socket.sent.last == .toolResult(id: "c1", ok: false, content: "Calendar access is off."))
    }

    @Test func resultForADroppedSocketIsDropped() async throws {
        let model = makeModel()
        let module = FakeToolModule()
        model.modules = [module]
        let socket = await sendHi(model)
        socket.push(.toolCall(id: "c1", name: "fake_write", args: [:]))
        try await waitUntil { !model.pendingApprovals.isEmpty }
        socket.fail()
        try await waitUntil { model.errorMessage == "Lost connection to BT. Try again." }

        await model.approve("c1")
        #expect(socket.sent.count == 2)
    }

    @Test func errorFrameLeavesTheComposerUsable() async throws {
        let model = makeModel()
        let socket = await sendHi(model)
        socket.push(.error("Response failed. Try again."))
        try await waitUntil { model.errorMessage == "Response failed. Try again." }
        #expect(!model.isSending)

        model.draft = "Again"
        await model.send()
        #expect(socket.sent.last == .message(text: "Again", context: nil))
        #expect(factory.made.count == 1)
    }

    @Test func errorFrameReloadsHistoryToDropUnsavedMessages() async throws {
        let model = makeModel()
        await model.select("s1")
        _ = await sendHi(model)
        #expect(model.turns.count == 2)

        factory.made.last!.push(.error("Conversation is busy. Disconnect voice or wait for the current reply."))
        try await waitUntil { model.turns == api.turns }
        #expect(model.errorMessage == "Conversation is busy. Disconnect voice or wait for the current reply.")
    }

    @Test func droppedSocketReconnectsOnTheNextSend() async throws {
        let model = makeModel()
        let socket = await sendHi(model)
        socket.fail()
        try await waitUntil { model.errorMessage == "Lost connection to BT. Try again." }
        #expect(!model.isSending)

        model.draft = "Still there?"
        await model.send()
        #expect(factory.made.count == 2)
        #expect(factory.made[1].sent == [.hello(tools: []), .message(text: "Still there?", context: nil)])
    }

    @Test func failedWriteRestoresTheDraft() async {
        let model = makeModel()
        factory.sends = .fail
        model.draft = "Hi"
        await model.send()

        #expect(model.draft == "Hi")
        #expect(model.turns.isEmpty)
        #expect(!model.isSending)
        #expect(model.errorMessage != nil)
    }

    @Test func blankDraftSendsNothing() async {
        let model = makeModel()
        model.draft = "   "
        await model.send()
        #expect(factory.made.isEmpty)
    }

    @Test func changingTheAddressClearsTheSelection() async {
        let model = makeModel()
        await model.select("s1")
        model.serverAddress = "http://127.0.0.1:8080"
        #expect(model.selectedSessionID == nil)

        _ = await sendHi(model)
        #expect(factory.urls.last == URL(string: "ws://127.0.0.1:8080/chat/ws")!)
    }

    @Test func retryReloadsAFailedHistory() async {
        let model = makeModel()
        api.historyFails = true
        await model.select("s1")
        #expect(model.errorMessage != nil && model.turns.isEmpty)

        api.historyFails = false
        await model.retry()
        #expect(model.turns == api.turns)
        #expect(model.errorMessage == nil)
    }

    @Test func liveStoreSendsTodayAsksToTheServerInANewConversation() async throws {
        let model = makeModel()
        await model.select("s1")
        let store = AppStore(chat: model)
        let localThreads = store.threads

        let threadID = store.sendToBT("Move CHEM review to after work")

        #expect(threadID == nil)
        #expect(store.threads == localThreads)
        #expect(model.selectedSessionID == nil)
        try await waitUntil { factory.made.last?.sent.last == .message(text: "Move CHEM review to after work", context: nil) }
        #expect(factory.urls.last == URL(string: "wss://bt.example.ts.net/chat/ws")!)
    }

    @Test func roadmapQuestionsStayInTheSameConversationAndSaveOnlyAfterApproval() async throws {
        let model = makeModel()
        let store = AppStore(chat: model)
        store.projects = [Project(id: "notes", name: "Notes", path: "", stack: "Swift")]
        model.modules = [RoadmapModule(store: store)]
        #expect(await store.draftRoadmap(projectID: "notes"))
        #expect(store.route == .bt)
        let socket = factory.made.last!
        #expect(socket.sent.first == .hello(tools: model.modules.flatMap(\.tools)))
        #expect(model.turns.first?.text.contains("Project ID: notes") == true)
        socket.push(.session(id: "roadmap-session"))
        socket.push(.done(text: "What should the first version of Notes do?", compute: "ollama", toolsUsed: []))
        try await waitUntil { !model.isSending }
        #expect(store.projects[0].stages.isEmpty)

        model.draft = "Save and search plain-text notes."
        await model.send()
        #expect(factory.made.count == 1)
        #expect(model.selectedSessionID == "roadmap-session")
        #expect(model.turns.map(\.role) == ["user", "bt", "user"])
        socket.push(.toolCall(id: "create-roadmap", name: "roadmap_create", args: [
            "project_id": "notes", "stages": [["name": "Capture", "tasks": ["Save plain-text notes"]]],
        ]))
        try await waitUntil { !model.pendingApprovals.isEmpty }
        #expect(store.projects[0].stages.isEmpty)
        await model.approve("create-roadmap")
        socket.push(.toolApproved(id: "create-roadmap"))
        try await waitUntil {
            if case .toolResult(id: "create-roadmap", ok: true, content: _) = socket.sent.last { return true }
            return false
        }
        #expect(store.projects[0].stages.first?.name == "Capture")
        #expect(model.pendingApprovals.isEmpty)
        if case let .toolResult(id, ok, _) = socket.sent.last {
            #expect(id == "create-roadmap" && ok)
        } else {
            Issue.record("No successful roadmap tool result")
        }
    }

    @Test func denyingRoadmapCreationLeavesTheProjectUnchanged() async throws {
        let model = makeModel()
        let store = AppStore(chat: model)
        store.projects = [Project(id: "notes", name: "Notes", path: "", stack: "Swift")]
        model.modules = [RoadmapModule(store: store)]
        _ = await store.draftRoadmap(projectID: "notes")
        let socket = factory.made.last!
        socket.push(.toolCall(id: "denied-roadmap", name: "roadmap_create", args: [
            "project_id": "notes", "stages": [["name": "Capture", "tasks": ["Save notes"]]],
        ]))
        try await waitUntil { !model.pendingApprovals.isEmpty }
        await model.deny("denied-roadmap")
        #expect(store.projects[0].stages.isEmpty)
    }

    @Test func startingRoadmapDoesNotInterruptAReplyOrDiscardAnUnsentDraft() async throws {
        let model = makeModel()
        let store = AppStore(chat: model)
        store.projects = [Project(id: "notes", name: "Notes", path: "", stack: "Swift")]
        model.draft = "Keep my draft"
        #expect(await store.draftRoadmap(projectID: "notes") == false)
        #expect(model.draft == "Keep my draft")
        let socket = await sendHi(model)
        let sent = socket.sent
        #expect(await store.draftRoadmap(projectID: "notes") == false)
        #expect(socket.sent == sent)
        #expect(model.isSending)
    }

    @Test(arguments: ["approve", "deny", "stale"])
    func roadmapEditsRequireApprovalAndProtectConcurrentChanges(_ decision: String) async throws {
        let model = makeModel()
        let store = AppStore(chat: model)
        store.projects = [Project(id: "notes", name: "Notes", path: "", stack: "Swift", stages: [
            RoadmapStage(id: "stage", index: 1, name: "Capture", status: .current,
                         tasks: [RoadmapTask(id: "task", title: "Save notes", status: .todo)]),
        ])]
        model.modules = [RoadmapModule(store: store)]
        #expect(await store.editRoadmap(projectID: "notes"))
        #expect(store.route == .bt)
        #expect(model.turns.first?.text.contains("Project ID: notes") == true)
        let socket = factory.made.last!
        socket.push(.toolCall(id: "read-roadmap", name: "roadmap_get", args: ["project_id": "notes"]))
        try await waitUntil { socket.sent.count == 3 }
        #expect(model.pendingApprovals.isEmpty)
        socket.push(.done(text: "What changed in the roadmap?", compute: "ollama", toolsUsed: ["roadmap_get"]))
        try await waitUntil { !model.isSending }
        model.draft = "Mark Save notes done."
        await model.send()
        socket.push(.toolCall(id: "edit-roadmap", name: "roadmap_update", args: [
            "project_id": "notes", "expected_revision": .string(try RoadmapEditing.revision(store.projects[0].stages)),
            "stages": [["id": "stage", "name": "Capture", "tasks": [["id": "task", "title": "Save notes", "status": "done"]]]],
        ]))
        try await waitUntil { !model.pendingApprovals.isEmpty }
        #expect(store.projects[0].stages[0].tasks[0].status == .todo)
        if decision == "stale" { store.projects[0].stages[0].name = "Newer manual title" }
        let before = store.projects
        if decision == "deny" {
            await model.deny("edit-roadmap")
        } else {
            await model.approve("edit-roadmap")
            socket.push(.toolApproved(id: "edit-roadmap"))
            try await waitUntil {
                if case .toolResult(id: "edit-roadmap", ok: _, content: _) = socket.sent.last { return true }
                return false
            }
        }
        #expect(model.pendingApprovals.isEmpty)
        if decision == "approve" {
            #expect(store.projects[0].stages[0].status == .done)
            #expect(store.projects[0].stages[0].progress == 1)
        } else {
            #expect(store.projects == before)
        }
        if case let .toolResult(_, ok, _) = socket.sent.last {
            #expect(ok == (decision == "approve"))
        } else { Issue.record("Missing roadmap edit tool result") }
    }

    @Test func editingRoadmapPreservesAnUnsentDraft() async {
        let model = makeModel()
        let store = AppStore(chat: model)
        store.projects = [Project(id: "notes", name: "Notes", path: "", stack: "Swift", stages: [
            RoadmapStage(index: 1, name: "Build", status: .current),
        ])]
        model.draft = "Keep this question"
        #expect(await store.editRoadmap(projectID: "notes") == false)
        #expect(model.draft == "Keep this question")
        #expect(factory.made.isEmpty)
    }

    @Test func loadingSessionsAlsoLoadsMemories() async {
        let model = makeModel()
        await model.loadSessions()
        #expect(model.memories == api.memories)
    }

    @Test func invalidAddressShowsSetupState() {
        let model = ChatModel()
        model.serverAddress = "bt.example.ts.net"
        #expect(model.endpoints == nil)
        #expect(model.errorMessage == nil)
    }
    // MARK: Provider switching

    @Test func fallbackThenDoneMovesTheConversationAndShowsANotice() async throws {
        let model = makeModel()
        let socket = await sendHi(model)
        socket.push(.fallback(from: "claude", to: "codex", kind: "auth", resetAt: nil))
        try await waitUntil { model.notice != nil }
        #expect(model.notice == "Claude is signed out, so Codex answered.")
        socket.push(.done(text: "Hi", compute: "codex", toolsUsed: [], provider: "codex", fallbackFrom: "claude"))
        try await waitUntil { model.streamingText == nil }
        #expect(model.provider == "codex" && model.fallbackFrom == "claude")
        #expect(model.notice == "Claude is signed out, so Codex answered.")
    }

    @Test func chooseSendsTheProviderWithTheNextMessageOnly() async throws {
        let model = makeModel()
        let socket = await sendHi(model)
        socket.push(.session(id: "s1", provider: "codex", fallbackFrom: "claude"))
        try await waitUntil { model.provider == "codex" }
        socket.push(.done(text: "Hi", compute: "codex", toolsUsed: [], provider: "codex", fallbackFrom: "claude"))
        try await waitUntil { model.streamingText == nil }
        model.choose("claude")
        #expect(model.provider == "claude" && model.fallbackFrom == nil)
        model.draft = "Again"
        await model.send()
        #expect(socket.sent.last == .message(text: "Again", context: nil, provider: "claude"))
        #expect(model.notice == nil)
        socket.push(.done(text: "Ok", compute: "claude", toolsUsed: [], provider: "claude", fallbackFrom: nil))
        try await waitUntil { model.streamingText == nil }
        model.draft = "Third"
        await model.send()
        #expect(socket.sent.last == .message(text: "Third", context: nil))
    }

    @Test func loadingTheListAlsoLoadsProviderStatuses() async throws {
        api.statuses = ["claude", "codex"].map {
            ProviderStatus(key: $0, installed: true, version: nil, signedIn: true, accountLabel: nil, status: "ready", resetAt: nil, message: nil)
        }
        let model = makeModel()
        try await waitUntil { model.providers.map(\.key) == ["claude", "codex"] }
    }

    private static func ready(_ key: String) -> ProviderStatus {
        ProviderStatus(key: key, installed: true, version: nil, signedIn: true, accountLabel: nil, status: "ready", resetAt: nil, message: nil)
    }

    @Test func localModeHasNoSwitch() async throws {
        api.statuses = ["claude", "codex", "ollama"].map(Self.ready)
        let model = makeModel()
        try await waitUntil { model.providers.count == 3 }
        #expect(model.switchOptions == nil)
    }

    @Test func bothSubscriptionsGiveASwitch() async throws {
        api.statuses = ["claude", "codex"].map(Self.ready)
        let model = makeModel()
        try await waitUntil { model.providers.count == 2 }
        #expect(model.switchOptions?.map(\.key) == ["claude", "codex"])
    }

    @Test func failureAfterAFallbackClearsTheNotice() async throws {
        let model = makeModel()
        let socket = await sendHi(model)
        socket.push(.fallback(from: "claude", to: "codex", kind: "auth", resetAt: nil))
        try await waitUntil { model.notice != nil }
        socket.push(.error("Claude and Codex are both unavailable."))
        try await waitUntil { model.streamingText == nil }
        #expect(model.notice == nil)
    }

    @Test func pickOnANewChatSurvivesTheSessionFrame() async throws {
        let model = makeModel()
        model.choose("codex")
        let socket = await sendHi(model)
        socket.push(.session(id: "s9", provider: "claude"))
        try await waitUntil { model.selectedSessionID == "s9" }
        #expect(model.provider == "codex")
    }

    @Test func openingAnotherConversationDropsAPick() async {
        let model = makeModel()
        model.choose("codex")
        await model.select("s1")
        #expect(model.provider == nil)
    }

    @Test func aRejectedSendKeepsThePickForTheNextSend() async throws {
        let model = makeModel()
        model.choose("codex")
        let socket = await sendHi(model)
        socket.push(.error("Conversation is busy."))
        try await waitUntil { !model.isSending }
        model.draft = "Again"
        await model.send()
        guard case .message(_, _, _, _, let provider) = factory.made.last!.sent.last else {
            Issue.record("no message frame"); return
        }
        #expect(provider == "codex")
    }

    @Test func providersFrameMergesByKey() async throws {
        let model = makeModel()
        let socket = await sendHi(model)
        let ready = { (key: String) in ProviderStatus(key: key, installed: true, version: nil, signedIn: true, accountLabel: nil,
                                                     status: "ready", resetAt: nil, message: nil) }
        socket.push(.session(id: "s1", provider: "claude", providers: [ready("claude"), ready("codex")]))
        try await waitUntil { model.providers.count == 2 }
        let limited = ProviderStatus(key: "codex", installed: true, version: nil, signedIn: true, accountLabel: nil,
                                     status: "limited", resetAt: nil, message: nil)
        socket.push(.providers([limited]))
        try await waitUntil { model.providers.last?.status == "limited" }
        #expect(model.providers.map(\.key) == ["claude", "codex"])
    }
}

@MainActor
private func waitUntil(_ condition: @MainActor () -> Bool) async throws {
    for _ in 0..<200 {
        if condition() { return }
        try await Task.sleep(for: .milliseconds(5))
    }
    Issue.record("Condition never became true")
}

private final class FakeChatAPI: ChatAPI, @unchecked Sendable {
    var pendingRequests: [ServerRequest] = []
    var answers: [(String, String)] = []
    var requestsDelay: Duration = .zero

    func requests() async throws -> [ServerRequest] {
        let snapshot = pendingRequests
        try await Task.sleep(for: requestsDelay)
        return snapshot
    }
    func answer(requestID: String, decision: String, feedback: String?) async throws {
        if let answerError { throw answerError }
        answers.append((requestID, decision))
    }
    var answerError: (any Error)?

    let summaries = [ChatSessionSummary(id: "s1", label: "Chemistry", updatedAt: 2)]
    let turns = [ChatTurn(id: "t1", ts: 1, role: "user", text: "Study plan", compute: nil)]

    /// Run before the answer, so a test can finish a newer load first.
    var beforeSessions: (@MainActor () async throws -> Void)?
    var beforeMemories: (@MainActor () async -> Void)?
    var memories = [ServerMemory(name: "lab-room", description: "Lab is in 210", type: "user", updated: "2026-10-21T18:05:00Z")]
    var beforeHistory: (@MainActor () async -> Void)?
    var historyFails = false
    var memoriesError: (any Error)?

    func memories() async throws -> [ServerMemory] {
        await beforeMemories?()
        if let memoriesError { throw memoriesError }
        try Task.checkCancellation()  // as URLSession does
        return memories
    }
    var statuses: [ProviderStatus] = []
    func providers() async throws -> [ProviderStatus] { statuses }

    func sessions(matching query: String, limit: Int) async throws -> [ChatSessionSummary] {
        try await beforeSessions?()
        return summaries
    }
    func history(sessionID: String, branchID: String?, limit: Int) async throws -> [ChatTurn] {
        await beforeHistory?()
        if historyFails { throw SendFailed() }
        return turns
    }
}

private struct SendFailed: Error {}

@MainActor
private final class FakeToolModule: ToolModule {
    let id: String
    let snapshot: String?
    let tools: [ToolDefinition]
    var calls: [String] = []

    init(id: String = "fake", snapshot: String? = nil) {
        self.id = id
        self.snapshot = snapshot
        tools = [
            ToolDefinition(name: "\(id)_read", description: "Read a thing."),
            ToolDefinition(name: "\(id)_write", description: "Write a thing.", needsApproval: true),
            ToolDefinition(name: "\(id)_fail", description: "Fail."),
        ]
    }

    func call(_ name: String, arguments: Data) async throws -> String {
        calls.append(name)
        switch name {
        case "\(id)_read": return "read " + String(decoding: arguments, as: UTF8.self)
        case "\(id)_write": return "wrote"
        default: throw ToolError.failed("Calendar access is off.")
        }
    }
}

private final class FakeChatSocket: ChatSocket, @unchecked Sendable {
    private let lock = NSLock()
    private var _sent: [ClientFrame] = []
    /// `untilClosed` holds each send until the connection goes, and then fails it.
    enum Sends { case work, fail, untilClosed }
    var sends: Sends
    private(set) var isClosed = false
    private let inbox: AsyncThrowingStream<ServerFrame, any Error>
    private let continuation: AsyncThrowingStream<ServerFrame, any Error>.Continuation
    private var iterator: AsyncThrowingStream<ServerFrame, any Error>.AsyncIterator

    init(_ sends: Sends) {
        self.sends = sends
        (inbox, continuation) = AsyncThrowingStream.makeStream()
        iterator = inbox.makeAsyncIterator()
    }

    var sent: [ClientFrame] { lock.withLock { _sent } }

    func push(_ frame: ServerFrame) { continuation.yield(frame) }
    func fail() { continuation.finish(throwing: SendFailed()) }

    func send(_ frame: ClientFrame) async throws {
        while sends == .untilClosed, !isClosed { try await Task.sleep(for: .milliseconds(5)) }
        if sends != .work { throw SendFailed() }
        lock.withLock { _sent.append(frame) }
    }

    func receive() async throws -> ServerFrame {
        guard let frame = try await iterator.next() else { throw SendFailed() }
        return frame
    }

    func close() {
        isClosed = true
        continuation.finish(throwing: SendFailed())
    }
}

/// Holds whatever waits on it until a test opens it.
@MainActor
final class Gate {
    private(set) var isWaiting = false
    private var isOpen = false
    func open() { isOpen = true }
    func wait() async {
        isWaiting = true
        while !isOpen { try? await Task.sleep(for: .milliseconds(5)) }
    }
}

@MainActor
private final class FakeSocketFactory {
    var made: [FakeChatSocket] = []
    var urls: [URL] = []
    var sends = FakeChatSocket.Sends.work

    func make(_ url: URL) -> any ChatSocket {
        let socket = FakeChatSocket(sends)
        made.append(socket)
        urls.append(url)
        return socket
    }

}
