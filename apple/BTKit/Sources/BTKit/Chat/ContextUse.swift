import Foundation

/// How many tokens a provider's copy of a conversation takes, and how many its model holds.
public struct ContextUse: Codable, Equatable, Sendable {
    let used: Int
    let window: Int

    var fraction: Double { min(1, Double(used) / Double(window)) }

    /// "258K" or "1M".
    static func tokens(_ count: Int) -> String {
        count.formatted(.number.notation(.compactName).locale(Locale(identifier: "en_US")))
    }
}

extension ContextUse {
    /// The runtime's `context`. Nil when it doesn't say, or says something impossible.
    init?(_ body: JSONValue?) {
        guard case .object(let body)? = body, case .number(let used)? = body["used"], case .number(let window)? = body["window"],
              let used = Int(exactly: used.rounded()), let window = Int(exactly: window.rounded()), used >= 0, window > 0 else { return nil }
        self.init(used: used, window: window)
    }
}

/// The last reading of each conversation, kept across launches: only a reply brings a new one.
struct ContextReadings: Codable, Equatable {
    static let key = "chatContextReadings"
    static let limit = 200

    struct Reading: Codable, Equatable { let used: Int, at: Date }

    private(set) var kept: [String: Reading] = [:]
    /// How much each model holds, by provider and model. Codex says it only with a reply.
    private(set) var windows: [String: Int] = [:]

    private static func key(_ session: String, _ branch: String, _ provider: String) -> String { "\(session)#\(branch)#\(provider)" }

    func adding(_ use: ContextUse, from choice: ModelChoice, at: Date, in session: String, _ branch: String) -> Self {
        var new = self
        new.kept[Self.key(session, branch, choice.provider)] = Reading(used: use.used, at: at)
        new.windows["\(choice.provider)/\(choice.model)"] = use.window
        if new.kept.count > Self.limit, let oldest = new.kept.min(by: { $0.value.at < $1.value.at })?.key { new.kept[oldest] = nil }
        return new
    }

    func removing(_ provider: String, in session: String, _ branch: String) -> Self {
        var new = self
        new.kept[Self.key(session, branch, provider)] = nil
        return new
    }

    func removing(session: String) -> Self {
        var new = self
        new.kept = kept.filter { !$0.key.hasPrefix("\(session)#") }
        return new
    }

    /// What `choice` would start from. Nil when its provider has no copy here, or nobody has said how much the model holds.
    func use(for choice: ModelChoice, in session: String, _ branch: String) -> ContextUse? {
        guard let reading = kept[Self.key(session, branch, choice.provider)],
              let window = windows["\(choice.provider)/\(choice.model)"] else { return nil }
        return ContextUse(used: reading.used, window: window)
    }

    static func load(_ defaults: UserDefaults?) -> Self {
        defaults?.data(forKey: key).flatMap { try? JSONDecoder().decode(Self.self, from: $0) } ?? Self()
    }

    func save(_ defaults: UserDefaults?) {
        defaults?.set(try? JSONEncoder().encode(self), forKey: Self.key)
    }
}

extension ChatModel {
    /// How full the conversation on screen is for the model that answers next. Nil until a reply has said.
    var contextUse: ContextUse? {
        guard let choice, let selectedSessionID else { return nil }
        return contexts.use(for: choice, in: selectedSessionID, branchID ?? DirectRequest.mainBranch)
    }

    /// Nil forgets what was known, for when it's no longer true.
    func note(_ use: ContextUse?, from choice: ModelChoice, in session: String, _ branch: String) {
        contexts = use.map { contexts.adding($0, from: choice, at: Date(), in: session, branch) }
            ?? contexts.removing(choice.provider, in: session, branch)
        contexts.save(defaults)
    }
}
