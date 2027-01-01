import Foundation
import Testing
@testable import BTKit

@MainActor
@Suite struct InboxJobTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }

    private struct Fixture: Decodable {
        struct Exchange: Decodable { let send: JSONValue, receive: JSONValue }
        let entry: ChangeEntry, delegate: Exchange, stale: Exchange, cancel: Exchange
    }

    private func fixture() throws -> Fixture {
        let root = URL(fileURLWithPath: #filePath).pathComponents.dropLast(5).joined(separator: "/")
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: URL(fileURLWithPath: root + "/server/tests/fixtures/direct/jobs.json")))
    }

    private func job(_ state: String, revision: Int = 1, _ more: [String: JSONValue] = [:]) throws -> ChangeEntry {
        guard case .object(let fields)? = try fixture().entry.state else { throw CancellationError() }
        return ChangeEntry(
            kind: "job", id: "job-1", revision: revision, deleted: false,
            state: .object(fields.merging(["session_id": "s-1", "state": .string(state)]) { $1 }.merging(more) { $1 })
        )
    }

    private func question(_ state: String = "proposed", revision: Int = 1) -> [ChangeEntry] {
        [
            ChangeEntry(kind: "pitch", id: "p", revision: 1, deleted: false, state: [
                "provider": "job", "title": "A Firefly job asks to run memory_write", "text": "It asks.", "created_at": 1000,
            ]),
            ChangeEntry(kind: "action", id: "a", revision: revision, deleted: false, state: [
                "pitch_id": "p", "summary": "memory_write name=x", "state": .string(state), "job_id": "job-1", "created_at": 1000,
            ]),
        ]
    }

    private func frame(_ entries: [ChangeEntry], seq: Int = 1, live: Bool = false) throws -> JSONValue {
        let page = ChangePage(live: live, epoch: "e1", seq: seq, reset: !live, more: false, entries: entries)
        guard case .object(let fields) = try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(page)) else { return .null }
        return .object(fields.merging(["type": "changes", "v": 2]) { $1 })
    }

    private func push(_ entries: [ChangeEntry], seq: Int) throws {
        hub.sockets.last?.push(try JSONEncoder().encode(frame(entries, seq: seq, live: true)))
    }

    /// Home would list each silent one as finished work, and its conversation isn't in Chat.
    @Test func scheduledChecksArentTheOwnersJobs() throws {
        let check = try job("completed", ["session_id": "inbox", "kind": "check", "silent": 1])
        #expect(InboxModel.jobs(in: [check]).isEmpty)
        #expect(InboxModel.jobs(in: [try job("completed")]).count == 1)
    }

    /// Chat open on a conversation of two turns, with these entries read.
    private func opened(_ entries: [ChangeEntry]) async throws -> (InboxModel, ChatModel) {
        hub.pages = [try frame(entries)]
        hub.history["s-1"] = [("user", "Hi"), ("bt", "Hello")]
        let direct = try setup.coordinator(), hub = hub
        let inbox = InboxModel(direct: direct)
        let chat = ChatModel(direct: direct, defaults: nil, makeAPI: { _ in HubAPI(hub: hub) })
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { inbox.canDecide }
        await chat.select("s-1")
        return (inbox, chat)
    }

    private func receipt(_ asked: [String: JSONValue], _ result: JSONValue = [:]) -> [String: JSONValue] {
        ["type": "command_receipt", "request_id": asked["request_id"]!, "name": "x", "result": result]
    }

    // MARK: Commands

    @Test func framesMatchTheSharedFixture() throws {
        let fixture = try fixture()
        #expect(InboxModel.delegation(
            "cmd-1", "Research the interviews", sessionID: "session-1", branchID: "main", turnID: "turn-1", provider: "claude"
        ).json == fixture.delegate.send)
        #expect(InboxModel.cancellation("cmd-2", "job-1", revision: 1).json == fixture.cancel.send)
        guard case .error(let refusal) = try JSONDecoder().decode(DirectReply.self, from: JSONEncoder().encode(fixture.stale.receive)) else {
            Issue.record("not a refusal"); return
        }
        #expect(refusal.code == "conflict" && refusal.revision == 1)
    }

    @Test func delegatingSendsTheDraftAndTheLastMessageOnScreen() async throws {
        let (inbox, chat) = try await opened([])
        var asked: [[String: JSONValue]] = []
        hub.onCommand = { asked.append($0); return receipt($0) }
        #expect(chat.delegationProblem(inbox) != nil)  // nothing written yet
        chat.draft = " Research it "
        await chat.delegate(to: inbox)
        #expect(asked.count == 1 && asked[0]["name"] == "delegate" && asked[0]["args"] == [
            "session_id": "s-1", "branch_id": "main", "turn_id": .string(chat.turns[1].id), "instruction": "Research it", "provider": "claude",
        ])
        // The model on this Mac was never asked.
        #expect(chat.draft.isEmpty && setup.provider.starts == 0 && hub.count("begin") == 0)
    }

    @Test func aNewChatCanStartWithAJob() async throws {
        let (inbox, chat) = try await opened([])
        chat.startNewConversation()
        var asked: [[String: JSONValue]] = []
        hub.onCommand = { asked.append($0); return receipt($0, ["session_id": "s-2"]) }
        hub.history["s-2"] = [("user", "Research it")]
        chat.draft = "Research it"
        #expect(chat.delegationProblem(inbox) == nil)
        await chat.delegate(to: inbox)
        #expect(asked.map { $0["args"] } == [[
            "session_id": "", "branch_id": "main", "turn_id": "", "instruction": "Research it", "provider": "claude",
        ]])
        // The conversation it opened is on screen, with the request as its first message.
        try await eventually { chat.turns.map(\.text) == ["Research it"] }
        #expect(chat.selectedSessionID == "s-2" && chat.draft.isEmpty)
    }

    @Test func aChatOpenedMeanwhileKeepsTheScreen() async throws {
        let (inbox, chat) = try await opened([])
        chat.startNewConversation()
        hub.onCommand = { receipt($0, ["session_id": "s-2"]) }
        hub.dropReplyTo = "command"
        chat.draft = "Research it"
        await chat.delegate(to: inbox)
        await chat.select("s-1")
        try await eventually { inbox.canDecide }
        #expect(chat.selectedSessionID == "s-1" && chat.draft.isEmpty)
    }

    @Test func aLostReceiptIsAskedForAndTheDraftWaits() async throws {
        let (inbox, chat) = try await opened([])
        hub.onCommand = { receipt($0) }
        hub.dropReplyTo = "command"
        chat.draft = "Research it"
        await chat.delegate(to: inbox)
        #expect(chat.draft == "Research it" && inbox.isChecking && chat.delegationProblem(inbox) != nil)
        try await eventually { inbox.canDecide }
        #expect(chat.draft.isEmpty && hub.count("command") == 1 && hub.count("command_status") == 1)
    }

    @Test func aDelegationThatNeverArrivedKeepsTheDraft() async throws {
        let (inbox, chat) = try await opened([])
        hub.dropRequest = "command"
        chat.draft = "Research it"
        await chat.delegate(to: inbox)
        try await eventually { inbox.canDecide }
        #expect(chat.draft == "Research it" && inbox.problem == .init(about: "s-1", text: InboxModel.notDelegated))
    }

    @Test func aRefusedDelegationKeepsTheDraft() async throws {
        let (inbox, chat) = try await opened([])
        hub.onCommand = { _ in ["type": "error", "code": "not_found", "message": "That message isn't in this conversation."] }
        chat.draft = "Research it"
        await chat.delegate(to: inbox)
        #expect(chat.draft == "Research it" && inbox.problem?.about == "s-1" && inbox.canDecide)
    }

    @Test func cancellingFollowsAJobThatKeepsMoving() async throws {
        let (inbox, _) = try await opened([try job("running", revision: 3)])
        var asked: [JSONValue?] = []
        hub.onCommand = {
            asked.append($0["args"])
            return asked.count == 1 ? ["type": "error", "code": "conflict", "message": "Changed.", "revision": 5] : receipt($0)
        }
        await inbox.cancel(inbox.jobs[0])
        #expect(asked == [["job_id": "job-1", "revision": 3], ["job_id": "job-1", "revision": 5]] && inbox.problem == nil)
    }

    @Test func aStoppedJobThatNeedsReviewCanStillBeEnded() async throws {
        let (inbox, _) = try await opened([try job("needs_review", ["cancel_requested": 1])])
        #expect(inbox.jobs[0].isStopping && inbox.jobs[0].canCancel)
    }

    @Test func offlineAJobCanBeReadButNotChanged() async throws {
        let (inbox, chat) = try await opened([try job("running")])
        hub.goDown()
        try await eventually { !inbox.canDecide }
        chat.draft = "Research it"
        await chat.delegate(to: inbox)
        await inbox.cancel(inbox.jobs[0])
        #expect(inbox.jobs.count == 1 && inbox.lastHeard != nil && chat.draft == "Research it")
        hub.isUp = true
        try await eventually { inbox.canDecide }
        #expect(hub.count("command") == 0)
    }

    // MARK: What it shows

    @Test func anOlderSnapshotReplacesNeitherAResultNorANewerApproval() async throws {
        let (inbox, _) = try await opened([try job("completed", revision: 9, ["outcome": "Done", "result_turn_id": "t"])] + question("approved", revision: 2))
        try push([try job("running", revision: 4), question()[1]], seq: 2)
        try push([ChangeEntry(kind: "job", id: "marker", revision: 1, deleted: false, state: try job("queued").state)], seq: 3)
        try await eventually { inbox.jobs.count == 2 }
        #expect(inbox.jobs.first { $0.id == "job-1" }?.state == .completed && inbox.pitches[0].actions[0].state == .approved)
        // The same after a restart, before any server answers.
        let later = InboxModel(direct: try setup.coordinator())
        #expect(later.jobs.first { $0.id == "job-1" }?.state == .completed && !later.isCurrent)
    }

    @Test func aBlockedJobIsInInboxAndAQuestionStandsForItsJob() async throws {
        let (inbox, _) = try await opened([try job("paused", ["reason": "Waiting for your approval in Inbox."])] + question())
        #expect(inbox.blockedJobs().isEmpty && inbox.questions(of: inbox.jobs[0]).map(\.id) == ["p"] && inbox.waiting == .available(1))
        try push([try job("paused", revision: 2, ["reason": "Waiting for your Mac to connect."]), question("declined", revision: 2)[1]], seq: 2)
        try await eventually { !inbox.blockedJobs().isEmpty }
        #expect(InboxText.status(inbox.jobs[0]).label == "Waiting for your Mac to connect." && inbox.questions(of: inbox.jobs[0]).isEmpty)
        #expect(inbox.blockedJobs(query: "interviews").count == 1 && inbox.blockedJobs(query: "gym").isEmpty)
    }

    @Test func aResultTheFeedNamesIsReadIntoTheConversation() async throws {
        let (inbox, chat) = try await opened([try job("running")])
        hub.history["s-1"]?.append(("bt", "RESULT"))
        try push([try job("completed", revision: 2, ["result_turn_id": .string(hub.turnID("s-1", 2))])], seq: 2)
        try await eventually { !chat.missing(from: inbox.jobs).isEmpty }
        await chat.reloadHistory()
        #expect(chat.turns.last?.text == "RESULT" && chat.missing(from: inbox.jobs).isEmpty)
    }

    @Test func everyStateHasItsOwnWords() throws {
        let states = ["queued", "running", "settling", "completed", "failed", "cancelled", "paused", "needs_review", "new one"]
        let labels = try states.map { state in
            var direct = ChangeCache()
            direct = direct.applying(ChangePage(live: false, epoch: "e", seq: 1, reset: true, more: false, entries: [try job(state)])).cache
            return InboxText.status(try #require(direct.entries.first.flatMap(InboxJob.init))).label
        }
        #expect(Set(labels).count == states.count)
    }
}
