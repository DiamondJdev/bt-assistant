import Foundation
import Observation

/// A command the owner always allows in one folder, in the provider's own words. `*` stands for anything after it.
struct CommandRule: Codable, Hashable, Identifiable {
    let provider: String
    let folder: String
    let rule: String

    var id: Self { self }
}

/// The owner's saved rules, kept on this Mac and shown in Settings › Permissions. They go out with each message.
@MainActor
@Observable
final class CommandRules {
    static let key = "commandRules"
    /// The runtime takes no more. The newest go out.
    static let limit = 500
    static let asksKey = "asksAboutEveryCommand"

    private(set) var saved: [CommandRule]
    /// Leaves the saved rules out, and keeps them for later.
    var asksEveryTime: Bool { didSet { defaults?.set(asksEveryTime, forKey: Self.asksKey) } }
    @ObservationIgnored private let defaults: UserDefaults?

    init(defaults: UserDefaults?) {
        self.defaults = defaults
        saved = defaults?.data(forKey: Self.key).flatMap { try? JSONDecoder().decode([CommandRule].self, from: $0) } ?? []
        asksEveryTime = defaults?.bool(forKey: Self.asksKey) ?? false
    }

    func applying(to provider: String, in folder: String) -> [String] {
        asksEveryTime ? [] : saved.filter { $0.provider == provider && $0.folder == folder }.suffix(Self.limit).map(\.rule)
    }

    func add(_ rule: CommandRule) {
        if !saved.contains(rule) { keep(saved + [rule]) }
    }

    func remove(_ rule: CommandRule) { keep(saved.filter { $0 != rule }) }

    func removeAll(in folder: String) { keep(saved.filter { $0.folder != folder }) }

    private func keep(_ rules: [CommandRule]) {
        saved = rules
        defaults?.set(try? JSONEncoder().encode(rules), forKey: Self.key)
    }
}
