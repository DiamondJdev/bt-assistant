import Foundation

/// A chat's name: what the owner just typed, what Firefly last said, or its first words from the list.
extension ChatModel {
    /// The most Firefly takes, counted as it counts.
    private static let longestName = 80

    /// The chat with its newest name, which may be newer than the list or the search it came from.
    func named(_ chat: ChatSessionSummary) -> ChatSessionSummary {
        let told = direct?.changes.cache.chatTitle(of: chat.id)
        // The owner's name shows until Firefly says anything newer, which is usually the same name.
        let mine = renames[chat.id].flatMap { $0.after == told?.revision ? $0.title : nil }
        guard let title = mine ?? told?.title, title != chat.label else { return chat }
        var named = chat
        named.label = title
        return named
    }

    /// What a view does with a new name. Nil where turns run on the server, which has no such command for it.
    func renaming(_ chat: ChatSessionSummary) -> ((String) -> Void)? {
        direct == nil ? nil : { name in Task { await self.rename(chat, to: name) } }
    }

    /// Names a chat, here at once and then on Firefly. An empty name keeps the old one.
    func rename(_ chat: ChatSessionSummary, to name: String) async {
        let label = named(chat).label, old = label.isEmpty ? "Untitled" : label
        var title = name.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        while title.unicodeScalars.count > Self.longestName || title.last == " " { title.removeLast() }
        guard let direct, !title.isEmpty, title != old else { return }
        let id = UUID()
        renames[chat.id] = (id, title, direct.changes.cache.chatTitle(of: chat.id)?.revision)
        renameProblem = nil
        do {
            _ = try await direct.command("rename_conversation", ["session_id": .string(chat.id), "title": .string(title)])
        } catch {
            // A newer name typed meanwhile isn't this one's to undo.
            guard renames[chat.id]?.id == id else { return }
            renames[chat.id] = nil
            renameProblem = (chat.id, "“\(old)” wasn't renamed. \(error.localizedDescription)")
        }
    }
}
