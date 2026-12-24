import Foundation

/// One line between the app and its Python companion. Separate from Firefly's `/runtime/v1/ws` contract.
public struct RuntimeFrame: Codable, Equatable, Sendable {
    public enum Kind: String, Codable, Sendable {
        case start, status, auth, fit, compact, interrupt, shutdown
        case toolResult = "tool_result"
        case permissionResult = "permission_result"
        case ready, delta, activity, ended, error
        case toolRequest = "tool_request"
        case permissionRequest = "permission_request"
    }

    public static let version = 1

    public let type: Kind
    /// Ties an answer to its command: a turn, a sign-in, a status check or a tool call.
    public let id: String
    public let body: [String: JSONValue]

    private enum CodingKeys: String, CodingKey { case v, type, id, body }

    public init(_ type: Kind, id: String, body: [String: JSONValue] = [:]) {
        self.type = type
        self.id = id
        self.body = body
    }

    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        let version = try values.decode(Int.self, forKey: .v)
        guard version == Self.version else {
            throw DecodingError.dataCorruptedError(forKey: .v, in: values, debugDescription: "Unsupported version \(version)")
        }
        type = try values.decode(Kind.self, forKey: .type)
        id = try values.decode(String.self, forKey: .id)
        body = try values.decode([String: JSONValue].self, forKey: .body)
    }

    public func encode(to encoder: Encoder) throws {
        var values = encoder.container(keyedBy: CodingKeys.self)
        try values.encode(Self.version, forKey: .v)
        try values.encode(type, forKey: .type)
        try values.encode(id, forKey: .id)
        try values.encode(body, forKey: .body)
    }
}

/// Joins pipe reads back into lines. A read can stop anywhere, even inside a character.
struct LineBuffer {
    struct TooLong: Error {}

    let limit: Int
    private var partial = Data()

    init(limit: Int) { self.limit = limit }

    mutating func lines(adding chunk: Data) throws -> [Data] {
        var pieces = chunk.split(separator: 0x0A, omittingEmptySubsequences: false)
        let rest = pieces.removeLast()
        let lines = pieces.map { piece in
            defer { partial = Data() }
            return partial + piece
        }
        partial.append(rest)
        guard partial.count <= limit, lines.allSatisfy({ $0.count <= limit }) else { throw TooLong() }
        return lines
    }
}
