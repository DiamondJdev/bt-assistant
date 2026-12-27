import Foundation
import Testing
@testable import BTKit

@MainActor
@Suite struct InboxTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }

    private struct Fixture: Decodable {
        struct Exchange: Decodable { let send: JSONValue, receive: JSONValue }
        let entries: [ChangeEntry], stale: Exchange, decide: Exchange
    }

    private func fixture() throws -> Fixture {
        let root = URL(fileURLWithPath: #filePath).pathComponents.dropLast(5).joined(separator: "/")
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: URL(fileURLWithPath: root + "/server/tests/fixtures/direct/inbox.json")))
    }

    private func pitch(_ id: String = "p", at time: Double = 1000, provider: String = "bt") -> ChangeEntry {
        ChangeEntry(kind: "pitch", id: id, revision: 1, deleted: false, state: [
            "id": .string(id), "provider": .string(provider), "title": "Gym", "text": "Want me to add these?", "created_at": .number(time),
        ])
    }

    private func action(
        _ id: String, _ state: String = "proposed", revision: Int = 1, group: String = "", position: Int = 0, pitch: String = "p", outcome: String? = nil
    ) -> ChangeEntry {
        ChangeEntry(kind: "action", id: id, revision: revision, deleted: false, state: [
            "id": .string(id), "pitch_id": .string(pitch), "branch_id": "main", "group": .string(group), "position": .number(Double(position)),
            "kind": "ledger", "summary": .string("Do \(id)"), "state": .string(state), "outcome": outcome.map(JSONValue.string) ?? .null,
            "created_at": 1000, "updated_at": 1000,
        ])
    }

    private func branch(_ id: String, _ revision: Int) -> ChangeEntry {
        ChangeEntry(kind: "branch", id: "\(id)/main", revision: revision, deleted: false, state: [:])
    }

    private func frame(_ entries: [ChangeEntry], seq: Int = 1, live: Bool = false) throws -> JSONValue {
        let page = ChangePage(live: live, epoch: "e1", seq: seq, reset: !live, more: false, entries: entries)
        guard case .object(let fields) = try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(page)) else { return .null }
        return .object(fields.merging(["type": "changes", "v": 2]) { $1 })
    }

    private func push(_ entries: [ChangeEntry], seq: Int) throws {
        hub.sockets.last?.push(try JSONEncoder().encode(frame(entries, seq: seq, live: true)))
    }

    /// Connected, with these entries read.
    private func inbox(_ entries: [ChangeEntry]) async throws -> (InboxModel, DirectTurnCoordinator) {
        hub.pages = [try frame(entries)]
        let direct = try setup.coordinator()
        let inbox = InboxModel(direct: direct)
        direct.use(server: setup.url)
        try await eventually { inbox.canDecide }
        return (inbox, direct)
    }

    private func receipt(_ asked: [String: JSONValue]) -> [String: JSONValue] {
        ["type": "command_receipt", "request_id": asked["request_id"]!, "name": "decide", "result": ["actions": []]]
    }

    // MARK: What it shows

    @Test func pitchesComeFromTheFeedWithTheirActionsInOrder() async throws {
        let (inbox, _) = try await inbox([
            pitch("new", at: 2000), action("c", position: 2, pitch: "new"), pitch(), branch("p", 3),
            action("b", group: "Promote", position: 1), action("a", group: "Pause"), action("stray", pitch: "unknown"),
        ])
        #expect(inbox.pitches.map(\.id) == ["p", "new"])
        let first = inbox.pitches[0]
        #expect(first.title == "Gym" && first.text == "Want me to add these?" && first.replies == 2 && inbox.pitches[1].replies == 0)
        #expect(first.groups.map(\.name) == ["Pause", "Promote"] && first.groups.map { $0.actions.map(\.id) } == [["a"], ["b"]])
        #expect(inbox.waiting == .available(2))
    }

    @Test func liveOutcomesReplaceWhatIsShown() async throws {
        let (inbox, _) = try await inbox([pitch(), action("a"), action("b", position: 1), action("c", position: 2), action("d", position: 3)])
        try push([
            action("a", "succeeded", revision: 4, outcome: "Added."), action("b", "failed", revision: 4, position: 1, outcome: "It was full."),
            action("c", "uncertain", revision: 4, position: 2, outcome: "Lost track."), action("d", "superseded", revision: 3, position: 3, outcome: "Changed."),
        ], seq: 2)
        try await eventually { inbox.pitches[0].actions[0].state == .succeeded }
        #expect(inbox.pitches[0].actions.map(\.outcome) == ["Added.", "It was full.", "Lost track.", "Changed."])
        #expect(inbox.pitches[0].actions.filter(\.canApprove).map(\.id) == ["b"])
        // Only the owner can say what happened, so it still counts.
        #expect(inbox.waiting == .available(1) && inbox.pitches[0].isResolved == false)
    }

    @Test func aStateFromANewerServerIsShownButNotDecided() async throws {
        let (inbox, _) = try await inbox([pitch(), action("a", "teleported")])
        #expect(inbox.pitches[0].actions.map(\.state) == [.unknown] && inbox.pitches[0].actions[0].canApprove == false)
    }

    @Test func filtersFollowWhoAsksAndWhatIsLeft() async throws {
        let (inbox, _) = try await inbox([
            pitch(), action("a"), pitch("agent", at: 1500, provider: "mcp"), action("b", pitch: "agent"), pitch("done", at: 1700), action("c", "declined", pitch: "done"),
        ])
        func ids(_ filter: InboxModel.Filter, _ query: String = "") -> [String] { inbox.shown(filter, query: query).map(\.id) }
        #expect(ids(.all) == ["p", "agent", "done"] && ids(.pitches) == ["p", "done"] && ids(.approvals) == ["agent"] && ids(.resolved) == ["done"])
        #expect(ids(.all, "do b") == ["agent"] && ids(.all, "gym").count == 3 && ids(.all, "nope").isEmpty)
    }

    @Test func chatLeavesAgentCallsToInbox() async throws {
        let (inbox, _) = try await inbox([pitch(provider: "mcp"), action("call", "succeeded")])
        #expect(inbox.holds("call") && !inbox.holds("live-request") && !inbox.holds("p"))
    }

    /// The pitch has the first version's words. A later version's are only on its action.
    @Test func aNewVersionShowsItsOwnWords() async throws {
        func draft(_ id: String, _ state: String, position: Int, detail: String) -> ChangeEntry {
            let entry = action(id, state, position: position)
            guard case .object(let fields)? = entry.state else { return entry }
            return ChangeEntry(kind: "action", id: id, revision: 1, deleted: false, state: .object(fields.merging(["detail": .string(detail)]) { $1 }))
        }
        let (inbox, _) = try await inbox([
            pitch(), draft("a", "superseded", position: 0, detail: "Want me to add these?"), draft("b", "proposed", position: 1, detail: "Shorter."), draft("c", "proposed", position: 2, detail: "Want me to"), action("d", position: 3),
        ])
        let pitch = inbox.pitches[0]
        #expect(pitch.actions.map(pitch.unread) == [nil, "Shorter.", "Want me to", nil])
    }

    // MARK: Decisions

    @Test func aDecisionSendsThePairsOnScreen() async throws {
        let (inbox, _) = try await inbox([pitch(), action("a", revision: 3), action("b", position: 1), action("c", position: 2)])
        var asked: [[String: JSONValue]] = []
        hub.onCommand = { asked.append($0); return receipt($0) }
        inbox.toggle(inbox.pitches[0].actions[1])
        await inbox.decide(.approve, inbox.chosen(in: inbox.pitches[0]))
        #expect(asked.count == 1 && asked[0]["name"] == "decide" && asked[0]["args"] == [
            "decision": "approve", "actions": [["action_id": "a", "revision": 3], ["action_id": "c", "revision": 1]],
        ])
        #expect(inbox.problem == nil && inbox.canDecide)
    }

    @Test func framesMatchTheSharedFixture() async throws {
        let fixture = try fixture()
        let (inbox, _) = try await inbox(fixture.entries)
        #expect(inbox.pitches.map(\.id) == ["pitch-1"] && inbox.pitches[0].isFromAgent)
        let action = try #require(inbox.pitches[0].actions.first)
        #expect(action.state == .proposed && action.summary == "memory_write name=wire-fact" && action.canApprove)
        #expect(InboxModel.command("cmd-1", .approve, [action]).json == fixture.decide.send)
        func reply(_ value: JSONValue) throws -> DirectReply { try JSONDecoder().decode(DirectReply.self, from: JSONEncoder().encode(value)) }
        guard case .commandReceipt(let receipt) = try reply(fixture.decide.receive) else { Issue.record("not a receipt"); return }
        #expect(receipt.name == "decide")
        guard case .error(let refusal) = try reply(fixture.stale.receive) else { Issue.record("not a refusal"); return }
        #expect(refusal.code == "conflict" && refusal.message.contains(action.summary))
    }

    @Test func aRefusedDecisionSaysWhyAndCanBeMadeAgain() async throws {
        let (inbox, _) = try await inbox([pitch(), action("a")])
        hub.onCommand = { _ in ["type": "error", "code": "conflict", "message": "Nothing was decided: Do a."] }
        await inbox.decide(.approve, inbox.pitches[0].actions)
        #expect(inbox.problem == .init(about: "p", text: "Nothing was decided: Do a.") && inbox.canDecide)
        hub.onCommand = { receipt($0) }
        await inbox.decide(.decline, inbox.pitches[0].actions)
        #expect(inbox.problem == nil)
    }

    @Test func nothingIsDecidedOffline() async throws {
        let (inbox, _) = try await inbox([pitch(), action("a")])
        hub.goDown()
        try await eventually { !inbox.canDecide }
        #expect(inbox.pitches.map(\.id) == ["p"])
        await inbox.decide(.approve, inbox.pitches[0].actions)
        hub.isUp = true
        try await eventually { inbox.canDecide }
        // It wasn't kept for later either.
        #expect(hub.count("command") == 0 && hub.count("command_status") == 0)
    }

    @Test func aLostReceiptIsAskedForBeforeAnythingElseIsDecided() async throws {
        let (inbox, _) = try await inbox([pitch(), action("a")])
        var asked: [[String: JSONValue]] = []
        hub.onCommand = { asked.append($0); return receipt($0) }
        hub.dropReplyTo = "command"
        await inbox.decide(.approve, inbox.pitches[0].actions)
        #expect(inbox.isChecking && !inbox.canDecide)
        try await eventually { inbox.canDecide }
        #expect(hub.count("command") == 1 && hub.count("command_status") == 1 && inbox.problem == nil)
        #expect(asked[0]["request_id"] == asked[1]["request_id"])
    }

    @Test func aDecisionThatNeverArrivedIsOfferedAgain() async throws {
        let (inbox, _) = try await inbox([pitch(), action("a")])
        hub.dropRequest = "command"
        await inbox.decide(.approve, inbox.pitches[0].actions)
        try await eventually { inbox.canDecide }
        #expect(inbox.problem?.text == InboxModel.neverArrived && hub.count("command") == 1)
    }

    @Test func anotherServerIsNotAskedAboutADecision() async throws {
        let (inbox, direct) = try await inbox([pitch(), action("a")])
        hub.dropReplyTo = "command"
        hub.onCommand = { asked in
            // The owner changes the address while the answer is on its way.
            direct.use(server: URL(string: "https://other.example")!)
            return receipt(asked)
        }
        await inbox.decide(.approve, inbox.pitches[0].actions)
        try await eventually { inbox.canDecide }
        #expect(hub.count("command_status") == 0 && inbox.problem == nil && !inbox.isChecking)
    }

    // MARK: Discussing

    @Test func chatGetsItsDraftBackAfterAPitchIsClosed() async throws {
        let (_, direct) = try await inbox([pitch(), action("a")])
        let chat = ChatModel(direct: direct)
        await chat.select("other")
        chat.draft = "half a message"
        let visit = InboxVisit(chat: chat, pitchID: "p")
        await visit.begin()
        #expect(chat.selectedSessionID == "p" && chat.draft.isEmpty)
        chat.draft = "only the first one"
        await visit.end()
        #expect(chat.selectedSessionID == "other" && chat.draft == "half a message")
    }

    /// It was on its way when the pitch was opened, and the box is Inbox's then.
    @Test func aChatMessageThatFailsDuringAVisitGoesBackToChat() async throws {
        let (_, direct) = try await inbox([pitch(), action("a")])
        let chat = ChatModel(direct: direct)
        await chat.select("other")
        let sent = SentTurn(view: chat.view, turnID: "t")
        chat.draft = "typed since"
        let visit = InboxVisit(chat: chat, pitchID: "p")
        await visit.begin()
        chat.draft = "a reply to the pitch"
        chat.takeBack("the failed one", [], shownAs: sent)
        #expect(chat.draft == "a reply to the pitch")
        await visit.end()
        #expect(chat.draft == "the failed one\ntyped since")
    }

    @Test func aDraftSurvivesOpeningAnotherChatFromAPitch() async throws {
        let (_, direct) = try await inbox([pitch(), action("a")])
        let chat = ChatModel(direct: direct)
        await chat.select("other")
        chat.draft = "half a message"
        let visit = InboxVisit(chat: chat, pitchID: "p")
        await visit.begin()
        // A notification for a third chat, clicked before the pitch's window has gone.
        await chat.select("third")
        await visit.end()
        #expect(chat.selectedSessionID == "third" && chat.draft == "half a message")
    }

    // MARK: Freshness

    @Test func cachedItemsSayHowOldTheyAre() async throws {
        let (first, direct) = try await inbox([pitch(), action("a")])
        #expect(first.isCurrent)
        let read = try #require(first.lastHeard)
        #expect(abs(read.timeIntervalSinceNow) < 60)
        direct.use(server: nil)
        try await eventually { !first.isCurrent }
        #expect(first.waiting == .stale(1))

        let second = InboxModel(direct: try setup.coordinator())
        #expect(second.pitches.map(\.id) == ["p"] && second.lastHeard == read && second.waiting == .stale(1) && !second.canDecide)
    }

    @Test func anInboxNeverReadDoesNotLookEmpty() throws {
        let inbox = InboxModel(direct: try setup.coordinator())
        #expect(inbox.waiting == .unavailable(InboxModel.neverRead) && inbox.lastHeard == nil)
    }

    @Test func theMenuBarCountsWhatWaits() async throws {
        let (inbox, _) = try await inbox([pitch(), action("a"), action("b", position: 1)])
        let glance = GlanceState(store: AppStore(inbox: inbox, liveDataOnly: true), at: Date())
        #expect(glance.rows.first?.title == "1 waiting in Inbox" && glance.hero == .pitch(id: "p", title: "Gym", count: 1))
        #expect(GlanceState(store: AppStore(liveDataOnly: true), at: Date()).rows.first?.title == "Inbox unavailable")
    }

    // MARK: Words

    @Test func everyStateButWaitingSaysWhatHappened() async throws {
        let states: [InboxAction.State] = [.approved, .running, .uncertain, .failed, .succeeded, .declined, .superseded, .cancelled, .unknown]
        let (inbox, _) = try await inbox([pitch(), action("p0")] + states.enumerated().map { action("a\($0)", $1.rawValue, position: $0 + 1) })
        let labels = inbox.pitches[0].actions.map { InboxText.status($0)?.label }
        #expect(labels.first == .some(nil) && Set(labels.dropFirst().compactMap { $0 }).count == states.count)
        let warned = inbox.pitches[0].actions.filter { InboxText.status($0)?.hue == .warn }.map(\.state)
        #expect(warned == [.uncertain, .failed, .superseded, .cancelled])
    }

    @Test func timeIsLabeledOnlyAfterAGap() async throws {
        let (inbox, _) = try await inbox([pitch("a", at: 0), pitch("b", at: 60 * 29), pitch("c", at: 60 * 59)])
        #expect(inbox.pitches.indices.map { InboxText.startsNewTime(at: $0, in: inbox.pitches) } == [true, false, true])
    }

    @Test func anOldInboxSaysWhenItWasRead() {
        let calendar = Calendar(identifier: .gregorian), now = Date(timeIntervalSince1970: 1_000_000)
        let time = ChatText.time(now, now: now, calendar: calendar)
        #expect(InboxText.age(now, now: now, calendar: calendar).contains(time))
        #expect(!InboxText.age(nil, now: now, calendar: calendar).isEmpty)
    }

    @Test func theCountOnHomeNeverPassesOffUnknownAsClear() {
        let clear = InboxText.home(.available(0))
        #expect(clear.number == "0" && clear.detail == "Nothing needs you.")
        #expect(InboxText.home(.available(2)).number == "2" && InboxText.home(.stale(2)).detail != nil)
        for unknown in [SourceState<Int>.stale(0), .unavailable("Why."), .loading] { #expect(InboxText.home(unknown).number == nil && InboxText.home(unknown).detail != clear.detail) }
    }
}
