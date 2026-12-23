import Foundation

/// Lets a turn on this Mac read more of its conversation than it was given. The server returns only the turn's own branch.
@MainActor
struct ConversationReader: ToolModule {
    /// The runtime's handoff note names this tool, so it's the same in `bt/llm/handoff.py`.
    static let name = "bt_conversation_read"

    let id = "conversation"
    let snapshot: String? = nil
    let tools = [ToolDefinition(
        name: name,
        description: "Read earlier messages of this conversation from BT's transcript, by position counted from the first message.",
        parameters: [
            "type": "object",
            "properties": [
                "at": ["type": "integer", "minimum": 1, "description": "Position of the newest message to read; 1 is the first."],
                "count": ["type": "integer", "minimum": 1, "maximum": 50, "description": "How many messages to read."],
                "text_offset": ["type": "integer", "minimum": 0, "description": "Where to continue a long message (count=1 only)."],
            ],
            "required": ["at", "count"],
        ]
    )]
    let read: @MainActor (_ at: Int, _ count: Int, _ textOffset: Int) async throws -> String

    func call(_ name: String, arguments: Data) async throws -> String {
        struct Arguments: Decodable { let at: Int, count: Int, text_offset: Int? }
        let asked: Arguments
        do { asked = try JSONDecoder().decode(Arguments.self, from: arguments) } catch { throw ToolError.badArguments("at and count must be whole numbers.") }
        do {
            return try await read(asked.at, asked.count, asked.text_offset ?? 0)
        } catch let refusal as DirectRefusal {
            throw ToolError.failed(refusal.message)
        } catch {
            throw ToolError.failed("BT's server isn't answering.")
        }
    }
}
