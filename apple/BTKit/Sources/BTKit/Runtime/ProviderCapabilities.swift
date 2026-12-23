import Foundation

/// What one provider can do on one host and how much of its subscription is used, as far as it says.
///
/// `bt/llm/capabilities.py` makes it. Records from two hosts are never merged, even for the same provider.
public struct ProviderCapabilities: Decodable, Equatable, Sendable {
    public let host: String
    public let profile: String
    public let provider: String
    public let version: String?
    /// Nil when the provider couldn't list them.
    public let models: [RuntimeModel]?
    public let controls: ProviderControls
    /// At most one per limit and window. A missing one is unavailable, not zero.
    public let usage: [UsageReading]

    /// The subscription's own limits. A limit for one model isn't one of these.
    var session: UsageReading? { mainLimit(minutes: 300) }
    var week: UsageReading? { mainLimit(minutes: 7 * 24 * 60) }

    private func mainLimit(minutes: Int) -> UsageReading? {
        usage.first { $0.limitID == provider && $0.windowMinutes == minutes }
    }

    init(
        host: String, profile: String, provider: String, version: String?, models: [RuntimeModel]?,
        controls: ProviderControls = ProviderControls(), usage: [UsageReading] = []
    ) {
        self.host = host
        self.profile = profile
        self.provider = provider
        self.version = version
        self.models = models
        self.controls = controls
        self.usage = usage
    }

    private enum CodingKeys: String, CodingKey { case host, profile, provider, version, models, controls, usage }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.init(
            host: try c.decode(String.self, forKey: .host),
            profile: try c.decode(String.self, forKey: .profile),
            provider: try c.decode(String.self, forKey: .provider),
            version: try c.decodeIfPresent(String.self, forKey: .version),
            models: try c.decodeIfPresent([RuntimeModel].self, forKey: .models),
            controls: try c.decodeIfPresent(ProviderControls.self, forKey: .controls) ?? ProviderControls(),
            usage: try c.decodeIfPresent([UsageReading].self, forKey: .usage) ?? []
        )
    }
}

/// `RuntimeReport` carries the whole record in its `usage`.
public typealias RuntimeUsage = ProviderCapabilities

public enum ControlSupport: String, Sendable {
    case supported, unsupported, unknown

    var label: String {
        switch self {
        case .supported: "Supported"
        case .unsupported: "Not supported"
        case .unknown: "Unknown"
        }
    }
}

public struct ProviderControls: Decodable, Equatable, Sendable {
    public let compaction: ControlSupport
    public let reasoningSummary: ControlSupport

    init(compaction: ControlSupport = .unknown, reasoningSummary: ControlSupport = .unknown) {
        self.compaction = compaction
        self.reasoningSummary = reasoningSummary
    }

    private enum CodingKeys: String, CodingKey { case compaction, reasoningSummary }

    /// Anything missing or not understood is unknown.
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func support(_ key: CodingKeys) throws -> ControlSupport {
            try c.decodeIfPresent(String.self, forKey: key).flatMap(ControlSupport.init) ?? .unknown
        }
        self.init(compaction: try support(.compaction), reasoningSummary: try support(.reasoningSummary))
    }
}

/// How much of one limit was used in one window when it was last checked.
public struct UsageReading: Decodable, Equatable, Sendable {
    public enum Status: Equatable, Sendable { case current, stale, unavailable }

    static let currentSeconds: TimeInterval = 5 * 60  // the same in bt/llm/capabilities.py

    public let limitID: String
    /// The provider's own name for it.
    public let window: String
    public let windowMinutes: Int?
    /// Nil when nobody said, which is not zero.
    public let usedPercent: Double?
    public let resetsAt: Date?
    public let source: String
    public let checkedAt: Date

    var id: [String] { [limitID, window] }

    /// Worked out here, because it changes while the record is on screen.
    static func status(of reading: UsageReading?, now: Date) -> Status {
        guard let reading else { return .unavailable }
        return reading.hasReset(by: now) || now.timeIntervalSince(reading.checkedAt) >= currentSeconds ? .stale : .current
    }

    func hasReset(by now: Date) -> Bool { resetsAt.map { $0 <= now } ?? false }

    /// "Session usage", "Opus weekly usage".
    func title(for provider: String) -> String {
        let period = switch windowMinutes {
        case 300: "session"
        case 7 * 24 * 60: "weekly"
        case let minutes? where minutes >= 24 * 60: "\(minutes / (24 * 60))-day"
        case let minutes? where minutes >= 60: "\(minutes / 60)-hour"
        case let minutes?: "\(minutes)-minute"
        case nil: window
        }
        let words = ((limitID == provider || limitID == period ? [] : [limitID]) + [period, "usage"]).joined(separator: " ").replacingOccurrences(of: "_", with: " ")
        return words.prefix(1).uppercased() + words.dropFirst()
    }

    init(limitID: String, window: String, windowMinutes: Int?, usedPercent: Double?, resetsAt: Date?, source: String, checkedAt: Date) {
        self.limitID = limitID
        self.window = window
        self.windowMinutes = windowMinutes
        self.usedPercent = usedPercent
        self.resetsAt = resetsAt
        self.source = source
        self.checkedAt = checkedAt
    }

    private enum CodingKeys: String, CodingKey {
        case limitID = "limitId", window, windowMinutes, usedPercent, resetsAt, source, checkedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.init(
            limitID: try c.decode(String.self, forKey: .limitID),
            window: try c.decode(String.self, forKey: .window),
            windowMinutes: try c.decodeIfPresent(Int.self, forKey: .windowMinutes),
            usedPercent: try c.decodeIfPresent(Double.self, forKey: .usedPercent),
            resetsAt: try c.decodeIfPresent(Double.self, forKey: .resetsAt).map(Date.init(timeIntervalSince1970:)),
            source: try c.decode(String.self, forKey: .source),
            checkedAt: Date(timeIntervalSince1970: try c.decode(Double.self, forKey: .checkedAt))
        )
    }
}

/// A reading as the usage blocks show it.
struct UsageLevel: Equatable {
    let label: String
    /// Nil when there's nothing to draw a bar from.
    let fraction: Double?
    let isStale: Bool
    /// Past 60%, shown in amber. An old reading doesn't warn.
    let isHigh: Bool

    init(_ reading: UsageReading?, now: Date, calendar: Calendar) {
        isStale = UsageReading.status(of: reading, now: now) == .stale
        guard let reading, let percent = reading.usedPercent else {
            (label, fraction, isHigh) = ("Unknown", nil, false)
            return
        }
        // The percentage was for the window that ended.
        guard !reading.hasReset(by: now) else {
            (label, fraction, isHigh) = ("Unknown since reset", nil, false)
            return
        }
        let used = BTFormat.percent(percent / 100)
        label = isStale ? "\(used) at \(ChatText.time(reading.checkedAt, now: now, calendar: calendar))" : used
        fraction = min(max(percent / 100, 0), 1)
        isHigh = !isStale && percent > 60
    }
}
