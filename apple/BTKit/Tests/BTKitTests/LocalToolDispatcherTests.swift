import EventKit
import Foundation
import SwiftData
import Testing
@testable import BTKit

@MainActor
@Suite struct LocalToolDispatcherTests {
    /// Runs whatever it's asked, as a real module does: approval was never its job.
    private final class FakeModule: ToolModule {
        let id = "fake"
        let snapshot: String? = nil
        var tools: [ToolDefinition]
        private(set) var callCount = 0

        init(_ tools: [ToolDefinition]) { self.tools = tools }

        func call(_ name: String, arguments: Data) async throws -> String {
            callCount += 1
            await Task.yield()
            return "\(name) \(callCount)"
        }
    }

    private static let read = "calendar_list_events"
    private static let range = Data(#"{"start":"2026-12-22","end":"2026-12-22"}"#.utf8)
    private let module = FakeModule([
        ToolDefinition(name: read, description: "Read.", parameters: [
            "type": "object",
            "properties": ["start": ["type": "string"], "end": ["type": "string"], "days": ["type": "integer", "minimum": 1, "maximum": 30], "step": ["type": "integer", "enum": [1, 7]]],
            "required": ["start", "end"],
            "additionalProperties": false,
        ]),
        ToolDefinition(name: "calendar_delete_event", description: "Write.", needsApproval: true),
        ToolDefinition(name: "calendar_new_tool", description: "Nobody has judged this one."),
    ])

    private func dispatcher() -> LocalToolDispatcher { LocalToolDispatcher(modules: [module]) }

    @Test func anOfferedReadRuns() async throws {
        let dispatcher = dispatcher()
        #expect(dispatcher.begin(turnID: "t1").map(\.name) == [Self.read])
        let result = try await dispatcher.call(turnID: "t1", callID: "c1", name: Self.read, arguments: Self.range)
        #expect(result == "calendar_list_events 1" && module.callCount == 1)
    }

    @Test func revokedAfterAdvertisement() async {
        let dispatcher = dispatcher()
        #expect(!dispatcher.begin(turnID: "t1").isEmpty)
        dispatcher.granted.remove(Self.read)
        await #expect(throws: ToolError.self) {
            try await dispatcher.call(turnID: "t1", callID: "c1", name: Self.read, arguments: Self.range)
        }
        #expect(module.callCount == 0)
        #expect(dispatcher.begin(turnID: "t2").isEmpty)
    }

    /// The call is accepted, then the grant goes before the tool gets its turn on the main actor.
    @Test func revokedWhileTheCallWaits() async {
        let dispatcher = dispatcher()
        _ = dispatcher.begin(turnID: "t1")
        let call = Task { try await dispatcher.call(turnID: "t1", callID: "c1", name: Self.read, arguments: Self.range) }
        // Already waiting for the main actor when the call queues its tool behind it. A `Task.yield()` here
        // would leave the main actor, and could come back after the tool ran.
        Task { dispatcher.granted = [] }
        await #expect(throws: ToolError.self) { try await call.value }
        #expect(module.callCount == 0)
    }

    @Test(arguments: ["calendar_delete_event", "calendar_new_tool", "memory_delete", ""])
    func devRejectsWrites(_ name: String) async {
        let dispatcher = dispatcher()
        _ = dispatcher.begin(turnID: "t1")
        dispatcher.granted.insert(name)  // no grant can reach past the list of safe reads
        await #expect(throws: ToolError.self) {
            try await dispatcher.call(turnID: "t1", callID: "c1", name: name, arguments: Data("{}".utf8))
        }
        #expect(module.callCount == 0)
    }

    @Test func aSafeNameThatNowWritesIsRefused() async {
        let dispatcher = dispatcher()
        _ = dispatcher.begin(turnID: "t1")
        module.tools = [ToolDefinition(name: Self.read, description: "Now a write.", needsApproval: true)]
        await #expect(throws: ToolError.self) {
            try await dispatcher.call(turnID: "t1", callID: "c1", name: Self.read, arguments: Self.range)
        }
        #expect(module.callCount == 0 && dispatcher.begin(turnID: "t2").isEmpty)
    }

    @Test func onlyALiveTurnCanCall() async {
        let dispatcher = dispatcher()
        _ = dispatcher.begin(turnID: "t1")
        dispatcher.end(turnID: "t1")
        for turn in ["t1", "never"] {
            await #expect(throws: ToolError.self) {
                try await dispatcher.call(turnID: turn, callID: "c1", name: Self.read, arguments: Self.range)
            }
        }
        #expect(module.callCount == 0)
    }

    @Test func aRepeatedCallRunsOnce() async throws {
        let dispatcher = dispatcher()
        _ = dispatcher.begin(turnID: "t1")
        _ = dispatcher.begin(turnID: "t2")
        let reordered = Data(#"{"end":"2026-12-22","start":"2026-12-22"}"#.utf8)
        async let first = dispatcher.call(turnID: "t1", callID: "c1", name: Self.read, arguments: Self.range)
        async let second = dispatcher.call(turnID: "t1", callID: "c1", name: Self.read, arguments: reordered)
        #expect(try await [first, second] == ["calendar_list_events 1", "calendar_list_events 1"])
        let other = Data(#"{"start":"2026-12-23","end":"2026-12-23"}"#.utf8)
        for (turn, arguments) in [("t1", other), ("t2", Self.range)] {
            await #expect(throws: ToolError.self) {
                try await dispatcher.call(turnID: turn, callID: "c1", name: Self.read, arguments: arguments)
            }
        }
        #expect(module.callCount == 1)
    }

    @Test(arguments: [
        "", "[]", "null", "not json", "{}", #"{"start":"2026-12-22"}"#, #"{"start":1,"end":"2026-12-22"}"#,
        #"{"start":"2026-12-22","end":"2026-12-22","calendar":"Work"}"#, #"{"start":"2026-12-22","end":"2026-12-22","days":1.5}"#,
        #"{"start":"2026-12-22","end":"2026-12-22","days":0}"#, #"{"start":"2026-12-22","end":"2026-12-22","days":31}"#,
        #"{"start":"2026-12-22","end":"2026-12-22","step":2}"#,
    ])
    func argumentsOutsideTheSchemaNeverRun(_ json: String) async {
        let dispatcher = dispatcher()
        _ = dispatcher.begin(turnID: "t1")
        await #expect(throws: ToolError.self) {
            try await dispatcher.call(turnID: "t1", callID: "c1", name: Self.read, arguments: Data(json.utf8))
        }
        #expect(module.callCount == 0)
    }

    @Test func aSchemaRuleItCannotCheckIsRefused() async {
        module.tools = [ToolDefinition(name: Self.read, description: "", parameters: ["type": "object", "properties": ["start": ["type": "string", "pattern": "x"]]])]
        let dispatcher = dispatcher()
        _ = dispatcher.begin(turnID: "t1")
        await #expect(throws: ToolError.self) {
            try await dispatcher.call(turnID: "t1", callID: "c1", name: Self.read, arguments: Data(#"{"start":"x"}"#.utf8))
        }
        #expect(module.callCount == 0)
    }

    /// A draft waits for the owner on Firefly, so a turn may write one. Nothing else that isn't a read is offered.
    @Test func aSkillMayBeDraftedUntilThatIsTakenBack() async throws {
        let dispatcher = dispatcher()
        let words = Data(#"{"name":"lab-report","description":"Formats lab reports.","body":"First, the title."}"#.utf8)
        let own = SkillDrafting { "\($0) \($1["name"] ?? "")" }
        #expect(dispatcher.begin(turnID: "t1", with: [own]).map(\.name).contains(SkillDrafting.name))
        #expect(try await dispatcher.call(turnID: "t1", callID: "c1", name: SkillDrafting.name, arguments: words) == "draft_skill lab-report")
        await #expect(throws: ToolError.self) {
            try await dispatcher.call(turnID: "t1", callID: "c2", name: SkillDrafting.name, arguments: Data(#"{"name":"lab-report"}"#.utf8))
        }
        dispatcher.granted.remove(SkillDrafting.name)
        await #expect(throws: ToolError.self) {
            try await dispatcher.call(turnID: "t1", callID: "c3", name: SkillDrafting.name, arguments: words)
        }
        #expect(LocalToolDispatcher.safeReads.contains(SkillDrafting.name) == false)
        // Deleting only asks as well, and has its own grant.
        let named = Data(#"{"name":"lab-report"}"#.utf8)
        #expect(try await dispatcher.call(turnID: "t1", callID: "c4", name: SkillDrafting.deletion, arguments: named) == "propose_skill_deletion lab-report")
        #expect(LocalToolDispatcher.safeReads.contains(SkillDrafting.deletion) == false)
    }

    @Test func everyLibraryToolIsOfferedAndSavingCanBeTakenBack() async throws {
        let dispatcher = dispatcher()
        let own = LibraryTools(read: { tool, _ in tool }, save: { _ in "tea" })
        #expect(Set(dispatcher.begin(turnID: "t1", with: [own]).map(\.name)) == LibraryTools.reads.union([LibraryTools.save, Self.read]))
        #expect(!LocalToolDispatcher.safeReads.contains(LibraryTools.save))
        dispatcher.granted.remove(LibraryTools.save)
        await #expect(throws: ToolError.self) {
            try await dispatcher.call(turnID: "t1", callID: "c1", name: LibraryTools.save, arguments: Data(#"{"name":"tea","description":"Tea.","body":""}"#.utf8))
        }
    }

    /// Listing reads, a draft waits for the owner, and setting one is a change of its own, so each has its own list.
    @Test func everyScheduleToolIsOfferedAndEachCanBeTakenBack() async throws {
        let dispatcher = dispatcher()
        let own = ScheduleTools(list: { "None." }, change: { tool, _ in tool })
        #expect(Set(dispatcher.begin(turnID: "t1", with: [own]).map(\.name)) == [ScheduleTools.list, ScheduleTools.draft, ScheduleTools.set, Self.read])
        #expect(LocalToolDispatcher.safeReads.contains(ScheduleTools.list))
        #expect(LocalToolDispatcher.proposals.contains(ScheduleTools.draft) && LocalToolDispatcher.saves.contains(ScheduleTools.set))
        let calls = [
            (ScheduleTools.list, "{}", "None."), (ScheduleTools.set, #"{"name":"Mail","state":"paused"}"#, "set_schedule"),
            (ScheduleTools.draft, #"{"name":"Mail","instruction":"Look.","posts_when":"Always.","every_minutes":30}"#, "draft_schedule"),
        ]
        for (name, words, answer) in calls {
            #expect(try await dispatcher.call(turnID: "t1", callID: name, name: name, arguments: Data(words.utf8)) == answer)
            dispatcher.granted.remove(name)
            await #expect(throws: ToolError.self) {
                try await dispatcher.call(turnID: "t1", callID: name + "-2", name: name, arguments: Data(words.utf8))
            }
        }
        dispatcher.granted.insert(ScheduleTools.set)
        await #expect(throws: ToolError.self) {
            try await dispatcher.call(turnID: "t1", callID: "c9", name: ScheduleTools.set, arguments: Data(#"{"name":"Mail","state":"gone"}"#.utf8))
        }
    }

    /// Every name on the list is a real read, and the checks understand its schema.
    @Test func theRealModulesOfferExactlyTheSafeReads() async throws {
        let container = try ModelContainer(
            for: Schema(BTModels.all), configurations: ModelConfiguration(isStoredInMemoryOnly: true)
        )
        let defaults = try #require(UserDefaults(suiteName: "LocalToolDispatcherTests.\(UUID())"))
        let store = AppStore(savedPlans: defaults)
        store.projects = [Project(id: "notes", name: "Notes", path: "", stack: "Swift")]
        let calendar = CalendarModule(store: CalendarStore(readOnly: true) { .denied })
        let dispatcher = LocalToolDispatcher(modules: [
            PomodoroModule(modelContext: container.mainContext, defaults: defaults), calendar,
            CodingModule(modelContext: container.mainContext, inboxDirectory: FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)),
            RoadmapModule(store: store),
        ])
        #expect(Set(dispatcher.begin(turnID: "t1").map(\.name)) == LocalToolDispatcher.safeReads.subtracting([ConversationReader.name, ScheduleTools.list]).subtracting(LibraryTools.reads))
        for (name, json) in [
            ("focus_get_status", "{}"), ("focus_get_stats", "{}"), ("coding_get_stats", #"{"days":7}"#),
            ("coding_list_sessions", #"{"date":"2026-12-22"}"#), ("roadmap_get", #"{"project_id":"notes"}"#),
        ] {
            #expect(try await !dispatcher.call(turnID: "t1", callID: name, name: name, arguments: Data(json.utf8)).isEmpty)
        }
        await #expect(throws: ToolError.failed(CalendarModule.accessOff)) {
            try await dispatcher.call(turnID: "t1", callID: "c", name: Self.read, arguments: Self.range)
        }
    }

    /// `ekEvents` answers a lost permission with no events, which would read as a free day.
    @Test func calendarAccessIsReadAgainForEachCall() async throws {
        var status = EKAuthorizationStatus.fullAccess
        let store = CalendarStore(readOnly: true) { status }
        #expect(store.access == .granted)
        status = .denied
        await #expect(throws: ToolError.failed(CalendarModule.accessOff)) {
            try await CalendarModule(store: store).call(Self.read, arguments: Self.range)
        }
        #expect(store.access == .denied)
    }
}
