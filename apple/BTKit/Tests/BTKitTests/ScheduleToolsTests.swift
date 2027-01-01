import Foundation
import Testing
@testable import BTKit

@MainActor
@Suite struct ScheduleToolsTests {
    private let setup = DirectSetup()
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }

    private struct Fixture: Decodable {
        struct Exchange: Decodable { let send: [String: JSONValue], receive: [String: JSONValue] }
        let draft_schedule: Exchange, set_schedule: Exchange

        static func read() throws -> Fixture {
            let root = URL(fileURLWithPath: #filePath).pathComponents.dropLast(5).joined(separator: "/")
            return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: URL(fileURLWithPath: root + "/server/tests/fixtures/direct/inbox.json")))
        }
    }

    private func words(_ exchange: Fixture.Exchange) throws -> [String: JSONValue] {
        guard case .object(let args)? = exchange.send["args"] else { throw ToolError.failed("no args") }
        return args
    }

    private func frame(_ id: String, _ name: String, _ arguments: [String: JSONValue]) -> RuntimeFrame {
        RuntimeFrame(.toolRequest, id: id, body: ["turn": "t", "name": .string(name), "arguments": .object(arguments)])
    }

    @Test func aTurnDraftsListsAndSetsSchedulesOnFirefly() async throws {
        let fixture = try Fixture.read()
        let turns = try await setup.connected()
        var asked: [[String: JSONValue]] = []
        hub.onCommand = { command in
            asked.append(command)
            let exchange = command["name"] == "set_schedule" ? fixture.set_schedule : fixture.draft_schedule
            return exchange.receive.merging(["request_id": command["request_id"]!]) { $1 }
        }
        let drafted = try words(fixture.draft_schedule)
        provider.scripts = [[
            frame("c1", "draft_schedule", drafted.filter { $0.key != "session_id" }), frame("c2", "list_schedules", [:]),
            frame("c3", "set_schedule", try words(fixture.set_schedule)), frame("c4", "set_schedule", ["name": "Morning mail", "state": "gone"]),
        ]]
        provider.hold = true
        let sending = Task { try await turns.send(sessionID: "", revision: 0, choice: setup.claude, text: "Hi") }
        try await eventually { provider.answers.count == 4 }
        #expect(provider.answers["c1"]?.hasPrefix("true Drafted the schedule Morning mail.") == true)
        #expect(provider.answers["c2"] == "true opened list_schedules" && hub.opened.first?["args"] == .object([:]))
        #expect(provider.answers["c3"] == "true Morning mail is paused." && provider.answers["c4"]?.hasPrefix("false") == true)
        // The Python tests send the same words.
        func sent(_ name: String) -> JSONValue? { asked.first { $0["name"] == .string(name) }?["args"] }
        #expect(asked.count == 2 && sent("draft_schedule") == .object(drafted) && sent("set_schedule") == fixture.set_schedule.send["args"])
        provider.finish(FakeRuntime.ended())
        _ = try await sending.value
    }

    /// Firefly's clock may be in another zone, so a time of day always says whose it is.
    @Test func aTimeOfDayGetsThisMacsZoneUnlessOneIsGiven() async throws {
        var sent: [String: JSONValue] = [:]
        let tools = ScheduleTools(list: { "" }, change: { sent = $1; return "" })
        func draft(_ timing: [String: JSONValue]) async throws -> JSONValue? {
            let words = timing.merging(["name": "Mail", "instruction": "Look.", "posts_when": "Always."]) { $1 }
            _ = try await tools.call(ScheduleTools.draft, arguments: JSONEncoder().encode(words))
            return sent["time_zone"]
        }
        let here = JSONValue.string(TimeZone.current.identifier)
        #expect(try await draft(["at": "07:00"]) == here)
        #expect(try await draft(["at": "07:00", "time_zone": " "]) == here)
        #expect(try await draft(["at": "07:00", "time_zone": "Asia/Tokyo"]) == "Asia/Tokyo")
        #expect(try await draft(["every_minutes": 30]) == nil)
    }

    @Test func aServerThatIsGoneIsSaidPlainly() async {
        let tools = ScheduleTools(list: { throw DirectChannel.Lost() }, change: { _, _ in "" })
        await #expect(throws: ToolError.failed("BT's server isn't answering.")) { try await tools.call(ScheduleTools.list, arguments: Data("{}".utf8)) }
    }
}
