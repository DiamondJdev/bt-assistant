import Foundation

public protocol DirectSocket: AnyObject, Sendable {
    func send(_ text: String) async throws
    func receive() async throws -> Data
    func close()
}

final class URLSessionDirectSocket: DirectSocket {
    private let task: URLSessionWebSocketTask

    init(url: URL) {
        task = URLSession.shared.webSocketTask(with: url)
        task.maximumMessageSize = 8 * 1024 * 1024  // a ticket carries history
        task.resume()
    }

    func send(_ text: String) async throws { try await task.send(.string(text)) }

    func receive() async throws -> Data {
        switch try await task.receive() {
        case .string(let text): Data(text.utf8)
        case .data(let data): data
        @unknown default: Data()
        }
    }

    func close() { task.cancel(with: .normalClosure, reason: nil) }
}

/// One connection to Firefly's `/runtime/v1/ws`. Replies carry no question's id, only its order, so one
/// request is open at a time, and a reply that doesn't come ends the connection. Live changes answer nothing.
@MainActor
final class DirectChannel {
    /// The connection went before the answer came. Firefly may or may not have acted on the request.
    struct Lost: Error {}

    private let makeSocket: (URL) -> any DirectSocket
    private let timeout: Duration
    private var socket: (any DirectSocket)?
    private var waiting: CheckedContinuation<DirectReply, any Error>?
    private var last: Task<DirectReply, any Error>?
    private var closed: [CheckedContinuation<Void, Never>] = []
    /// True once Firefly has answered `hello`.
    private(set) var isReady = false
    /// What it sent with that answer. Nil from an older server.
    private(set) var claudeModels: JSONValue?
    /// Every page of changes, asked for or live, in the order Firefly sent them.
    var onChanges: ((ChangePage) -> Void)?

    init(timeout: Duration = .seconds(15), makeSocket: @escaping (URL) -> any DirectSocket) {
        self.timeout = timeout
        self.makeSocket = makeSocket
    }

    func connect(to url: URL, profileID: String) async throws {
        close()
        let socket = makeSocket(url)
        self.socket = socket
        Task {
            while let data = try? await socket.receive(), self.socket === socket {
                guard let reply = try? JSONDecoder().decode(DirectReply.self, from: data) else { break }
                if case .changes(let page) = reply {
                    // Here, not where the answer is awaited: a live page right behind it would get there first.
                    onChanges?(page)
                    if page.live { continue }
                }
                guard let waiting else { break }
                self.waiting = nil
                waiting.resume(returning: reply)
            }
            drop(socket)
        }
        switch try await exchange(.hello(profileID: profileID), on: socket) {
        // The connection may have gone since the answer came.
        case .ready(profileID, let models) where self.socket === socket:
            claudeModels = models
            isReady = true
        case .error(let refusal):
            drop(socket)
            throw refusal
        default:
            drop(socket)
            throw Lost()
        }
    }

    /// Throws `DirectRefusal` when Firefly says no and `Lost` when it may not have heard.
    func request(_ request: DirectRequest) async throws -> DirectReply {
        guard isReady, let socket else { throw Lost() }
        let before = last
        let asking = Task {
            _ = await before?.result
            return try await exchange(request, on: socket)
        }
        last = asking
        let reply = try await asking.value
        if case .error(let refusal) = reply { throw refusal }
        return reply
    }

    func close() {
        if let socket { drop(socket) }
    }

    /// Returns when the current connection has ended.
    func untilClosed() async {
        guard socket != nil else { return }
        await withCheckedContinuation { closed.append($0) }
    }

    private func exchange(_ request: DirectRequest, on socket: any DirectSocket) async throws -> DirectReply {
        guard self.socket === socket else { throw Lost() }
        let text = String(decoding: try JSONEncoder().encode(request.json), as: UTF8.self)
        let limit = Task {
            try await Task.sleep(for: timeout)
            drop(socket)
        }
        defer { limit.cancel() }
        return try await withCheckedThrowingContinuation { continuation in
            waiting = continuation
            Task {
                do { try await socket.send(text) } catch { drop(socket) }
            }
        }
    }

    private func drop(_ socket: any DirectSocket) {
        guard self.socket === socket else { return }
        self.socket = nil
        isReady = false
        last = nil
        socket.close()
        waiting?.resume(throwing: Lost())
        waiting = nil
        for continuation in closed { continuation.resume() }
        closed = []
    }
}
