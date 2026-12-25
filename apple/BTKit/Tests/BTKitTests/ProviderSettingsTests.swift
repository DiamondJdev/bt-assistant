import Foundation
import Testing
@testable import BTKit

/// What Settings › Providers says about a subscription. Claude and Codex go through the same code.
@MainActor
struct ProviderSettingsTests {
    private static let now = Date(timeIntervalSince1970: 1_800_000_000)
    private static var utc: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .gmt
        return calendar
    }

    private static func reading(
        _ percent: Double? = 7, limit: String = "claude", minutes: Int? = 300, resetsIn: TimeInterval? = 47 * 60, checkedAgo: TimeInterval = 0
    ) -> UsageReading {
        UsageReading(
            limitID: limit, window: "primary", windowMinutes: minutes, usedPercent: percent,
            resetsAt: resetsIn.map { now + $0 }, source: "test", checkedAt: now - checkedAgo
        )
    }

    private static func card(_ reading: UsageReading?) -> UsageCardState { UsageCardState(reading, now: now, calendar: utc) }

    private static func record(_ provider: String, _ usage: [UsageReading]) -> ProviderCapabilities {
        ProviderCapabilities(host: "mac", profile: "mac-dev", provider: provider, version: "1", models: nil, usage: usage)
    }

    // MARK: Cards

    @Test func aCardShowsUseTimePassedAndTimeLeft() throws {
        let card = Self.card(Self.reading())
        #expect(card.percent == "7%" && card.caption == "used" && card.resetsIn == "47m")
        #expect(try abs(#require(card.elapsed) - 253.0 / 300) < 0.001)
        #expect(card.pace == .behind)
        #expect(Self.card(Self.reading(90)).pace == .ahead)
    }

    @Test(arguments: [(30, "1m"), (47 * 60, "47m"), (3600, "1h 0m"), (4 * 3600 + 12 * 60, "4h 12m"), (86400, "1d 0h"), (2 * 86400 + 10 * 3600 + 59, "2d 10h")] as [(TimeInterval, String)])
    func timeLeft(seconds: TimeInterval, shown: String) {
        #expect(UsageCardState.timeLeft(seconds) == shown)
    }

    @Test func anUnknownWindowOrResetHasNoMarker() {
        #expect(Self.card(Self.reading(minutes: nil)).elapsed == nil && Self.card(Self.reading(minutes: 0)).elapsed == nil)
        let endless = Self.card(Self.reading(resetsIn: nil))
        #expect(endless.elapsed == nil && endless.pace == nil && endless.resetsIn == nil && endless.percent == "7%")
        // A clock set back must not put the marker off the bar.
        #expect(Self.card(Self.reading(resetsIn: 6 * 3600)).elapsed == 0)
    }

    @Test func missingAndOldReadingsSaySo() {
        let missing = Self.card(nil)
        #expect(missing.percent == nil && missing.caption == "Not reported" && missing.fraction == nil)
        let reset = Self.card(Self.reading(resetsIn: -1))
        #expect(reset.percent == nil && reset.caption == "Limit starts with your first message" && reset.elapsed == nil && reset.resetsIn == nil)
        let old = Self.card(Self.reading(80, checkedAgo: 600))
        #expect(old.percent == "80%" && old.caption.hasPrefix("used at ") && !old.isHigh && old.pace == nil)
    }

    /// Both show the same two cards, even when one of them left a limit out.
    @Test(arguments: ["claude", "codex"])
    func bothProvidersGetTheSameCards(provider: String) {
        let week = Self.reading(limit: provider, minutes: 10080)
        let extra = Self.reading(limit: "opus", minutes: 10080)
        let cards = UsageCardState.limits(of: Self.record(provider, [extra, week]))
        #expect(cards.map(\.title) == ["Session", "Weekly", "Opus weekly limit"])
        #expect(cards.map(\.reading) == [nil, week, extra])
        #expect(UsageCardState.limits(of: Self.record(provider, [])).isEmpty && UsageCardState.limits(of: nil).isEmpty)
    }

    // MARK: Status

    private static func status(_ key: String, _ status: String = "ready", installed: Bool = true, signedIn: Bool = true, reset: Date? = nil, message: String? = nil) -> ProviderStatus {
        ProviderStatus(key: key, installed: installed, version: "1.2.3", signedIn: signedIn, accountLabel: "plus", status: status, resetAt: reset, message: message)
    }

    private static func summary(_ status: ProviderStatus) -> ProviderSummary { ProviderSummary(status, now: now, calendar: utc) }

    @Test(arguments: ["claude", "codex"])
    func bothProvidersSayTheSameThings(key: String) {
        #expect(Self.summary(Self.status(key)) == ProviderSummary(label: "Ready", hue: .ok, detail: "Plus plan · Version 1.2.3"))
        let limited = Self.summary(Self.status(key, "limited", reset: Self.now + 3600))
        #expect(limited == ProviderSummary(label: "Limited", hue: .warn, detail: "Resets at 9:00 AM · Plus plan · Version 1.2.3"))
        #expect(Self.summary(Self.status(key, "error", signedIn: false, message: "It's signed out.")) == ProviderSummary(label: "Signed out", hue: .warn, detail: "It's signed out."))
        #expect(Self.summary(Self.status(key, "error", installed: false, signedIn: false)).label == "Not installed")
        #expect(Self.summary(Self.status(key, "error")).label == "Unavailable")
        // The server also says "limited" when it can't confirm the sign-in.
        #expect(Self.summary(Self.status(key, "limited", signedIn: false)).label == "Signed out")
    }

    /// Only the CLI's "not logged in" means signed out; a check that failed doesn't.
    @Test func aFailedCheckIsNotASignOut() {
        #expect(Self.summary(Self.status("codex", "error", signedIn: false, message: "Could not check Codex's status.")).label == "Unavailable")
    }

    @Test func aReportThatIsntThereSaysWhy() {
        func of(_ state: SourceState<ProviderStatus>?) -> ProviderSummary { ProviderSummary(state, now: Self.now, calendar: Self.utc) }
        #expect(of(nil) == ProviderSummary(label: "Checking…", hue: .muted, detail: nil) && of(.loading) == of(nil))
        #expect(of(.unavailable("The runtime stopped.")) == ProviderSummary(label: "Unavailable", hue: .warn, detail: "The runtime stopped."))
        #expect(of(.stale(Self.status("claude"))) == ProviderSummary(label: "Ready", hue: .muted, detail: "May be out of date · Plus plan · Version 1.2.3"))
    }
}
