import Foundation
import Testing
@testable import BTKit

/// The one message that waits in a chat until its reply is saved.
@MainActor
@Suite struct FollowUpTests {
    private let setup = DirectSetup()
    private let defaults = UserDefaults(suiteName: "follow-up-\(UUID().uuidString)")!
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }

    private func launch() throws -> ChatModel {
        let hub = hub
        let chat = ChatModel(direct: try setup.coordinator(), defaults: defaults, makeAPI: { _ in HubAPI(hub: hub) })
        chat.serverAddress = "http://127.0.0.1:8081"
        return chat
    }

    /// A chat that answers in "a", with "Next" queued after it.
    private func queued(_ text: String = "Next") async throws -> (ChatModel, Task<Void, Never>) {
        hub.history["a"] = [("user", "One"), ("bt", "First")]
        hub.history["b"] = [("user", "Two"), ("bt", "Second")]
        let chat = try launch()
        try await eventually { chat.isReachable == true && chat.hasLoadedSessions }
        await chat.loadLocalProviders()
        provider.hold = true
        await chat.select("a")
        chat.draft = "More"
        let sending = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        chat.draft = text
        await chat.send()
        return (chat, sending)
    }

    private func texts(_ session: String = "a") -> [String] { hub.history[session]?.map(\.text) ?? [] }
    private let failed = FakeRuntime.ended(["status": "failed", "code": "crashed", "text": ""])

    @Test func itGoesOutOnceTheReplyIsSaved() async throws {
        let (chat, sending) = try await queued()
        #expect(chat.followUp?.text == "Next" && chat.draft.isEmpty && hub.count("begin") == 1 && chat.composerAction == .queue)
        provider.finish(FakeRuntime.ended())
        await sending.value
        try await eventually { chat.streamingText == "Hello" && hub.count("begin") == 2 }
        #expect(chat.followUp == nil && chat.turns.map(\.text) == ["One", "First", "More", "Hello!", "Next"])
        provider.finish(FakeRuntime.ended())
        try await eventually { !chat.isSending }
        #expect(texts() == ["One", "First", "More", "Hello!", "Next", "Hello!"] && provider.bodies.count == 2)
    }

    @Test func aSecondIsRefusedAndStaysInTheBox() async throws {
        let (chat, sending) = try await queued()
        chat.draft = "Another"
        #expect(chat.queueProblem == "One message is already queued. Edit or remove it first.")
        await chat.send()
        #expect(chat.draft == "Another" && chat.followUp?.text == "Next")
        chat.removeFollowUp()
        #expect(chat.followUp == nil && chat.queueProblem == nil)
        await chat.send()
        #expect(chat.draft.isEmpty && chat.followUp?.text == "Another")
        await chat.stop()
        await sending.value
    }

    /// Nothing goes out by itself after Stop, a failure or a reply that isn't saved. Resume sends it.
    @Test(arguments: ["stop", "failure", "unsaved"]) func itIsHeldWhenTheReplyDoesNotEndWell(how: String) async throws {
        let (chat, sending) = try await queued()
        switch how {
        case "stop": await chat.stop()
        case "failure": provider.finish(failed)
        default:
            hub.refusedTurn = "turn-1"
            provider.finish(FakeRuntime.ended())
        }
        await sending.value
        try await Task.sleep(for: .milliseconds(50))
        #expect(chat.followUp?.isHeld == true && hub.count("begin") == 1 && chat.composerAction == .resume)
        if how == "unsaved" { return }
        let resumed = Task { await chat.send() }  // with nothing in the box
        try await eventually { chat.streamingText == "Hello" }
        provider.finish(FakeRuntime.ended())
        await resumed.value
        #expect(chat.followUp == nil && Array(texts().suffix(2)) == ["Next", "Hello!"])
    }

    @Test func aNewMessageGoesFirst() async throws {
        let (chat, sending) = try await queued()
        await chat.stop()
        await sending.value
        chat.draft = "First this"
        #expect(chat.composerAction == .send)
        let second = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        #expect(chat.followUp?.isHeld == false)
        provider.finish(FakeRuntime.ended())
        await second.value
        try await eventually { hub.count("begin") == 3 }
        #expect(Array(texts().suffix(3)) == ["First this", "Hello!", "Next"])
        await chat.stop()
    }

    @Test func itGoesOutWhileAnotherChatIsOpen() async throws {
        let (chat, sending) = try await queued()
        await chat.select("b")
        #expect(chat.followUp == nil)
        chat.draft = "Typing here"
        provider.finish(FakeRuntime.ended())
        await sending.value
        try await eventually { hub.count("begin") == 2 && chat.status(of: "a") == .working }
        #expect(chat.turns.map(\.text) == ["Two", "Second"] && chat.draft == "Typing here" && !chat.isSending)
        await chat.select("a")
        try await eventually { chat.streamingText == "Hello" }
        #expect(chat.turns.last?.text == "Next")
        provider.finish(FakeRuntime.ended())
        try await eventually { !chat.isSending }
        #expect(Array(texts().suffix(2)) == ["Next", "Hello!"])
    }

    // MARK: Editing

    @Test func editingUsesTheBoxAndGivesTheDraftBack() async throws {
        let (chat, sending) = try await queued()
        chat.draft = "half a thought"
        chat.editFollowUp()
        #expect(chat.draft == "Next" && chat.composerAction == .update)
        chat.draft = "Next, but better"
        await chat.send()
        #expect(chat.draft == "half a thought" && chat.followUp?.text == "Next, but better" && chat.followUp?.edit == nil)
        chat.editFollowUp()
        chat.draft = "no"
        chat.cancelFollowUpEdit()
        #expect(chat.draft == "half a thought" && chat.followUp?.text == "Next, but better" && hub.count("begin") == 1)
        await chat.stop()
        await sending.value
    }

    @Test(arguments: [true, false]) func aReplyThatEndsDuringAnEditWaitsForIt(updates: Bool) async throws {
        let (chat, sending) = try await queued()
        chat.editFollowUp()
        chat.draft = "Changed"
        provider.finish(FakeRuntime.ended())
        await sending.value
        try await Task.sleep(for: .milliseconds(50))
        #expect(hub.count("begin") == 1 && chat.draft == "Changed")
        if updates { await chat.send() } else { chat.cancelFollowUpEdit() }
        try await eventually { hub.count("begin") == 2 }
        #expect(texts().last == (updates ? "Changed" : "Next") && chat.draft.isEmpty)
        await chat.stop()
    }

    @Test func anEditStaysWithItsChat() async throws {
        let (chat, sending) = try await queued()
        chat.draft = "the draft"
        chat.editFollowUp()
        chat.draft = "Half changed"
        await chat.select("b")
        #expect(chat.draft == "the draft" && !chat.isEditingFollowUp)
        chat.draft = "the draft, longer"
        await chat.select("a")
        #expect(chat.draft == "Half changed" && chat.isEditingFollowUp)
        chat.cancelFollowUpEdit()
        #expect(chat.draft == "the draft, longer")
        await chat.stop()
        await sending.value
    }

    /// A message that comes back goes to the draft, not into the words being edited.
    @Test func aFailedMessageDoesNotLandInTheEdit() async throws {
        let (chat, sending) = try await queued()
        chat.editFollowUp()
        chat.takeBack("came back", [], shownAs: nil)
        #expect(chat.draft == "Next")
        chat.cancelFollowUpEdit()
        #expect(chat.draft == "came back")
        await chat.stop()
        await sending.value
    }

    // MARK: Restarts and refusals

    @Test func aRestartKeepsItHeldInItsChat() async throws {
        let (chat, sending) = try await queued()
        chat.editFollowUp()
        chat.draft = "Half changed"
        chat.saveDraft()
        chat.serverAddress = ""  // that process is gone; its files aren't
        let again = try launch()
        try await eventually { setup.pending == nil && again.selectedSessionID == "a" && !again.turns.isEmpty }
        #expect(again.followUp?.isHeld == true && again.followUp?.text == "Next" && again.draft == "Half changed")
        #expect(provider.starts == 1 && hub.count("begin") == 1)
        sending.cancel()
    }

    /// BT quit after the turn's record was written and before the follow-up was taken off its file.
    @Test func aQuitBetweenTheTwoWritesSendsItOnce() async throws {
        let (chat, sending) = try await queued()
        let next = try #require(chat.followUp)
        await chat.stop()
        await sending.value
        try setup.store.save(PendingTurn(
            requestID: next.id, hub: "ws://127.0.0.1:8081/runtime/v1/ws", profileID: try setup.coordinator().profileID(), sessionID: "a",
            revision: texts().count, choice: setup.claude, text: next.text
        ))
        let again = try launch()
        #expect(again.followUps?["a"] == nil)
    }

    @Test func aRefusalPutsItBackInItsChat() async throws {
        let (chat, sending) = try await queued()
        chat.draft = "Typing"
        hub.onRequest["finish"] = { [hub] in hub.refuse = ("begin", "conflict") }
        provider.finish(FakeRuntime.ended())
        await sending.value
        try await eventually { chat.followUp?.isHeld == true && !chat.isSending }
        #expect(chat.followUp?.text == "Next" && chat.draft == "Typing" && chat.errorMessage != nil)
        #expect(chat.turns.map(\.text) == ["One", "First", "More", "Hello!"])
    }

    @Test func aDeletedChatTakesItsFollowUpAlong() async throws {
        hub.onCommand = { ["type": "command_receipt", "request_id": $0["request_id"]!, "name": "delete_conversation", "result": [:]] }
        let (chat, sending) = try await queued()
        await chat.delete(ChatSessionSummary(id: "a", label: "a", updatedAt: 1))
        await sending.value
        try await eventually { chat.followUps?["a"] == nil }
        #expect(hub.count("begin") == 1 && chat.draft.isEmpty)
    }

    /// A job on Firefly can answer in the chat first, so the server is asked where the chat ends.
    @Test func aResultThatArrivedFirstComesBeforeIt() async throws {
        let (chat, sending) = try await queued()
        await chat.stop()
        await sending.value
        hub.history["a"]?.append(("bt", "From a job"))
        let resumed = Task { await chat.sendFollowUpNow() }
        try await eventually { chat.streamingText == "Hello" }
        #expect(Array(texts().suffix(2)) == ["From a job", "Next"])
        await chat.stop()
        await resumed.value
    }

    /// The box answers the question then.
    @Test func nothingIsQueuedWhileBTAsks() async throws {
        let (chat, sending) = try await queued()
        chat.removeFollowUp()
        chat.permissions.set(FileAccess(folder: "/tmp", mode: .readOnly), in: "b")
        await chat.select("b")
        chat.draft = "Go"
        let second = Task { await chat.send() }
        try await eventually { chat.streamingText == "Hello" }
        let turn = try #require(hub.rows.first { $0.value.session == "b" }?.key)
        provider.push(RuntimeFrame(.permissionRequest, id: "q", body: [
            "turn": .string(turn), "kind": "command", "title": "ls", "text": "", "folder": "", "call": "c",
        ]), turn: turn)
        try await eventually { !chat.asks.isEmpty }
        #expect(chat.composerAction == .send)
        chat.draft = "Not that"
        await chat.send()
        #expect(provider.permissions == ["q false Not that"] && chat.followUp == nil)
        provider.finish(FakeRuntime.ended())
        provider.finish(FakeRuntime.ended())
        await sending.value
        await second.value
    }

    @Test func itKeepsTheModelItWasQueuedWith() async throws {
        let (chat, sending) = try await queued()
        chat.pick(model: "sonnet", of: "claude")
        provider.finish(FakeRuntime.ended())
        await sending.value
        try await eventually { provider.bodies.count == 2 }
        #expect(provider.bodies[1]["model"] == "opus" && chat.choice?.model == "sonnet")
        await chat.stop()
    }

    // MARK: Mixed with other things

    /// Return in the message editor must start a new version, never queue the words or resume what waits.
    @Test func anEditOfASentMessageIsNeverQueued() async throws {
        let (chat, sending) = try await queued()
        await chat.stop()
        await sending.value
        chat.edit(try #require(chat.turns.first { $0.role == "user" }))
        #expect(chat.composerAction == .send && !chat.canSendFollowUp)
        chat.draft = ""
        await chat.send()
        #expect(chat.editing != nil && chat.followUp?.isHeld == true && hub.count("begin") == 1)
        chat.cancelEdit()
        #expect(chat.canSendFollowUp)
    }

    @Test func stoppingWhileTheReplyIsBeingSavedPausesIt() async throws {
        let (chat, sending) = try await queued()
        let gate = Gate()
        hub.onSessions = { await gate.wait() }
        provider.finish(FakeRuntime.ended())
        try await eventually { gate.isWaiting }
        #expect(chat.canStop)
        await chat.stop()
        gate.open()
        await sending.value
        try await Task.sleep(for: .milliseconds(50))
        #expect(chat.followUp?.isHeld == true && hub.count("begin") == 1 && texts().last == "Hello!")
    }

    /// A message that can't go out never lands in another chat's box.
    @Test func aMessageThatFailsElsewhereWaitsInItsOwnChat() async throws {
        let (chat, sending) = try await queued()
        await chat.stop()
        await sending.value
        chat.removeFollowUp()
        provider.ready = false
        let gate = Gate()
        provider.onReport = { await gate.wait() }
        chat.draft = "Too late"
        let second = Task { await chat.send() }
        try await eventually { gate.isWaiting }
        await chat.select("b")
        chat.draft = "Typing in b"
        provider.onReport = nil
        gate.open()
        await second.value
        #expect(chat.draft == "Typing in b" && chat.errorMessage == nil && chat.status(of: "a") == .failed)
        await chat.select("a")
        #expect(chat.followUp?.text == "Too late" && chat.followUp?.isHeld == true && chat.errorMessage == "Claude is signed out.")
        #expect(!chat.turns.contains { $0.text == "Too late" })
    }

    // MARK: Two messages for one place

    private func waiting(_ text: String, in chat: ChatModel) -> FollowUp {
        FollowUp(sessionID: "a", server: chat.direct?.server, branchID: "main", text: text, files: [], provider: "claude", choice: setup.claude)
    }

    /// An earlier message turns out never to have arrived while the next is being edited, or is on its way.
    @Test func aMessageThatComesBackDuringAnEditJoinsIt() async throws {
        let (chat, sending) = try await queued()
        chat.editFollowUp()
        chat.draft = "Next, changed"
        chat.takeBack(waiting("Lost", in: chat), shownAs: SentTurn(view: SentTurn.nowhere, turnID: ""))
        #expect(chat.draft == "Lost\nNext, changed" && chat.followUp?.text == "Lost\nNext")
        await chat.send()
        #expect(chat.followUp?.text == "Lost\nNext, changed" && chat.draft.isEmpty)
        await chat.stop()
        await sending.value
    }

    @Test func aMessageThatComesBackOutlivesTheOneOnItsWay() async throws {
        let (chat, sending) = try await queued()
        var cameBack = false
        provider.onReport = {
            guard !cameBack, chat.replies.contains(where: { $0.sent.followUp != nil }) else { return }
            cameBack = true
            chat.takeBack(waiting("Lost", in: chat), shownAs: SentTurn(view: SentTurn.nowhere, turnID: ""))
        }
        provider.finish(FakeRuntime.ended())
        await sending.value
        try await eventually { hub.count("begin") == 2 && chat.streamingText == "Hello" }
        #expect(cameBack && texts().last == "Next" && chat.followUp?.text == "Lost" && chat.followUp?.isHeld == true && chat.draft.isEmpty)
        await chat.stop()
    }

    @Test func anotherServerNeverGetsIt() async throws {
        let (chat, sending) = try await queued()
        await chat.stop()
        await sending.value
        #expect(chat.followUps?.files(on: chat.direct?.server) != nil)
        chat.serverAddress = "http://127.0.0.1:9999"
        await chat.select("a")
        #expect(chat.followUp == nil && !chat.canSendFollowUp && chat.followUps?["a"] != nil)
    }

    @Test func aFileThatCannotBeReadIsKeptAndSaidSo() throws {
        let folder = PrivateFile.directFolder(setup.root.appendingPathComponent("BT Dev"))
        try PrivateFile.write(Data("{".utf8), to: folder.appendingPathComponent("follow-ups.json"))
        let chat = try launch()
        #expect(chat.attachProblem?.contains("queued messages") == true)
        let left = try FileManager.default.contentsOfDirectory(atPath: folder.path).filter { $0.hasPrefix("follow-ups") }
        #expect(left.count == 1 && left[0].contains("unread"))
    }
}
