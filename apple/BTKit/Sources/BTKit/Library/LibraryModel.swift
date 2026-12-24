import Foundation
import Observation

/// What BT remembers and which skills it has (`GET /library`).
public struct ServerLibrary: Decodable, Equatable, Sendable {
    struct Memory: Decodable, Identifiable, Equatable, Sendable {
        let id: String
        let name: String
        let description: String
        let type: String
        let body: String
        /// ISO 8601, UTC. Empty for a file written by hand.
        let updated: String
        let revision: String

        var updatedAt: Date? { try? Date(updated, strategy: .iso8601) }
    }

    struct Skill: Decodable, Equatable, Sendable {
        let name: String
        let description: String
        let imported: Bool
        let hasScripts: Bool
    }

    /// A folder BT couldn't use as a skill.
    struct SkillProblem: Decodable, Equatable, Sendable { let folder: String, reason: String }

    let memories: [Memory]
    let skills: [Skill]
    let skillProblems: [SkillProblem]
    let skillsFolder: String
}

/// Memories and skills as BT's server has them, and the owner's changes to memories.
@MainActor
@Observable
final class LibraryModel {
    private(set) var library = SourceState<ServerLibrary>.loading
    private(set) var isChanging = false
    private let direct: DirectTurnCoordinator?
    private let read: () async throws -> ServerLibrary
    /// The newest read, so an older one that lands late is dropped.
    @ObservationIgnored private var lastRead = 0

    init(direct: DirectTurnCoordinator?, read: @escaping () async throws -> ServerLibrary) {
        self.direct = direct
        self.read = read
    }

    var canChange: Bool { direct != nil && !isChanging }

    func load() async {
        lastRead += 1
        let mine = lastRead
        do {
            let found = try await read()
            if mine == lastRead { library = .available(found) }
        } catch {
            guard mine == lastRead, !Task.isCancelled else { return }
            library = library.value.map(SourceState.stale) ?? .unavailable("BT's server isn't answering, so this can't be shown.")
        }
    }

    /// Both return why nothing changed, or nil. The revision is the one on screen, so a memory that changed since is kept.
    func correct(_ memory: ServerLibrary.Memory, description: String, body: String) async -> String? {
        await change("correct_memory", memory, ["description": .string(description), "body": .string(body)])
    }

    func delete(_ memory: ServerLibrary.Memory) async -> String? {
        await change("delete_memory", memory, [:])
    }

    /// What a memory says now, when that isn't what `seen` says. A save then has to name this one's revision.
    func newer(than seen: ServerLibrary.Memory) -> ServerLibrary.Memory? {
        library.value?.memories.first { $0.id == seen.id && $0.revision != seen.revision }
    }

    private func change(_ command: String, _ memory: ServerLibrary.Memory, _ words: [String: JSONValue]) async -> String? {
        guard let direct, !isChanging else { return "BT can't change memories right now." }
        isChanging = true
        defer { isChanging = false }
        var problem: String?
        do {
            _ = try await direct.command(command, words.merging(["memory_id": .string(memory.id), "revision": .string(memory.revision)]) { $1 })
        } catch {
            problem = error.localizedDescription
        }
        await load()
        return problem
    }

    /// Newest first; those without a date last.
    static func shown(_ memories: [ServerLibrary.Memory], matching query: String) -> [ServerLibrary.Memory] {
        let query = query.trimmingCharacters(in: .whitespaces)
        return memories
            .filter { memory in query.isEmpty || [memory.name, memory.description, memory.body].contains { $0.localizedCaseInsensitiveContains(query) } }
            .sorted { ($0.updated, $1.name) > ($1.updated, $0.name) }
    }
}
