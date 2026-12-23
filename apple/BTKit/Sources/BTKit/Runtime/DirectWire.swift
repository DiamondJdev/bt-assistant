import Foundation

/// Frames of Firefly's `/runtime/v1/ws`. `server/tests/fixtures/direct/v2.json` shows every one.
enum DirectRequest: Equatable, Sendable {
    case hello(profileID: String)
    case begin(sessionID: String, branchID: String, requestID: String, revision: Int, provider: String, text: String)
    case finish(turnID: String, revision: Int, status: String, text: String, nativeRef: String?)
    case cancel(turnID: String)
    case requestStatus(requestID: String)
    case sessionStatus(sessionID: String)
    /// Changes Firefly's state once, however often it's sent with the same id and arguments.
    case command(requestID: String, name: String, args: [String: JSONValue])
    case commandStatus(requestID: String)
    /// Everything that changed after `after`. An empty epoch asks for everything.
    case sync(epoch: String, after: Int)

    static let version = 2
    /// Every conversation's first branch.
    static let mainBranch = "main"

    var json: JSONValue {
        func frame(_ type: String, _ fields: [String: JSONValue]) -> JSONValue {
            .object(fields.merging(["v": .number(Double(Self.version)), "type": .string(type)]) { field, _ in field })
        }
        return switch self {
        case .hello(let profileID):
            frame("hello", ["profile_id": .string(profileID)])
        case .begin(let sessionID, let branchID, let requestID, let revision, let provider, let text):
            frame("begin", [
                "session_id": .string(sessionID), "branch_id": .string(branchID), "request_id": .string(requestID),
                "revision": .number(Double(revision)), "provider": .string(provider), "text": .string(text),
            ])
        case .finish(let turnID, let revision, let status, let text, let nativeRef):
            frame("finish", [
                "turn_id": .string(turnID), "revision": .number(Double(revision)), "status": .string(status),
                "text": .string(text), "native_ref": nativeRef.map(JSONValue.string) ?? .null,
            ])
        case .cancel(let turnID): frame("cancel", ["turn_id": .string(turnID)])
        case .requestStatus(let requestID): frame("status", ["request_id": .string(requestID)])
        case .sessionStatus(let sessionID): frame("status", ["session_id": .string(sessionID)])
        case .command(let requestID, let name, let args):
            frame("command", ["request_id": .string(requestID), "name": .string(name), "args": .object(args)])
        case .commandStatus(let requestID): frame("command_status", ["request_id": .string(requestID)])
        case .sync(let epoch, let after): frame("sync", ["epoch": .string(epoch), "after": .number(Double(after))])
        }
    }
}

/// Firefly's permission to run one turn here.
struct DirectTicket: Decodable, Equatable, Sendable {
    struct Message: Decodable, Equatable, Sendable { let role: String, text: String }

    let turnID: String
    let sessionID: String
    let branchID: String
    let revision: Int
    let history: [Message]
    let resumeRef: String?
    let seenRevision: Int

    private enum CodingKeys: String, CodingKey {
        case turnID = "turn_id", sessionID = "session_id", branchID = "branch_id", revision, history
        case resumeRef = "resume_ref", seenRevision = "seen_revision"
    }
}

struct DirectReceipt: Decodable, Equatable, Sendable {
    let turnID: String
    let sessionID: String
    let branchID: String
    let status: String
    let revision: Int

    private enum CodingKeys: String, CodingKey { case turnID = "turn_id", sessionID = "session_id", branchID = "branch_id", status, revision }
}

struct DirectStatus: Decodable, Equatable, Sendable {
    let sessionID: String
    let branchID: String
    let revision: Int
    let ticket: DirectTicket?
    let receipt: DirectReceipt?

    private enum CodingKeys: String, CodingKey { case sessionID = "session_id", branchID = "branch_id", revision, ticket, receipt }
}

struct DirectCommandReceipt: Decodable, Equatable, Sendable {
    let requestID: String
    let name: String
    let result: [String: JSONValue]

    private enum CodingKeys: String, CodingKey { case requestID = "request_id", name, result }
}

/// Firefly's refusal. Its message is written for the owner.
struct DirectRefusal: Decodable, Error, Equatable, Sendable {
    let code: String
    let message: String
}

enum DirectReply: Decodable, Equatable, Sendable {
    case ready(profileID: String)
    case ticket(DirectTicket)
    case receipt(DirectReceipt)
    case status(DirectStatus)
    case commandReceipt(DirectCommandReceipt)
    case changes(ChangePage)
    case error(DirectRefusal)

    private enum CodingKeys: String, CodingKey { case v, type, profileID = "profile_id" }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        let type = try values.decode(String.self, forKey: .type)
        // A server of another version says so in its own, and that has to be readable.
        guard try values.decode(Int.self, forKey: .v) == DirectRequest.version || type == "error" else {
            throw DecodingError.dataCorruptedError(forKey: .v, in: values, debugDescription: "Unsupported version")
        }
        self = switch type {
        case "ready": .ready(profileID: try values.decode(String.self, forKey: .profileID))
        case "ticket": .ticket(try DirectTicket(from: decoder))
        case "receipt": .receipt(try DirectReceipt(from: decoder))
        case "status": .status(try DirectStatus(from: decoder))
        case "command_receipt": .commandReceipt(try DirectCommandReceipt(from: decoder))
        case "changes": .changes(try ChangePage(from: decoder))
        case "error": .error(try DirectRefusal(from: decoder))
        default: throw DecodingError.dataCorruptedError(forKey: .type, in: values, debugDescription: "Unknown frame")
        }
    }
}
