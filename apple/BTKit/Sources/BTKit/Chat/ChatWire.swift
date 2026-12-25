import Foundation

/// Frame and REST shapes for the BT server's `/chat/ws`, `/sessions` and `/history`.
enum ChatJSON {
    static var decoder: JSONDecoder {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }
}

/// A saved approval request from the server. Every client sees every pending one.
public struct ServerRequest: Identifiable, Equatable, Decodable, Sendable {
    public let id: String
    /// Nil for requests from outside agents, which belong to no conversation.
    public let conversationID: String?
    public let provider: String
    public let kind: String
    public let summary: String
    public let createdAt: Double

    private enum CodingKeys: String, CodingKey { case id, conversationID = "conversationId", provider, kind, summary, createdAt }

    public init(id: String, conversationID: String?, provider: String, kind: String, summary: String, createdAt: Double) {
        self.id = id
        self.conversationID = conversationID
        self.provider = provider
        self.kind = kind
        self.summary = summary
        self.createdAt = createdAt
    }
}

/// One provider's readiness from `/providers`. Decode with `ChatJSON.decoder`.
public struct ProviderStatus: Decodable, Equatable, Sendable {
    public let key: String
    public let installed: Bool
    public let version: String?
    public let signedIn: Bool
    public let accountLabel: String?
    public let status: String
    public let resetAt: Date?
    public let message: String?

    /// `message` for Settings, without the server's hint to go to Settings to sign in.
    var settingsMessage: String? {
        guard let message, let hint = message.range(of: " Sign in from BT's settings") else { return message }
        return String(message[..<hint.lowerBound])
    }

    private enum CodingKeys: String, CodingKey { case key, installed, version, signedIn, accountLabel, status, resetAt, message }

    public init(key: String, installed: Bool, version: String?, signedIn: Bool, accountLabel: String?,
                status: String, resetAt: Date?, message: String?) {
        self.key = key
        self.installed = installed
        self.version = version
        self.signedIn = signedIn
        self.accountLabel = accountLabel
        self.status = status
        self.resetAt = resetAt
        self.message = message
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.init(
            key: try c.decode(String.self, forKey: .key),
            installed: try c.decode(Bool.self, forKey: .installed),
            version: try c.decodeIfPresent(String.self, forKey: .version),
            signedIn: try c.decode(Bool.self, forKey: .signedIn),
            accountLabel: try c.decodeIfPresent(String.self, forKey: .accountLabel),
            status: try c.decode(String.self, forKey: .status),
            resetAt: try c.decodeIfPresent(Double.self, forKey: .resetAt).map(Date.init(timeIntervalSince1970:)),
            message: try c.decodeIfPresent(String.self, forKey: .message)
        )
    }
}

/// One provider's failure when both subscriptions failed. Decode with `ChatJSON.decoder`.
public struct ProviderFailure: Decodable, Equatable, Sendable {
    public let provider: String
    public let kind: String
    public let message: String
    public let resetAt: Date?

    private enum CodingKeys: String, CodingKey { case provider, kind, message, resetAt }

    public init(provider: String, kind: String, message: String, resetAt: Date?) {
        self.provider = provider
        self.kind = kind
        self.message = message
        self.resetAt = resetAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.init(
            provider: try c.decode(String.self, forKey: .provider),
            kind: try c.decode(String.self, forKey: .kind),
            message: try c.decode(String.self, forKey: .message),
            resetAt: try c.decodeIfPresent(Double.self, forKey: .resetAt).map(Date.init(timeIntervalSince1970:))
        )
    }
}

/// A Codex device-code sign-in from `/providers/codex/login`. Decode with `ChatJSON.decoder`.
public struct CodexLogin: Decodable, Equatable, Sendable {
    public let loginID: String
    public let userCode: String
    public let verificationURL: URL
    /// "pending", "succeeded" or "failed".
    public let state: String
    public let message: String?

    private enum CodingKeys: String, CodingKey {
        case loginID = "loginId", userCode, verificationURL = "verificationUrl", state, message
    }

    public init(loginID: String, userCode: String, verificationURL: URL, state: String, message: String?) {
        self.loginID = loginID
        self.userCode = userCode
        self.verificationURL = verificationURL
        self.state = state
        self.message = message
    }
}

/// A frame from the server. Decode with `ChatJSON.decoder`.
public enum ServerFrame: Decodable, Equatable, Sendable {
    /// `provider` is the conversation's (or the server's default); `providers` lists both subscriptions.
    case session(id: String, requests: [ServerRequest] = [], provider: String? = nil, fallbackFrom: String? = nil,
                 providers: [ProviderStatus] = [])
    /// Changed provider statuses only; merge by key.
    case providers([ProviderStatus])
    /// The chosen provider failed before any output, so the other one is answering this turn.
    case fallback(from: String, to: String, kind: String, resetAt: Date?)
    case request(ServerRequest)
    case requestResolved(id: String)
    case delta(String)
    case done(text: String, compute: String, toolsUsed: [String], turnID: String? = nil, metrics: ServerMetrics? = nil,
              provider: String? = nil, fallbackFrom: String? = nil)
    case metrics(turnID: String, metrics: ServerMetrics)
    case error(String, turnID: String? = nil, metrics: ServerMetrics? = nil, resetAt: Date? = nil, failures: [ProviderFailure] = [])
    case toolApproved(id: String)
    case toolCancelled(id: String)
    /// A call to one of the tools offered in `hello`; answer with `ClientFrame.toolResult`.
    case toolCall(id: String, name: String, args: JSONValue)
    case unknown

    private enum CodingKeys: String, CodingKey {
        case type, sessionId, text, compute, toolsUsed, message, id, name, args, turnId, metrics, resetAt, requests, request
        case provider, fallbackFrom, providers, from, to, kind, failures
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        switch try c.decode(String.self, forKey: .type) {
        case "session":
            self = .session(id: try c.decode(String.self, forKey: .sessionId),
                            requests: (try? c.decode([ServerRequest].self, forKey: .requests)) ?? [],
                            provider: try? c.decode(String.self, forKey: .provider),
                            fallbackFrom: try? c.decode(String.self, forKey: .fallbackFrom),
                            providers: (try? c.decode([ProviderStatus].self, forKey: .providers)) ?? [])
        case "providers":
            self = .providers(try c.decode([ProviderStatus].self, forKey: .providers))
        case "fallback":
            self = .fallback(from: try c.decode(String.self, forKey: .from), to: try c.decode(String.self, forKey: .to),
                             kind: try c.decode(String.self, forKey: .kind),
                             resetAt: (try? c.decode(Double.self, forKey: .resetAt)).map(Date.init(timeIntervalSince1970:)))
        case "request":
            self = .request(try c.decode(ServerRequest.self, forKey: .request))
        case "request_resolved":
            self = .requestResolved(id: try c.decode(String.self, forKey: .id))
        case "delta":
            self = .delta(try c.decode(String.self, forKey: .text))
        case "done":
            self = .done(
                text: try c.decode(String.self, forKey: .text),
                compute: try c.decode(String.self, forKey: .compute),
                toolsUsed: try c.decode([String].self, forKey: .toolsUsed),
                turnID: try? c.decode(String.self, forKey: .turnId),
                metrics: try? c.decode(ServerMetrics.self, forKey: .metrics),
                provider: try? c.decode(String.self, forKey: .provider),
                fallbackFrom: try? c.decode(String.self, forKey: .fallbackFrom)
            )
        case "metrics":
            if let turnID = try? c.decode(String.self, forKey: .turnId),
               let metrics = try? c.decode(ServerMetrics.self, forKey: .metrics) {
                self = .metrics(turnID: turnID, metrics: metrics)
            } else {
                self = .unknown
            }
        case "error":
            self = .error(try c.decode(String.self, forKey: .message),
                          turnID: try? c.decode(String.self, forKey: .turnId),
                          metrics: try? c.decode(ServerMetrics.self, forKey: .metrics),
                          resetAt: (try? c.decode(Double.self, forKey: .resetAt)).map(Date.init(timeIntervalSince1970:)),
                          failures: (try? c.decode([ProviderFailure].self, forKey: .failures)) ?? [])
        case "tool_approved":
            self = .toolApproved(id: try c.decode(String.self, forKey: .id))
        case "tool_cancelled":
            self = .toolCancelled(id: try c.decode(String.self, forKey: .id))
        case "tool_call":
            var args = (try? c.decode(JSONValue.self, forKey: .args)) ?? [:]
            if case .object = args {} else { args = [:] }
            self = .toolCall(id: try c.decode(String.self, forKey: .id), name: try c.decode(String.self, forKey: .name), args: args)
        default:
            self = .unknown
        }
    }
}

/// A frame to the server. `hello` offers the modules' tools on every connect; the server
/// never sends `tool_call` to a client that offered none.
public enum ClientFrame: Encodable, Equatable, Sendable {
    case hello(tools: [ToolDefinition])
    /// `provider` switches the conversation's provider; nil keeps it.
    case message(text: String, context: String?, turnID: String? = nil, diagnostics: Bool = false, provider: String? = nil)
    case toolResult(id: String, ok: Bool, content: String)
    case toolApproval(id: String)
    /// The owner's answer to a `ServerRequest`: accept, accept_for_session, decline or cancel.
    case decision(requestID: String, decision: String, feedback: String?)

    private enum CodingKeys: String, CodingKey {
        case type, tools, text, context, id, ok, content, turnID = "turn_id", diagnostics, provider
        case requestID = "request_id", decision, feedback
    }
    private enum ToolKeys: String, CodingKey { case name, description, parameters }

    public func encode(to encoder: any Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .hello(let tools):
            try c.encode("hello", forKey: .type)
            // `needsApproval` stays on the Mac.
            var list = c.nestedUnkeyedContainer(forKey: .tools)
            for tool in tools {
                var t = list.nestedContainer(keyedBy: ToolKeys.self)
                try t.encode(tool.name, forKey: .name)
                try t.encode(tool.description, forKey: .description)
                try t.encode(tool.parameters, forKey: .parameters)
            }
        case .message(let text, let context, let turnID, let diagnostics, let provider):
            try c.encode("message", forKey: .type)
            try c.encode(text, forKey: .text)
            try c.encodeIfPresent(context, forKey: .context)
            try c.encodeIfPresent(provider, forKey: .provider)
            if diagnostics {
                try c.encode(true, forKey: .diagnostics)
                try c.encodeIfPresent(turnID, forKey: .turnID)
            }
        case .decision(let requestID, let decision, let feedback):
            try c.encode("decision", forKey: .type)
            try c.encode(requestID, forKey: .requestID)
            try c.encode(decision, forKey: .decision)
            try c.encodeIfPresent(feedback, forKey: .feedback)
        case .toolApproval(let id):
            try c.encode("tool_approval", forKey: .type)
            try c.encode(id, forKey: .id)
        case .toolResult(let id, let ok, let content):
            try c.encode("tool_result", forKey: .type)
            try c.encode(id, forKey: .id)
            try c.encode(ok, forKey: .ok)
            try c.encode(content, forKey: .content)
        }
    }
}

public struct ChatSessionSummary: Decodable, Identifiable, Equatable, Sendable {
    public let id: String
    public let label: String
    public let updatedAt: Double
    /// Nil until the conversation has a stored provider (older servers send neither).
    public var provider: String? = nil
    public var fallbackFrom: String? = nil
    /// Only from a search, and nil there when it's the title that matches.
    public var match: ChatMatch? = nil
}

/// One entry of the server's memory index (`GET /memories`).
public struct ServerMemory: Decodable, Equatable, Sendable {
    public let name: String
    public let description: String
    public let type: String
    /// ISO 8601, UTC.
    public let updated: String
}

public struct ChatTurn: Decodable, Identifiable, Equatable, Sendable {
    public let id: String
    public let ts: Double
    /// `"user"` or `"bt"`.
    public let role: String
    public let text: String
    public let compute: String?
    /// The branch it was written on. Nil until the server has sent it.
    public var branchID: String? = nil
    /// The branch of every version of this turn, oldest first. Empty when there is only this one.
    public var alternatives: [String]? = nil
    /// Nil from a server older than attachments.
    public var attachments: [ChatFile]? = nil
    /// What BT did for this reply. Nil from a server older than saved steps.
    public var steps: [SavedStep]? = nil

    var files: [ChatFile] { attachments ?? [] }

    private enum CodingKeys: String, CodingKey { case id, ts, role, text, compute, branchID = "branchId", alternatives, attachments, steps }
}

/// URLs for one server address, such as `https://bt.example.ts.net`.
public struct ChatEndpoints: Equatable, Sendable {
    private let base: URLComponents

    /// Nil unless the address is an `http` or `https` URL with a host. BT Dev also refuses
    /// servers that aren't on this Mac until the owner allows them in Settings.
    public init?(serverAddress: String) {
        self.init(serverAddress: serverAddress, loopbackOnly: RuntimeProfile.loopbackOnly)
    }

    init?(serverAddress: String, loopbackOnly: Bool) {
        let trimmed = serverAddress.trimmingCharacters(in: .whitespacesAndNewlines)
        guard var parts = URLComponents(string: trimmed),
              let scheme = parts.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = parts.host, !host.isEmpty,
              !loopbackOnly || ["127.0.0.1", "localhost", "::1", "[::1]"].contains(host.lowercased())
        else { return nil }
        parts.scheme = scheme
        while parts.path.hasSuffix("/") { parts.path.removeLast() }
        parts.query = nil
        parts.fragment = nil
        base = parts
    }

    public var sessionsURL: URL { url(path: "/sessions") }
    func sessionsURL(matching query: String = "", limit: Int) -> URL {
        let words = query.isEmpty ? [] : [URLQueryItem(name: "q", value: query)]
        return url(path: "/sessions", query: [URLQueryItem(name: "limit", value: String(limit))] + words)
    }

    public var memoriesURL: URL { url(path: "/memories") }
    public var libraryURL: URL { url(path: "/library") }
    public var requestsURL: URL { url(path: "/requests") }
    public var providersURL: URL { url(path: "/providers") }
    /// `refresh` makes the server check again instead of answering from its last check.
    func providersURL(refresh: Bool) -> URL {
        url(path: "/providers", query: refresh ? [URLQueryItem(name: "refresh", value: "true")] : [])
    }
    public var codexLoginURL: URL { url(path: "/providers/codex/login") }

    /// Where the Mac app reserves the turns it runs itself.
    public var directURL: URL { url(path: "/runtime/v1/ws", scheme: base.scheme == "https" ? "wss" : "ws") }

    public func requestURL(id: String) -> URL {
        url(path: "/requests/\(id)")
    }

    func attachmentURL(id: String) -> URL { url(path: "/runtime/v1/attachments/\(id)") }

    public func historyURL(sessionID: String, branchID: String? = nil, limit: Int? = nil) -> URL {
        let branch = branchID.map { [URLQueryItem(name: "branch_id", value: $0)] } ?? []
        let length = limit.map { [URLQueryItem(name: "limit", value: String($0))] } ?? []
        return url(path: "/history", query: [URLQueryItem(name: "session_id", value: sessionID)] + branch + length)
    }

    public func socketURL(sessionID: String?) -> URL {
        let query = sessionID.map { [URLQueryItem(name: "session_id", value: $0)] } ?? []
        return url(path: "/chat/ws", query: query, scheme: base.scheme == "https" ? "wss" : "ws")
    }

    private func url(path: String, query: [URLQueryItem] = [], scheme: String? = nil) -> URL {
        var parts = base
        parts.path += path
        parts.queryItems = query.isEmpty ? nil : query
        // The server would read a plus sign as a space.
        parts.percentEncodedQuery = parts.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        if let scheme { parts.scheme = scheme }
        // The init validated scheme and host, so this always builds.
        return parts.url!
    }
}
