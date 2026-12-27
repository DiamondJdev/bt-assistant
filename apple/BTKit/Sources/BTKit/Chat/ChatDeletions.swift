import Foundation
import Observation

/// A chat the owner deleted. The request keeps its id until Firefly answers, so it happens once.
struct ChatDeletion: Codable, Equatable, Sendable {
    let requestID: String
    let sessionID: String
    /// The server that has it. No other one is asked.
    let server: URL
    let label: String
}

/// Chats deleted on this Mac, kept on disk until Firefly has deleted them too.
@MainActor
@Observable
final class ChatDeletions {
    @ObservationIgnored private let file: URL
    private(set) var waiting: [ChatDeletion]
    /// Firefly has deleted these, but a list it sent before that may still come.
    private var done: Set<String> = []
    /// Why the last one is still there.
    private(set) var problem: String?
    @ObservationIgnored fileprivate var isSending = false

    init(root: URL) {
        file = PrivateFile.directFolder(root).appendingPathComponent("deletions.json")
        // If it can't be read, the chats show up again and can be deleted again.
        waiting = (try? JSONDecoder().decode([ChatDeletion].self, from: Data(contentsOf: file))) ?? []
    }

    func hides(_ sessionID: String) -> Bool { done.contains(sessionID) || waiting.contains { $0.sessionID == sessionID } }

    /// Saved before anything is hidden or sent. False when that failed.
    func add(_ chat: ChatSessionSummary, on server: URL) -> Bool {
        guard !hides(chat.id) else { return true }
        let new = ChatDeletion(requestID: UUID().uuidString.lowercased(), sessionID: chat.id, server: server, label: chat.label)
        do {
            try save(waiting + [new])
            problem = nil
            return true
        } catch {
            refuse(new, because: "BT couldn't save that on this Mac: \(error.localizedDescription)")
            return false
        }
    }

    func finish(_ deletion: ChatDeletion) {
        done.insert(deletion.sessionID)
        remove(deletion)
    }

    /// Brings the chat back and says why.
    func refuse(_ deletion: ChatDeletion, because reason: String) {
        remove(deletion)
        problem = "“\(deletion.label.isEmpty ? "Untitled" : deletion.label)” wasn't deleted. \(reason)"
    }

    func dismissProblem() { problem = nil }

    private func remove(_ deletion: ChatDeletion) {
        let left = waiting.filter { $0 != deletion }
        guard left != waiting else { return }
        // If the file can't be written, the next launch asks again and gets the same answer.
        do { try save(left) } catch { waiting = left }
    }

    private func save(_ new: [ChatDeletion]) throws {
        try PrivateFile.write(JSONEncoder().encode(new), to: file)
        waiting = new
    }
}

extension ChatModel {
    /// The newest conversations, without those deleted here.
    public var sessions: [ChatSessionSummary] { listed.filter { !isDeleted($0.id) } }

    func isDeleted(_ sessionID: String) -> Bool { direct?.deletions.hides(sessionID) == true }

    /// Deletes a chat here at once, and on Firefly now or as soon as it's back. Its reply is stopped first.
    func delete(_ chat: ChatSessionSummary) async {
        guard let direct, let server = direct.server, direct.deletions.add(chat, on: server) else { return }
        if selectedSessionID == chat.id { startNewConversation() }
        if runningSession == chat.id { await stop() }
        await sendDeletions()
    }

    /// After anything a deletion may have waited for.
    func deleteWaiting() {
        guard direct?.deletions.waiting.isEmpty == false else { return }
        Task { await sendDeletions() }
    }

    private func sendDeletions() async {
        guard let direct, !direct.deletions.isSending else { return }
        direct.deletions.isSending = true
        defer { direct.deletions.isSending = false }
        while let next = direct.deletions.waiting.first(where: { deletion in
            // What still runs here ends first, and then this is called again.
            deletion.server == direct.server && deletion.sessionID != runningSession && deletion.sessionID != compacting?.sessionID
        }) {
            // A reply left over from before is saved first, or it would have no conversation to go to.
            do { try await direct.reconnect() } catch {
                guard case .blocked? = error as? DirectTurnCoordinator.Failure, direct.isConnected else { return }
            }
            guard next.server == direct.server else { continue }
            do {
                _ = try await direct.request(.command(requestID: next.requestID, name: "delete_conversation", args: ["session_id": .string(next.sessionID)]))
                finish(next, on: direct)
            } catch let refusal as DirectRefusal {
                if refusal.code == "not_found" { finish(next, on: direct) } else { direct.deletions.refuse(next, because: refusal.message) }
            } catch {
                return  // The next connection asks again.
            }
        }
    }

    private func finish(_ deletion: ChatDeletion, on direct: DirectTurnCoordinator) {
        direct.deletions.finish(deletion)
        permissions.forget(deletion.sessionID)
        pastActivity = pastActivity.filter { $0.value.sessionID != deletion.sessionID }
        contexts = contexts.removing(session: deletion.sessionID)
        contexts.save(defaults)
    }
}
