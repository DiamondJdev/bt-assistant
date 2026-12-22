import Foundation

/// Frames of Firefly's `/runtime/v1/ws`. `server/tests/fixtures/direct/v1.json` shows every one.
enum DirectRequest: Equatable, Sendable {
    case hello(profileID: String)
    case begin(sessionID: String, requestID: String, revision: Int, provider: String, text: String)
    case finish(turnID: String, revision: Int, status: String, text: String, nativeRef: String?)
    case cancel(turnID: String)
    case requestStatus(requestID: String)
    case sessionStatus(sessionID: String)

    static let version = 1

    var json: JSONValue {
        func frame(_ type: String, _ fields: [String: JSONValue]) -> JSONValue {
            .object(fields.merging(["v": .number(Double(Self.version)), "type": .string(type)]) { field, _ in field })
        }
        return switch self {
        case .hello(let profileID):
            frame("hello", ["profile_id": .string(profileID)])
        case .begin(let sessionID, let requestID, let revision, let provider, let text):
            frame("begin", [
                "session_id": .string(sessionID), "request_id": .string(requestID), "revision": .number(Double(revision)),
                "provider": .string(provider), "text": .string(text),
            ])
        case .finish(let turnID, let revision, let status, let text, let nativeRef):
            frame("finish", [
                "turn_id": .string(turnID), "revision": .number(Double(revision)), "status": .string(status),
                "text": .string(text), "native_ref": nativeRef.map(JSONValue.string) ?? .null,
            ])
        case .cancel(let turnID): frame("cancel", ["turn_id": .string(turnID)])
        case .requestStatus(let requestID): frame("status", ["request_id": .string(requestID)])
        case .sessionStatus(let sessionID): frame("status", ["session_id": .string(sessionID)])
        }
    }
}

/// Firefly's permission to run one turn here.
struct DirectTicket: Decodable, Equatable, Sendable {
    struct Message: Decodable, Equatable, Sendable { let role: String, text: String }

    let turnID: String
    let sessionID: String
    let revision: Int
    let history: [Message]
    let resumeRef: String?
    let seenRevision: Int

    private enum CodingKeys: String, CodingKey {
        case turnID = "turn_id", sessionID = "session_id", revision, history
        case resumeRef = "resume_ref", seenRevision = "seen_revision"
    }
}

struct DirectReceipt: Decodable, Equatable, Sendable {
    let turnID: String
    let sessionID: String
    let status: String
    let revision: Int

    private enum CodingKeys: String, CodingKey { case turnID = "turn_id", sessionID = "session_id", status, revision }
}

struct DirectStatus: Decodable, Equatable, Sendable {
    let sessionID: String
    let revision: Int
    let ticket: DirectTicket?
    let receipt: DirectReceipt?

    private enum CodingKeys: String, CodingKey { case sessionID = "session_id", revision, ticket, receipt }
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
    case error(DirectRefusal)

    private enum CodingKeys: String, CodingKey { case v, type, profileID = "profile_id" }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        guard try values.decode(Int.self, forKey: .v) == DirectRequest.version else {
            throw DecodingError.dataCorruptedError(forKey: .v, in: values, debugDescription: "Unsupported version")
        }
        self = switch try values.decode(String.self, forKey: .type) {
        case "ready": .ready(profileID: try values.decode(String.self, forKey: .profileID))
        case "ticket": .ticket(try DirectTicket(from: decoder))
        case "receipt": .receipt(try DirectReceipt(from: decoder))
        case "status": .status(try DirectStatus(from: decoder))
        case "error": .error(try DirectRefusal(from: decoder))
        default: throw DecodingError.dataCorruptedError(forKey: .type, in: values, debugDescription: "Unknown frame")
        }
    }
}
