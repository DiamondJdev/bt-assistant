import Foundation
import Testing
@testable import BTKit

/// Names from Firefly as they come, and the owner's own.
@MainActor
@Suite struct ChatTitleTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }

    private final class Asked { var titles: [String] = [] }
    private let asked = Asked()

    init() {
        hub.history = ["a": [("user", "One")], "b": [("user", "Two")]]
        answer(refusal: nil)
    }

    private func answer(refusal: String?) {
        let asked = asked
        hub.onCommand = { frame in
            guard case .string(let request)? = frame["request_id"], frame["name"] == "rename_conversation", case .object(let args)? = frame["args"],
                  case .string(let title)? = args["title"] else { return ["type": "error", "code": "invalid", "message": "?"] }
            asked.titles.append(title)
            if let refusal { return ["type": "error", "code": "not_found", "message": .string(refusal)] }
            return ["type": "command_receipt", "request_id": .string(request), "name": "rename_conversation", "result": .object(args)]
        }
    }

    private func page(_ title: String, revision: Int, of id: String = "a", live: Bool = true) -> JSONValue {
        ["type": "changes", "v": 2, "live": .bool(live), "epoch": "e1", "seq": .number(Double(revision)), "reset": .bool(!live), "more": false, "entries": [
            ["kind": "chat", "id": .string(id), "revision": .number(Double(revision)), "deleted": false, "state": ["title": .string(title)]],
        ]]
    }

    private func push(_ page: JSONValue) throws { try #require(hub.sockets.last { $0.isOpen }).push(JSONEncoder().encode(page)) }

    private func connected() async throws -> ChatModel {
        let hub = hub
        let chat = ChatModel(direct: try setup.coordinator(), makeAPI: { _ in HubAPI(hub: hub) })
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { chat.isReachable == true && chat.hasLoadedSessions && chat.direct?.changes.isCurrent == true }
        return chat
    }

    @Test func aNewNameShowsEverywhereWithoutAReload() async throws {
        hub.pages = [page("Later", revision: 1, of: "z", live: false)]
        let chat = try await connected()
        let store = AppStore(chat: chat)
        await chat.select("a")
        #expect(chat.currentSummary?.label == "a")
        try push(page("Scheduling homework", revision: 1))
        try await eventually { chat.sessions.first?.label == "Scheduling homework" }
        #expect(chat.sessions.map(\.label) == ["Scheduling homework", "b"] && chat.currentSummary?.label == "Scheduling homework")
        #expect(chat.titled("homework").map(\.id) == ["a"])
        #expect(store.latestConversation.value??.label == "Scheduling homework")
        // One that only a search found.
        await chat.select(ChatSessionSummary(id: "z", label: "First words", updatedAt: 1))
        #expect(chat.currentSummary?.label == "Later")
    }

    @Test func theOwnersNameShowsAtOnceAndFireflysNextOneReplacesIt() async throws {
        hub.pages = [page("Greeting", revision: 1, live: false)]
        let chat = try await connected()
        await chat.rename(chat.sessions[0], to: "  Maya's \n birthday ")
        #expect(asked.titles == ["Maya's birthday"] && chat.sessions[0].label == "Maya's birthday" && chat.renameProblem == nil)
        try push(page("Named on the phone", revision: 3))
        try await eventually { chat.sessions[0].label == "Named on the phone" }
    }

    @Test func anEmptyOrUnchangedNameIsNotSent() async throws {
        let chat = try await connected()
        await chat.rename(chat.sessions[0], to: " \n ")
        await chat.rename(chat.sessions[0], to: "a ")
        #expect(asked.titles.isEmpty && chat.sessions[0].label == "a")
    }

    @Test func aLongNameIsCutToWhatFireflyTakes() async throws {
        let chat = try await connected()
        await chat.rename(chat.sessions[0], to: String(repeating: "👩‍👩‍👧 ", count: 40))
        let sent = try #require(asked.titles.first)
        #expect(sent.unicodeScalars.count <= 80 && sent.hasSuffix("👩‍👩‍👧"))
    }

    @Test func aRefusalBringsTheOldNameBackAndSaysWhy() async throws {
        answer(refusal: "BT doesn't have that conversation.")
        let chat = try await connected()
        await chat.rename(chat.sessions[0], to: "Mine")
        #expect(chat.sessions[0].label == "a" && chat.renameProblem?.text == "“a” wasn't renamed. BT doesn't have that conversation.")
        answer(refusal: nil)
        await chat.rename(chat.sessions[0], to: "Mine")
        #expect(chat.sessions[0].label == "Mine" && chat.renameProblem == nil)
    }

    /// Firefly may have named the chat while the field was open, and its first words can have odd spaces.
    @Test func leavingTheFieldUntouchedNamesNothing() {
        #expect(TitleField.name("First  words ", was: "First  words ") == nil)
        #expect(TitleField.name("Mine", was: "First  words ") == "Mine")
    }

    /// Clicking another chat both saves the name and opens that chat.
    @Test func openingAnotherChatKeepsTheReason() async throws {
        answer(refusal: "No.")
        let chat = try await connected()
        await chat.rename(chat.sessions[0], to: "Mine")
        await chat.select("b")
        #expect(chat.renameProblem?.chatID == "a")
    }

    @Test func aFailureOfAnOlderNameSaysNothingAboutANewerOne() async throws {
        let chat = try await connected()
        hub.onCommand = { _ in
            chat.renames["a"] = (UUID(), "B", nil)  // typed while Firefly was still working on the first
            return ["type": "error", "code": "not_found", "message": "No."]
        }
        await chat.rename(chat.sessions[0], to: "A")
        #expect(chat.sessions[0].label == "B" && chat.renameProblem == nil)
    }

    @Test func offlineTheOldNameStays() async throws {
        let chat = try await connected()
        hub.goDown()
        try await eventually { chat.isReachable == false }
        await chat.rename(chat.sessions[0], to: "Mine")
        #expect(asked.titles.isEmpty && chat.sessions[0].label == "a" && chat.renameProblem?.text.contains("isn't answering") == true)
    }
}
