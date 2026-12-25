import Foundation

/// A non-2xx answer from the BT server, with its `detail` when it sent one.
public struct ChatServerError: LocalizedError, Equatable {
    public let status: Int
    public let message: String

    public init(status: Int, body: Data) {
        self.status = status
        // /sessions and /history send FastAPI's {"detail": "..."}.
        let json = try? JSONSerialization.jsonObject(with: body) as? [String: Any]
        message = json?["detail"] as? String ?? "BT server error (\(status))."
    }

    public var errorDescription: String? { message }
}

public protocol ChatAPI: Sendable {
    /// The newest `limit` conversations, or the newest that mention `query`.
    func sessions(matching query: String, limit: Int) async throws -> [ChatSessionSummary]
    /// The last `limit` turns. Without a branch, on the one the last message went to.
    func history(sessionID: String, branchID: String?, limit: Int) async throws -> [ChatTurn]
    func memories() async throws -> [ServerMemory]
    /// Memories in full, and skills, for Settings.
    func library() async throws -> ServerLibrary
    func requests() async throws -> [ServerRequest]
    func answer(requestID: String, decision: String, feedback: String?) async throws
    /// Both subscriptions' readiness, for the composer switch.
    func providers() async throws -> [ProviderStatus]
}

extension ChatAPI {
    public func providers() async throws -> [ProviderStatus] { [] }
    public func library() async throws -> ServerLibrary { throw URLError(.unsupportedURL) }
}

/// Provider status and the Codex device-code sign-in, for the settings window.
public protocol CodexSignInAPI: Sendable {
    func providers() async throws -> [ProviderStatus]
    /// `refresh` asks for a new check, not the last one's answer.
    func providers(refresh: Bool) async throws -> [ProviderStatus]
    func startCodexLogin() async throws -> CodexLogin
    func codexLogin() async throws -> CodexLogin
    func cancelCodexLogin() async throws -> CodexLogin
}

extension CodexSignInAPI {
    public func providers(refresh: Bool) async throws -> [ProviderStatus] { try await providers() }
}

public struct URLSessionChatAPI: ChatAPI, CodexSignInAPI {
    private let endpoints: ChatEndpoints

    public init(endpoints: ChatEndpoints) {
        self.endpoints = endpoints
    }

    public func sessions(matching query: String, limit: Int) async throws -> [ChatSessionSummary] {
        try await get(endpoints.sessionsURL(matching: query, limit: limit))
    }

    public func history(sessionID: String, branchID: String?, limit: Int) async throws -> [ChatTurn] {
        try await get(endpoints.historyURL(sessionID: sessionID, branchID: branchID, limit: limit))
    }

    public func memories() async throws -> [ServerMemory] {
        try await get(endpoints.memoriesURL)
    }

    public func library() async throws -> ServerLibrary {
        try await get(endpoints.libraryURL)
    }

    public func requests() async throws -> [ServerRequest] {
        try await get(endpoints.requestsURL)
    }

    /// For a client with no open socket; the socket's `decision` frame does the same.
    public func answer(requestID: String, decision: String, feedback: String?) async throws {
        var request = URLRequest(url: endpoints.requestURL(id: requestID))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body = ["decision": decision]
        if let feedback { body["feedback"] = feedback }
        request.httpBody = try JSONEncoder().encode(body)
        let (data, response) = try await URLSession.shared.data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else { throw ChatServerError(status: status, body: data) }
    }

    public func providers() async throws -> [ProviderStatus] {
        try await get(endpoints.providersURL)
    }

    public func providers(refresh: Bool) async throws -> [ProviderStatus] {
        try await get(endpoints.providersURL(refresh: refresh))
    }

    public func startCodexLogin() async throws -> CodexLogin {
        try await send(endpoints.codexLoginURL, method: "POST")
    }

    public func codexLogin() async throws -> CodexLogin {
        // Polled every 2 seconds, so a request stuck on a dropped connection must not hold up the next one.
        try await send(endpoints.codexLoginURL, method: "GET", timeout: 10)
    }

    public func cancelCodexLogin() async throws -> CodexLogin {
        try await send(endpoints.codexLoginURL, method: "DELETE")
    }

    private func get<T: Decodable>(_ url: URL) async throws -> T {
        try await send(url, method: "GET")
    }

    private func send<T: Decodable>(_ url: URL, method: String, timeout: TimeInterval = 60) async throws -> T {
        var request = URLRequest(url: url, timeoutInterval: timeout)
        request.httpMethod = method
        let (data, response) = try await URLSession.shared.data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else { throw ChatServerError(status: status, body: data) }
        return try ChatJSON.decoder.decode(T.self, from: data)
    }
}

public protocol ChatSocket: AnyObject, Sendable {
    func send(_ frame: ClientFrame) async throws
    func receive() async throws -> ServerFrame
    func close()
}

public final class URLSessionChatSocket: ChatSocket {
    private let task: URLSessionWebSocketTask

    public init(url: URL) {
        task = URLSession.shared.webSocketTask(with: url)
        task.resume()
    }

    public func send(_ frame: ClientFrame) async throws {
        let data = try JSONEncoder().encode(frame)
        try await task.send(.string(String(decoding: data, as: UTF8.self)))
    }

    public func receive() async throws -> ServerFrame {
        let data: Data
        switch try await task.receive() {
        case .string(let text): data = Data(text.utf8)
        case .data(let bytes): data = bytes
        @unknown default: return .unknown
        }
        return try BTPerformance.measure(.decode) { try ChatJSON.decoder.decode(ServerFrame.self, from: data) }
    }

    public func close() {
        task.cancel(with: .normalClosure, reason: nil)
    }
}
