import Foundation

/// Something that happened while BT answered, in order. Only what the provider or BT itself reported.
public enum ActivityStep: Equatable, Sendable {
    /// Part of the summary a model gave of its thinking. `item` is one thought.
    case reasoning(item: String, text: String)
    /// `worked` is nil until the tool is done.
    case tool(id: String, name: String, worked: Bool?)
    /// The provider asked for something turns on this Mac may not do.
    case declined(String)
    /// The CLI read or changed a file, or ran a command. `worked` is nil from the owner's yes until it's done.
    case file(id: String, kind: String, worked: Bool?)
    /// The owner said no.
    case refused(kind: String)
    /// A job's change that may or may not have happened.
    case unconfirmed(String)
    /// The provider shortened its own copy of the conversation.
    case compacted

    /// A tool failed or may have, or BT wasn't allowed to use one.
    var isProblem: Bool {
        switch self {
        case .tool(_, _, false?), .file(_, _, false?), .declined, .unconfirmed: true
        default: false
        }
    }
}

extension [ActivityStep] {
    /// With what one `activity` frame says. Text for the same thought continues it.
    func adding(_ body: [String: JSONValue]) -> Self {
        func string(_ key: String) -> String? { if case .string(let value)? = body[key] { value } else { nil } }
        switch string("step") {
        case "reasoning":
            guard let item = string("item"), let text = string("text") else { return self }
            if case .reasoning(item, let before)? = last { return dropLast() + [.reasoning(item: item, text: before + text)] }
            return self + [.reasoning(item: item, text: text)]
        case "declined": return self + (string("name").map { [.declined($0)] } ?? [])
        case "file":
            guard let kind = string("kind"), case .bool(let worked)? = body["worked"] else { return self }
            let done = ActivityStep.file(id: string("call") ?? "", kind: kind, worked: worked)
            let running = ActivityStep.file(id: string("call") ?? "", kind: kind, worked: nil)
            return contains(running) ? map { $0 == running ? done : $0 } : self + [done]
        case "compacted": return self + [.compacted]
        default: return self
        }
    }

    func settling(_ callID: String, worked: Bool) -> Self {
        map { if case .tool(callID, let name, nil) = $0 { .tool(id: callID, name: name, worked: worked) } else { $0 } }
    }
}
