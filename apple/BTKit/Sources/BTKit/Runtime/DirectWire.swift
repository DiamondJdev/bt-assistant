import Foundation

/// Sends a message as a new branch, in place of the one after `turnID`. Nil replaces the first message.
struct DirectFork: Codable, Equatable, Sendable { let turnID: String? }

/// Frames of Firefly's `/runtime/v1/ws`. `server/tests/fixtures/direct/v2.json` shows every one.
enum DirectRequest: Equatable, Sendable {
    case hello(profileID: String)
    case begin(sessionID: String, branchID: String, requestID: String, revision: Int, provider: String, text: String, attachmentIDs: [String] = [], fork: DirectFork? = nil)
    case finish(turnID: String, revision: Int, status: String, text: String, nativeRef: String?, steps: [SavedStep]? = nil)
    case cancel(turnID: String)
    case requestStatus(requestID: String)
    /// Without a branch, the one the last message went to.
    case sessionStatus(sessionID: String, branchID: String? = nil)
    /// Earlier messages on a running turn's own branch.
    case read(turnID: String, at: Int, count: Int, textOffset: Int)
    /// A memory, a skill or the schedules, for a running turn. `tool` is one of `LibraryTools.reads` or `ScheduleTools.list`. Answered with a `read` too.
    case library(turnID: String, tool: String, args: [String: JSONValue])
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
        case .begin(let sessionID, let branchID, let requestID, let revision, let provider, let text, let attachmentIDs, let fork):
            frame("begin", [
                "session_id": .string(sessionID), "branch_id": .string(branchID), "request_id": .string(requestID),
                "revision": .number(Double(revision)), "provider": .string(provider), "text": .string(text),
            ].merging(fork.map { ["fork": ["turn_id": $0.turnID.map(JSONValue.string) ?? .null]] } ?? [:]) { $1 }
                // Left out when there are none, so a server from before attachments still takes the message.
                .merging(attachmentIDs.isEmpty ? [:] : ["attachment_ids": .array(attachmentIDs.map(JSONValue.string))]) { $1 })
        case .finish(let turnID, let revision, let status, let text, let nativeRef, let steps):
            frame("finish", [
                "turn_id": .string(turnID), "revision": .number(Double(revision)), "status": .string(status),
                "text": .string(text), "native_ref": nativeRef.map(JSONValue.string) ?? .null,
                // Left out when there are none, so a server from before steps still takes the reply.
            ].merging(steps.map { ["steps": .array($0.map(\.json))] } ?? [:]) { $1 })
        case .cancel(let turnID): frame("cancel", ["turn_id": .string(turnID)])
        case .requestStatus(let requestID): frame("status", ["request_id": .string(requestID)])
        case .sessionStatus(let sessionID, let branchID):
            frame("status", ["session_id": .string(sessionID)].merging(branchID.map { ["branch_id": .string($0)] } ?? [:]) { $1 })
        case .read(let turnID, let at, let count, let textOffset):
            frame("read", [
                "turn_id": .string(turnID), "at": .number(Double(at)), "count": .number(Double(count)), "text_offset": .number(Double(textOffset)),
            ])
        case .library(let turnID, let tool, let args):
            frame("library", ["turn_id": .string(turnID), "tool": .string(tool), "args": .object(args)])
        case .command(let requestID, let name, let args):
            frame("command", ["request_id": .string(requestID), "name": .string(name), "args": .object(args)])
        case .commandStatus(let requestID): frame("command_status", ["request_id": .string(requestID)])
        case .sync(let epoch, let after): frame("sync", ["epoch": .string(epoch), "after": .number(Double(after))])
        }
    }
}

/// Firefly's permission to run one turn here.
struct DirectTicket: Decodable, Equatable, Sendable {
    struct Message: Decodable, Equatable, Sendable {
        let role: String, text: String
        /// The names of its files.
        var attachments: [String]?
    }

    let turnID: String
    let sessionID: String
    let branchID: String
    let revision: Int
    let history: [Message]
    let resumeRef: String?
    let seenRevision: Int
    /// What BT did or asked to do from this conversation, for the runtime to pass on. Nil from an older server.
    let actions: [JSONValue]?
    /// Memories and skills for this message, for the runtime to pass on. Nil from an older server.
    let library: String?
    /// The titles of all memories, for a new provider session.
    let titles: String?

    private enum CodingKeys: String, CodingKey {
        case turnID = "turn_id", sessionID = "session_id", branchID = "branch_id", revision, history, actions, library, titles
        case resumeRef = "resume_ref", seenRevision = "seen_revision"
    }
}

struct DirectReceipt: Decodable, Equatable, Sendable {
    let turnID: String
    let sessionID: String
    let branchID: String
    let status: String
    let revision: Int
    /// The stored reply, if there is one.
    let replyID: String?

    private enum CodingKeys: String, CodingKey {
        case turnID = "turn_id", sessionID = "session_id", branchID = "branch_id", status, revision, replyID = "reply_id"
    }
}

struct DirectStatus: Decodable, Equatable, Sendable {
    let sessionID: String
    let branchID: String
    let revision: Int
    let ticket: DirectTicket?
    let receipt: DirectReceipt?
    /// As on a ticket, so a message can be measured before it's sent.
    let actions: [JSONValue]?
    /// This Mac's own session on that branch, by provider.
    let resumeRefs: [String: String]?

    private enum CodingKeys: String, CodingKey {
        case sessionID = "session_id", branchID = "branch_id", revision, ticket, receipt, actions, resumeRefs = "resume_refs"
    }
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
    /// The object's current one, where that helps.
    var revision: Int?
}

enum DirectReply: Decodable, Equatable, Sendable {
    /// The list is what each Claude model takes, for the runtime to go by. Nil from an older server.
    case ready(profileID: String, claudeModels: JSONValue? = nil)
    case ticket(DirectTicket)
    case receipt(DirectReceipt)
    case status(DirectStatus)
    case read(String)
    case commandReceipt(DirectCommandReceipt)
    case changes(ChangePage)
    case error(DirectRefusal)

    private enum CodingKeys: String, CodingKey { case v, type, text, profileID = "profile_id", claudeModels = "claude_models" }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        let type = try values.decode(String.self, forKey: .type)
        // A server of another version says so in its own, and that has to be readable.
        guard try values.decode(Int.self, forKey: .v) == DirectRequest.version || type == "error" else {
            throw DecodingError.dataCorruptedError(forKey: .v, in: values, debugDescription: "Unsupported version")
        }
        self = switch type {
        case "ready":
            .ready(
                profileID: try values.decode(String.self, forKey: .profileID),
                claudeModels: try values.decodeIfPresent(JSONValue.self, forKey: .claudeModels)
            )
        case "ticket": .ticket(try DirectTicket(from: decoder))
        case "receipt": .receipt(try DirectReceipt(from: decoder))
        case "status": .status(try DirectStatus(from: decoder))
        case "read": .read(try values.decode(String.self, forKey: .text))
        case "command_receipt": .commandReceipt(try DirectCommandReceipt(from: decoder))
        case "changes": .changes(try ChangePage(from: decoder))
        case "error": .error(try DirectRefusal(from: decoder))
        default: throw DecodingError.dataCorruptedError(forKey: .type, in: values, debugDescription: "Unknown frame")
        }
    }
}
