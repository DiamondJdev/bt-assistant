import Foundation

/// A turn Firefly hasn't acknowledged yet. Each part is saved before the step it describes, so after
/// a crash the record says how far the turn can have got.
struct PendingTurn: Codable, Equatable, Sendable {
    struct Reserved: Codable, Equatable, Sendable { let turnID: String, sessionID: String, revision: Int }
    struct Result: Codable, Equatable, Sendable {
        let status: String, text: String, nativeRef: String?
        /// Nil when there were none, and in a record saved before steps.
        var steps: [SavedStep]?
    }

    let requestID: String
    /// The server that knows this turn. No other one is ever asked about it.
    let hub: String
    let profileID: String
    let sessionID: String
    var branchID = DirectRequest.mainBranch
    /// Set when the message starts a branch of `branchID` instead of adding to it.
    var fork: DirectFork?
    let revision: Int
    let choice: ModelChoice
    let text: String
    var files: [ChatFile] = []
    /// Saved before the model starts: from here on, no recovery may start it again.
    var reserved: Reserved?
    /// Saved before it's sent, and only ever sent as it is here.
    var result: Result?
}

extension PendingTurn {
    init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        self.init(
            requestID: try values.decode(String.self, forKey: .requestID), hub: try values.decode(String.self, forKey: .hub),
            profileID: try values.decode(String.self, forKey: .profileID), sessionID: try values.decode(String.self, forKey: .sessionID),
            // Missing from a record saved before branches.
            branchID: try values.decodeIfPresent(String.self, forKey: .branchID) ?? DirectRequest.mainBranch,
            fork: try values.decodeIfPresent(DirectFork.self, forKey: .fork),
            revision: try values.decode(Int.self, forKey: .revision), choice: try values.decode(ModelChoice.self, forKey: .choice),
            text: try values.decode(String.self, forKey: .text),
            // Missing from a record saved before attachments.
            files: try values.decodeIfPresent([ChatFile].self, forKey: .files) ?? [],
            reserved: try values.decodeIfPresent(Reserved.self, forKey: .reserved),
            result: try values.decodeIfPresent(Result.self, forKey: .result)
        )
    }
}

/// Files only this account can read, in the profile's `direct` folder.
enum PrivateFile {
    static func directFolder(_ root: URL) -> URL { root.appendingPathComponent("direct", isDirectory: true) }

    static func write(_ data: Data, to url: URL) throws {
        // The folder is private first, so the file is never readable by others, not even while it's written.
        try FileManager.default.createDirectory(
            at: url.deletingLastPathComponent(), withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700]
        )
        try data.write(to: url, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}

/// This install's name on Firefly and its unacknowledged turns: private files in the profile's own folder.
struct PendingTurnStore: Sendable {
    /// A record that can't be read still has its name.
    struct Left { let requestID: String, record: PendingTurn? }

    private let folder: URL
    /// Before several chats could answer at once, there was one record.
    private var oldURL: URL { folder.appendingPathComponent("pending-turn.json") }
    private var turnsURL: URL { folder.appendingPathComponent("turns", isDirectory: true) }
    private var profileURL: URL { folder.appendingPathComponent("profile-id") }

    init(root: URL) {
        folder = PrivateFile.directFolder(root)
    }

    /// Made once. Firefly keeps apart the turns of every install, so a copy of the app must not share it.
    func profileID(prefix: String) throws -> String {
        if FileManager.default.fileExists(atPath: profileURL.path) {
            return try String(contentsOf: profileURL, encoding: .utf8)
        }
        let made = "\(prefix)-\(UUID().uuidString.lowercased())"
        try PrivateFile.write(Data(made.utf8), to: profileURL)
        return made
    }

    /// Every turn that is waiting. Throws only when the folder itself can't be read.
    func load() throws -> [Left] {
        try moveOld()
        guard FileManager.default.fileExists(atPath: turnsURL.path) else { return [] }
        return try FileManager.default.contentsOfDirectory(at: turnsURL, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "json" }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
            .map { Left(requestID: $0.deletingPathExtension().lastPathComponent, record: read($0)) }
    }

    func save(_ turn: PendingTurn) throws {
        try PrivateFile.write(JSONEncoder().encode(turn), to: url(turn.requestID))
    }

    func clear(_ requestID: String) throws {
        let url = url(requestID)
        guard FileManager.default.fileExists(atPath: url.path) else { return }
        try FileManager.default.removeItem(at: url)
    }

    private func url(_ requestID: String) -> URL { turnsURL.appendingPathComponent("\(requestID).json") }
    private func read(_ url: URL) -> PendingTurn? { try? JSONDecoder().decode(PendingTurn.self, from: Data(contentsOf: url)) }

    /// One rename, so a crash leaves the record in one place or the other.
    private func moveOld() throws {
        guard FileManager.default.fileExists(atPath: oldURL.path) else { return }
        try FileManager.default.createDirectory(at: turnsURL, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try FileManager.default.moveItem(at: oldURL, to: url(read(oldURL)?.requestID ?? "pending-turn"))
    }
}
