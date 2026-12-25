import Foundation
import Testing
@testable import BTKit

/// Editing, asking again, looking at another version, and copying a conversation.
@MainActor
@Suite struct ChatBranchTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }

    /// A chat with "Hi" and "Hello!" in it.
    private func talking() async throws -> ChatModel {
        let hub = hub
        let chat = ChatModel(direct: try setup.coordinator(), makeAPI: { _ in HubAPI(hub: hub) })
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true }
        await say("Hi", in: chat)
        #expect(texts(chat) == ["Hi", "Hello!"])
        return chat
    }

    private func say(_ text: String, in chat: ChatModel) async {
        chat.draft = text
        await chat.send()
    }

    private func texts(_ chat: ChatModel) -> [String] { chat.turns.map(\.text) }

    @Test func anEditIsANewVersionAndTheOldOneStays() async throws {
        let chat = try await talking()
        await say("More", in: chat)
        chat.draft = "half a thought"
        chat.edit(chat.turns[2])
        #expect(chat.draft == "More" && chat.editing?.id == "s-1-2")
        chat.draft = "Better"
        await chat.send()
        #expect(texts(chat) == ["Hi", "Hello!", "Better", "Hello!"] && chat.branchID == "b-1")
        #expect(chat.editing == nil && chat.draft == "half a thought")
        #expect(chat.turns[2].alternatives == ["main", "b-1"] && chat.turns[0].alternatives == [])
        #expect(provider.bodies[2]["resume_ref"] == .null && provider.bodies[2]["seen_revision"] == 0)

        await chat.show(branch: "main")
        #expect(texts(chat) == ["Hi", "Hello!", "More", "Hello!"] && chat.branchID == "main" && hub.count("begin") == 3)
        await say("On", in: chat)
        #expect(hub.history["s-1"]?.count == 6 && hub.history["s-1#b-1"]?.count == 4 && chat.branchID == "main")
        #expect(provider.bodies[3]["resume_ref"] == "native-1")
    }

    @Test func askingAgainRepeatsTheMessageOnANewBranch() async throws {
        let chat = try await talking()
        chat.draft = "typing"
        await chat.askAgain(chat.turns[1])  // from the reply
        #expect(texts(chat) == ["Hi", "Hello!"] && chat.branchID == "b-1" && chat.draft == "typing")
        await chat.askAgain(chat.turns[0])  // from the message
        #expect(chat.branchID == "b-2" && chat.turns[0].alternatives == ["main", "b-1", "b-2"] && provider.starts == 3)
    }

    @Test func pagesStopAtBothEnds() {
        let branches = ["main", "b", "c"]
        let pages = branches.map { VersionPages(branches, showing: $0) }
        #expect(pages.map { $0?.label } == ["1 of 3", "2 of 3", "3 of 3"])
        #expect(pages.map { $0?.previous } == [nil, "main", "b"] && pages.map { $0?.next } == ["b", "c", nil])
        #expect(VersionPages([], showing: "main") == nil && VersionPages(["main"], showing: "main") == nil)
    }

    @Test func cancellingAnEditBringsTheDraftBack() async throws {
        let chat = try await talking()
        chat.draft = "half"
        chat.edit(chat.turns[0])
        chat.edit(chat.turns[0])  // twice must not lose the draft
        chat.cancelEdit()
        #expect(chat.draft == "half" && chat.editing == nil && hub.count("begin") == 1)
        chat.edit(chat.turns[0])
        await chat.select("s-1")  // leaving does the same
        #expect(chat.draft == "half" && chat.editing == nil)
    }

    @Test func goingToAnotherChatKeepsTheEditsWords() async throws {
        let chat = try await talking()
        chat.draft = "half"
        chat.edit(chat.turns[0])
        chat.draft = "Better"
        chat.startNewConversation()
        #expect(chat.draft == "Better\nhalf" && chat.editing == nil)
    }

    @Test func anEditThatCannotGoOutChangesNothing() async throws {
        let chat = try await talking()
        chat.draft = "half"
        chat.edit(chat.turns[0])
        chat.draft = "Better"
        provider.ready = false
        await chat.send()
        #expect(texts(chat) == ["Hi", "Hello!"] && chat.draft == "Better" && chat.editing?.id == "s-1-0" && chat.errorMessage != nil)
        chat.cancelEdit()
        #expect(chat.draft == "half")
        await chat.askAgain(chat.turns[1])
        #expect(texts(chat) == ["Hi", "Hello!"] && chat.draft == "half" && chat.editing == nil && hub.count("begin") == 1)
    }

    @Test func aReplyStaysOnItsBranchWhileAnotherIsShown() async throws {
        let chat = try await talking()
        provider.hold = true
        let asking = Task { await chat.askAgain(chat.turns[0]) }
        try await eventually { chat.streamingText == "Hello" && chat.branchID == "b-1" }
        await chat.show(branch: "main")
        #expect(texts(chat) == ["Hi", "Hello!"] && chat.streamingText == nil && chat.isSending)
        await chat.show(branch: "b-1")
        #expect(texts(chat) == ["Hi"] && chat.streamingText == "Hello")
        await chat.show(branch: "main")
        hub.goDown()
        provider.finish(FakeRuntime.ended(["text": "Late"]))
        await asking.value
        #expect(texts(chat) == ["Hi", "Hello!"] && chat.streamingText == nil)
        hub.isUp = true
        try await eventually { setup.pending == nil }
        #expect(hub.history["s-1#b-1"]?.map(\.text) == ["Hi", "Late"] && hub.history["s-1"]?.map(\.text) == ["Hi", "Hello!"])
        #expect(chat.branchID == "main" && texts(chat) == ["Hi", "Hello!"])
    }

    @Test(arguments: [true, false])
    func anUnsureEditSettlesByItself(arrived: Bool) async throws {
        let chat = try await talking()
        if arrived { hub.dropReplyTo = "begin" } else { hub.dropRequest = "begin" }
        hub.isUp = false
        chat.edit(chat.turns[0])
        chat.draft = "Better"
        await chat.send()
        #expect(texts(chat) == ["Better"] && chat.draft.isEmpty)
        hub.isUp = true
        try await eventually { setup.pending == nil && !chat.turns.isEmpty && (arrived ? chat.branchID == "b-1" : chat.draft == "Better") }
        #expect(texts(chat) == (arrived ? ["Better"] : ["Hi", "Hello!"]))
        #expect(chat.editing?.id == (arrived ? nil : "s-1-0") && provider.starts == 1)
    }

    @Test(arguments: [nil, "command"])
    func aForkIsANewConversation(lost: String?) async throws {
        let chat = try await talking()
        await say("More", in: chat)
        hub.dropReplyTo = lost
        let copy = await chat.fork(at: chat.turns[1])
        #expect(copy == "copy-1" && hub.history["copy-1"]?.map(\.text) == ["Hi", "Hello!"] && hub.history["s-1"]?.count == 4)
        #expect(chat.selectedSessionID == "s-1" && chat.sessions.contains { $0.id == "copy-1" } && hub.count("command") == 1)
        #expect(hub.count("command_status") == (lost == nil ? 0 : 1))
        hub.goDown()
        #expect(await chat.fork(at: chat.turns[1]) == nil && chat.errorMessage != nil)
    }

    @Test func aMessageTooLargeForTheModelStaysADraft() async throws {
        let chat = try await talking()
        provider.fit = RuntimeFit(fits: false, needed: 130_000, window: 128_000)
        await say("Huge", in: chat)
        #expect(chat.draft == "Huge" && texts(chat) == ["Hi", "Hello!"] && hub.count("begin") == 1)
        #expect(chat.errorMessage?.contains("130,000") == true && chat.errorMessage?.contains("128,000") == true)
    }

    @Test func earlierMessagesAreReadFromTheTurnsOwnBranch() async throws {
        let chat = try await talking()
        await say("More", in: chat)
        let read = RuntimeFrame(.toolRequest, id: "c1", body: ["turn": "t", "name": "bt_conversation_read", "arguments": ["at": 1, "count": 1]])
        let tooMany = RuntimeFrame(.toolRequest, id: "c2", body: ["turn": "t", "name": "bt_conversation_read", "arguments": ["at": 1, "count": 51]])
        provider.scripts = [[read, tooMany]]
        provider.hold = true
        let asking = Task { await chat.askAgain(chat.turns[2]) }
        try await eventually { provider.answers.count == 2 }
        #expect(provider.answers["c1"] == "true read b-1" && provider.answers["c2"]?.hasPrefix("false") == true && hub.count("read") == 1)
        provider.finish(FakeRuntime.ended())
        await asking.value
        func offers(_ body: [String: JSONValue]) -> Bool { String(describing: body["tools"]).contains("bt_conversation_read") }
        #expect(provider.bodies.map(offers) == [false, true, true])  // the first message has nothing before it
    }

    @Test(arguments: [nil, "command"]) func aSkillIsDraftedInTheConversationBTAnswersIn(lost: String?) async throws {
        let chat = try await talking()
        var asked: [[String: JSONValue]] = []
        hub.onCommand = { asked.append($0); return ["type": "command_receipt", "request_id": $0["request_id"]!, "name": "draft_skill", "result": ["message": "Drafted."]] }
        hub.dropReplyTo = lost
        let words: JSONValue = ["name": "lab-report", "description": "Formats lab reports.", "body": "First, the title."]
        provider.scripts = [[RuntimeFrame(.toolRequest, id: "c1", body: ["turn": "t", "name": "draft_skill", "arguments": words])]]
        provider.hold = true
        chat.draft = "Write me a skill"
        let asking = Task { await chat.send() }
        try await eventually { !provider.answers.isEmpty }
        #expect(provider.answers["c1"] == "true Drafted." && hub.count("command") == 1)
        #expect(asked.first?["name"] == "draft_skill" && asked.first?["args"] == [
            "session_id": "s-1", "name": "lab-report", "description": "Formats lab reports.", "body": "First, the title.",
        ])
        provider.finish(FakeRuntime.ended())
        await asking.value
        // The first message of a conversation can ask for one too.
        #expect(provider.bodies.allSatisfy { String(describing: $0["tools"]).contains("draft_skill") })
    }

    @Test func aSkillsDeletionIsProposedInTheConversationBTAnswersIn() async throws {
        let chat = try await talking()
        var asked: [[String: JSONValue]] = []
        hub.onCommand = { asked.append($0); return ["type": "command_receipt", "request_id": $0["request_id"]!, "name": $0["name"]!, "result": ["message": "Asked."]] }
        provider.scripts = [[RuntimeFrame(.toolRequest, id: "c1", body: ["turn": "t", "name": "propose_skill_deletion", "arguments": ["name": "lab-report"]])]]
        provider.hold = true
        chat.draft = "Delete my lab report skill"
        let asking = Task { await chat.send() }
        try await eventually { !provider.answers.isEmpty }
        #expect(provider.answers["c1"] == "true Asked.")
        #expect(asked.first?["name"] == "propose_skill_deletion" && asked.first?["args"] == ["session_id": "s-1", "name": "lab-report"])
        provider.finish(FakeRuntime.ended())
        await asking.value
    }

    // MARK: Editing in the message

    @Test func onlyAChangedMessageCanBeSent() async throws {
        let chat = try await talking()
        #expect(!chat.canSendEdit)
        chat.edit(chat.turns[0])
        #expect(!chat.canSendEdit)
        chat.draft = "Hi "
        #expect(!chat.canSendEdit)  // it would be sent without the space
        chat.draft = "  "
        #expect(!chat.canSendEdit)
        chat.draft = "Better"
        #expect(chat.canSendEdit)
    }

    /// The box under the thread is off meanwhile, so an edit without its message would have nowhere to be.
    @Test func anEditGoesToTheBoxWhenItsMessageIsGone() async throws {
        let chat = try await talking()
        chat.draft = "half a thought"
        chat.edit(chat.turns[0])
        chat.draft = "Better"
        await chat.reloadHistory()
        #expect(chat.editing != nil && chat.draft == "Better")
        hub.history["s-1"] = []
        await chat.reloadHistory()
        #expect(chat.editing == nil && chat.draft == "Better\nhalf a thought")
    }

    @Test func anUnchangedEditLeavesNothingInTheBox() async throws {
        let chat = try await talking()
        chat.draft = "half a thought"
        chat.edit(chat.turns[0])
        hub.history["s-1"] = []
        await chat.reloadHistory()
        #expect(chat.editing == nil && chat.draft == "half a thought")
    }

    /// Its reply would have no Stop button, and could take the message being edited away.
    @Test func nothingIsAskedAgainDuringAnEdit() async throws {
        let chat = try await talking()
        chat.edit(chat.turns[0])
        await chat.askAgain(chat.turns[1])
        #expect(hub.count("begin") == 1 && chat.editing != nil)
    }

    @Test func openingInboxKeepsTheEditsWords() async throws {
        let chat = try await talking()
        chat.draft = "half a thought"
        chat.edit(chat.turns[0])
        chat.draft = "Better"
        let visit = InboxVisit(chat: chat, pitchID: "p")
        await visit.begin()
        #expect(chat.selectedSessionID == "p" && chat.draft.isEmpty && chat.editing == nil)
        await visit.end()
        #expect(chat.selectedSessionID == "s-1" && chat.draft == "Better\nhalf a thought")
    }

    // MARK: Found in review

    @Test func leavingRightAfterSendingKeepsTheBranch() async throws {
        let chat = try await talking()
        await chat.askAgain(chat.turns[0])
        await chat.show(branch: "main")
        provider.onReport = { [provider] in provider.onReport = nil; await chat.show(branch: "b-1") }
        await say("On main", in: chat)
        #expect(hub.history["s-1"]?.map(\.text) == ["Hi", "Hello!", "On main", "Hello!"] && hub.history["s-1#b-1"]?.count == 2)
    }

    @Test func stoppingBeforeItIsReservedSendsNothing() async throws {
        let chat = try await talking()
        chat.edit(chat.turns[0])
        chat.draft = "Better"
        provider.onFit = { await chat.stop() }
        await chat.send()
        #expect(hub.count("begin") == 1 && texts(chat) == ["Hi", "Hello!"] && chat.draft == "Better" && chat.editing != nil)
    }

    @Test func aReturnedMessageLeavesTheEditInTheBoxAlone() async throws {
        let chat = try await talking()
        hub.dropRequest = "begin"
        hub.isUp = false
        await say("More", in: chat)
        chat.edit(chat.turns[0])
        chat.draft = "Better"
        hub.isUp = true
        try await eventually { setup.pending == nil }
        #expect(chat.draft == "Better" && chat.editing?.id == "s-1-0")
        chat.cancelEdit()
        #expect(chat.draft == "More")
    }

    @Test func anEditLostWithTheAppIsStillAnEdit() async throws {
        let chat = try await talking()
        hub.dropRequest = "begin"
        hub.isUp = false
        chat.edit(chat.turns[0])
        chat.draft = "Better"
        await chat.send()
        #expect(setup.pending?.fork == DirectFork(turnID: nil))
        chat.serverAddress = ""  // that process is gone; its record isn't
        chat.startNewConversation()
        hub.isUp = true
        let hub = hub
        let next = ChatModel(direct: try setup.coordinator(), makeAPI: { _ in HubAPI(hub: hub) })
        next.serverAddress = "http://127.0.0.1:8081"
        try await eventually { next.editing != nil }
        #expect(next.editing?.id == "s-1-0" && next.draft == "Better" && texts(next) == ["Hi", "Hello!"])
    }

    @Test func aLostRepeatDoesNotClaimToBeInTheBox() async throws {
        let chat = try await talking()
        hub.dropRequest = "begin"
        hub.isUp = false
        await chat.askAgain(chat.turns[0])
        hub.isUp = true
        try await eventually { setup.pending == nil && texts(chat) == ["Hi", "Hello!"] && chat.errorMessage?.contains("connection dropped") == false }
        #expect(chat.draft.isEmpty && chat.errorMessage?.contains("box") == false)
    }

    @Test func twoClicksMakeOneCopy() async throws {
        let chat = try await talking()
        async let one = chat.fork(at: chat.turns[1])
        async let two = chat.fork(at: chat.turns[1])
        #expect(await [one, two].compactMap { $0 } == ["copy-1"] && hub.count("command") == 1)
    }
}
