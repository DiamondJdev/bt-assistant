import Foundation

/// The one turn Firefly hasn't acknowledged yet. Each part is saved before the step it describes, so after
/// a crash the record says how far the turn can have got.
struct PendingTurn: Codable, Equatable, Sendable {
    struct Reserved: Codable, Equatable, Sendable { let turnID: String, sessionID: String, revision: Int }
    struct Result: Codable, Equatable, Sendable { let status: String, text: String, nativeRef: String? }

    let requestID: String
    /// The server that knows this turn. No other one is ever asked about it.
    let hub: String
    let profileID: String
    let sessionID: String
    let revision: Int
    let choice: ModelChoice
    let text: String
    /// Saved before the model starts: from here on, no recovery may start it again.
    var reserved: Reserved?
    /// Saved before it's sent, and only ever sent as it is here.
    var result: Result?
}

/// This install's name on Firefly and its unacknowledged turn: two private files in the profile's own folder.
struct PendingTurnStore: Sendable {
    private let folder: URL
    private var recordURL: URL { folder.appendingPathComponent("pending-turn.json") }
    private var profileURL: URL { folder.appendingPathComponent("profile-id") }

    init(root: URL) {
        folder = root.appendingPathComponent("direct", isDirectory: true)
    }

    /// Made once. Firefly keeps apart the turns of every install, so a copy of the app must not share it.
    func profileID(prefix: String) throws -> String {
        if FileManager.default.fileExists(atPath: profileURL.path) {
            return try String(contentsOf: profileURL, encoding: .utf8)
        }
        let made = "\(prefix)-\(UUID().uuidString.lowercased())"
        try write(Data(made.utf8), to: profileURL)
        return made
    }

    /// Nil when nothing is waiting. Throws when something is but can't be read.
    func load() throws -> PendingTurn? {
        guard FileManager.default.fileExists(atPath: recordURL.path) else { return nil }
        return try JSONDecoder().decode(PendingTurn.self, from: Data(contentsOf: recordURL))
    }

    func save(_ turn: PendingTurn) throws {
        try write(JSONEncoder().encode(turn), to: recordURL)
    }

    func clear() throws {
        guard FileManager.default.fileExists(atPath: recordURL.path) else { return }
        try FileManager.default.removeItem(at: recordURL)
    }

    private func write(_ data: Data, to url: URL) throws {
        // The folder is private first, so the file is never readable by others, not even while it's written.
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try data.write(to: url, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}
