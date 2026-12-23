import Foundation

/// A message on its way: which view it was typed in, and its bubble there.
struct SentTurn {
    /// The turns it took the place of on screen, and the one before them.
    struct Replaced { let turn: ChatTurn, after: String?, rest: [ChatTurn], isEdit: Bool }

    let view: Int
    let turnID: String
    var replaced: Replaced?
    var hasArrived = false
}

struct WaitingCall {
    let module: any ToolModule
    let name: String
    let args: JSONValue
    let socket: any ChatSocket
}

/// Sorted `key: value` lines for an approval card; strings print bare, anything else as JSON.
func argumentLines(_ args: JSONValue) -> [String] {
    guard case .object(let fields) = args else { return [] }
    return fields.keys.sorted().map { key in
        let value: String
        if case .string(let text) = fields[key] {
            value = text
        } else {
            value = (try? JSONEncoder().encode(fields[key])).map { String(decoding: $0, as: UTF8.self) } ?? ""
        }
        return "\(key): \(value)"
    }
}

extension ChatModel {
    /// Turns on this Mac may only read, so a request to change a roadmap would go nowhere. Says so in the chat.
    func canChangeRoadmaps(orSay message: String) -> Bool {
        guard direct != nil else { return true }
        errorMessage = message
        return false
    }
}
