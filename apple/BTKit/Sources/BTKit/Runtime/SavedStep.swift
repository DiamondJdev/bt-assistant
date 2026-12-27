import Foundation

/// An `ActivityStep` as it's kept with its reply: what kind it was, the tool's name and whether it worked. Never
/// arguments, file contents, command text or what the model thought. `_step` in `server/bt/llm/turns.py` makes the same.
public struct SavedStep: Codable, Equatable, Sendable {
    let kind: String
    var name: String?
    var worked: Bool?

    /// The server's limits. It would refuse the whole reply over a step past them.
    private static let most = 500, longestName = 128

    /// Nil when there are none.
    static func all(_ steps: [ActivityStep]) -> [SavedStep]? {
        steps.isEmpty ? nil : steps.prefix(most).map(SavedStep.init(_:))
    }

    /// Nil for a kind only a newer app knows.
    var step: ActivityStep? {
        switch kind {
        case "reasoning": .reasoning(item: "", text: "")
        case "tool": .tool(id: "", name: name ?? "", worked: worked)
        case "declined": .declined(name ?? "")
        case "file": .file(id: "", kind: name ?? "", worked: worked)
        case "refused": .refused(kind: name ?? "")
        case "unconfirmed": .unconfirmed(name ?? "")
        case "compacted": .compacted
        default: nil
        }
    }

    var json: JSONValue {
        var fields: [String: JSONValue] = ["kind": .string(kind)]
        fields["name"] = name.map(JSONValue.string)
        fields["worked"] = worked.map(JSONValue.bool)
        return .object(fields)
    }
}

extension SavedStep {
    init(_ step: ActivityStep) {
        func short(_ name: String) -> String { String(String.UnicodeScalarView(name.unicodeScalars.prefix(Self.longestName))) }
        self = switch step {
        case .reasoning: SavedStep(kind: "reasoning")
        case .tool(_, let name, let worked): SavedStep(kind: "tool", name: short(name), worked: worked)
        case .declined(let name): SavedStep(kind: "declined", name: short(name))
        case .file(_, let kind, let worked): SavedStep(kind: "file", name: short(kind), worked: worked)
        case .refused(let kind): SavedStep(kind: "refused", name: short(kind))
        case .unconfirmed(let name): SavedStep(kind: "unconfirmed", name: short(name))
        case .compacted: SavedStep(kind: "compacted")
        }
    }
}
