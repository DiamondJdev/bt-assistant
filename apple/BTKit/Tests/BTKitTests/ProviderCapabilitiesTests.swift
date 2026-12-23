import Foundation
import Testing
@testable import BTKit

@Suite struct ProviderCapabilitiesTests {
    static let checked = Date(timeIntervalSince1970: 1_900_000_000)
    static let calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }()

    private func decode(_ json: String) throws -> ProviderCapabilities {
        try ChatJSON.decoder.decode(ProviderCapabilities.self, from: Data(json.utf8))
    }

    private func reading(_ percent: Double?, limit: String = "codex", minutes: Int? = 300, resets: TimeInterval? = nil) -> UsageReading {
        UsageReading(
            limitID: limit, window: "primary", windowMinutes: minutes, usedPercent: percent,
            resetsAt: resets.map { Self.checked + $0 }, source: "account", checkedAt: Self.checked
        )
    }

    /// The same record the server's tests read.
    @Test func decodesTheSharedRecord() throws {
        struct Body: Decodable { let capabilities: ProviderCapabilities }
        struct Frame: Decodable { let body: Body }
        struct Live: Decodable { let status: Frame }
        struct Fixture: Decodable { let live: Live }
        let root = #filePath.components(separatedBy: "/apple/BTKit/")[0]
        let data = try Data(contentsOf: URL(fileURLWithPath: root + "/server/tests/fixtures/companion/v1.json"))
        let record = try ChatJSON.decoder.decode(Fixture.self, from: data).live.status.body.capabilities
        #expect(record.host == "mac" && record.profile == "mac-dev" && record.provider == "codex" && record.version == "0.175.0")
        #expect(record.controls == ProviderControls(compaction: .supported, reasoningSummary: .unknown))
        let models = try #require(record.models)
        #expect(models[0] == RuntimeModel(
            id: "gpt-x", name: "GPT-X", isDefault: true, efforts: ["low", "high"], defaultEffort: "low", inputTypes: ["text", "image"], context: 475_000
        ))
        #expect(models[1].reportedEfforts == nil && models[1].efforts.isEmpty && models[1].inputTypes == nil && models[1].context == nil)
        #expect(record.session == reading(61, resets: 3600))
        #expect(record.week?.usedPercent == nil && record.week?.checkedAt == Self.checked)
    }

    @Test func missingFieldsAreUnknown() throws {
        let record = try decode(#"{"host":"mac","profile":"p","provider":"codex","version":null,"models":null,"controls":{"compaction":"someday"}}"#)
        #expect(record.models == nil && record.usage.isEmpty && record.session == nil)
        #expect(record.controls == ProviderControls(compaction: .unknown, reasoningSummary: .unknown))
    }

    @Test func aReadingIsCurrentForFiveMinutesOrUntilItsReset() {
        #expect(UsageReading.status(of: nil, now: Self.checked) == .unavailable)
        #expect(UsageReading.status(of: reading(5), now: Self.checked + 299) == .current)
        #expect(UsageReading.status(of: reading(5), now: Self.checked + 300) == .stale)
        #expect(UsageReading.status(of: reading(5, resets: 10), now: Self.checked + 9) == .current)
        #expect(UsageReading.status(of: reading(5, resets: 10), now: Self.checked + 10) == .stale)
        #expect(UsageReading.status(of: reading(5), now: Self.checked - 3600) == .stale) // the clock was set back
    }

    @Test func usageIsShownWithoutGuessing() {
        func shown(_ reading: UsageReading?, after seconds: TimeInterval = 0) -> UsageLevel {
            UsageLevel(reading, now: Self.checked + seconds, calendar: Self.calendar)
        }
        #expect(shown(nil).label == "Unknown" && shown(nil).fraction == nil)
        #expect(shown(reading(nil)).label == "Unknown" && shown(reading(nil)).fraction == nil)
        #expect(shown(reading(0)).label == "0%" && shown(reading(0)).fraction == 0)
        #expect(!shown(reading(60)).isHigh && shown(reading(61)).isHigh)
        #expect(shown(reading(130)).fraction == 1)
        // 1900000000 is 5:46 PM UTC.
        #expect(shown(reading(61), after: 301).label == "61% at 5:46 PM" && shown(reading(61), after: 301).isStale)
        #expect(!shown(reading(61), after: 301).isHigh)
        #expect(shown(reading(61, resets: 10), after: 11).label == "Unknown since reset" && shown(reading(61, resets: 10), after: 11).fraction == nil)
    }

    @Test func eachLimitAndWindowHasAName() {
        #expect(reading(1).title(for: "codex") == "Session usage")
        #expect(reading(1, minutes: 10080).title(for: "codex") == "Weekly usage")
        #expect(reading(1, limit: "opus", minutes: 10080).title(for: "claude") == "Opus weekly usage")
        #expect(reading(1, minutes: 43200).title(for: "codex") == "30-day usage")
        #expect(reading(1, minutes: 60).title(for: "codex") == "1-hour usage")
        #expect(reading(1, minutes: nil).title(for: "codex") == "Primary usage")
    }

    @Test func aLimitNamedAfterItsWindowIsNamedOnce() {
        let overage = UsageReading(
            limitID: "overage", window: "overage", windowMinutes: nil, usedPercent: nil, resetsAt: nil, source: "session", checkedAt: Self.checked
        )
        #expect(overage.title(for: "claude") == "Overage usage")
    }

    /// The account's own limits only: another model's weekly limit isn't the week.
    @Test func sessionAndWeekAreTheMainLimits() {
        let record = ProviderCapabilities(
            host: "mac", profile: "p", provider: "claude", version: nil, models: nil, usage: [reading(90, limit: "opus", minutes: 10080)]
        )
        #expect(record.week == nil && record.usage.count == 1)
    }

    @Test func onlyASupportedControlIsCalledSupported() {
        #expect([ControlSupport.supported, .unsupported, .unknown].map(\.label) == ["Supported", "Not supported", "Unknown"])
    }
}
