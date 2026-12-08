import Foundation
import Testing
@testable import BTKit

struct UsageLimitTests {
    private static let calendar: Calendar = {
        var c = Calendar.bt
        c.timeZone = TimeZone(identifier: "America/Chicago")!
        return c
    }()

    /// Thursday, 3 Dec 2026, 10:00 in Chicago.
    private static let now = calendar.date(from: DateComponents(year: 2026, month: 12, day: 3, hour: 10))!

    private static func at(day: Int, hour: Int, minute: Int = 0) -> Date {
        calendar.date(from: DateComponents(year: 2026, month: 12, day: day, hour: hour, minute: minute))!
    }

    private func message(_ reset: Date?) -> String {
        BTFormat.usageLimit("Claude's usage limit was reached.", resetAt: reset, now: Self.now, calendar: Self.calendar)
    }

    @Test func decodesResetAtOnErrorFrames() throws {
        let json = #"{"type":"error","message":"Claude's usage limit was reached.","reset_at":1796331600}"#
        let frame = try ChatJSON.decoder.decode(ServerFrame.self, from: Data(json.utf8))
        #expect(frame == .error("Claude's usage limit was reached.", resetAt: Date(timeIntervalSince1970: 1796331600)))
    }

    @Test func plainMessageWithoutResetTime() {
        #expect(message(nil) == "Claude's usage limit was reached.")
        #expect(message(Self.at(day: 2, hour: 15)) == "Claude's usage limit was reached.")
    }

    @Test func todayShowsOnlyTheTime() {
        #expect(message(Self.at(day: 3, hour: 15)) == "Claude's usage limit was reached. Try again at 3:00 PM.")
    }

    @Test func laterDaysAddTheDay() {
        #expect(message(Self.at(day: 4, hour: 9, minute: 5)) == "Claude's usage limit was reached. Try again tomorrow at 9:05 AM.")
        #expect(message(Self.at(day: 8, hour: 0)) == "Claude's usage limit was reached. Try again Tue at 12:00 AM.")
        #expect(message(Self.at(day: 10, hour: 13)) == "Claude's usage limit was reached. Try again Dec 10 at 1:00 PM.")
    }
}
