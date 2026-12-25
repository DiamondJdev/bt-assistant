import Foundation

/// Lets a turn on this Mac write a skill, or ask to delete one, for the owner to review. Firefly keeps the question, and
/// nothing happens until it's accepted.
@MainActor
struct SkillDrafting: ToolModule {
    /// The same tool as `draft_skill` in `bt/tools/builtin.py`.
    static let name = "draft_skill"
    /// Likewise, `propose_skill_deletion`. Firefly's commands have the same names.
    static let deletion = "propose_skill_deletion"

    let id = "skills"
    let snapshot: String? = nil
    let tools = [ToolDefinition(
        name: name,
        description: "Write a skill for the Pilot to review: instructions BT can open later. Use it when they ask for one, or ask to change a draft. "
            + "It does nothing until they accept it. A name that exists already proposes a new version, so give it in full again.",
        parameters: [
            "type": "object",
            "properties": [
                "name": ["type": "string", "description": "Lowercase words joined by hyphens, for example lab-report."],
                "description": ["type": "string", "description": "What it does and when to use it. Skills are chosen by this."],
                "body": ["type": "string", "description": "The instructions in full, as Markdown."],
            ],
            "required": ["name", "description", "body"],
        ]
    ), ToolDefinition(
        name: deletion,
        description: "Ask the Pilot to delete one of their skills, when they want one gone. It goes to their Inbox, and the skill "
            + "stays until they accept there. Built-in skills can't be deleted.",
        parameters: [
            "type": "object",
            "properties": ["name": ["type": "string", "description": "The skill's exact name."]],
            "required": ["name"],
        ]
    )]
    /// Sends the tool's words to Firefly, and returns what to tell the model.
    let propose: @MainActor (_ tool: String, _ words: [String: String]) async throws -> String

    func call(_ name: String, arguments: Data) async throws -> String {
        let words = try Self.words(for: name, in: arguments)
        do {
            return try await propose(name, words)
        } catch {
            throw ToolError.failed(error.localizedDescription)
        }
    }

    private static func words(for tool: String, in arguments: Data) throws -> [String: String] {
        struct Draft: Decodable { let name: String, description: String, body: String }
        struct Deletion: Decodable { let name: String }
        if tool == deletion {
            guard let asked = try? JSONDecoder().decode(Deletion.self, from: arguments) else { throw ToolError.badArguments("name must be text.") }
            return ["name": asked.name]
        }
        guard let asked = try? JSONDecoder().decode(Draft.self, from: arguments) else {
            throw ToolError.badArguments("name, description and body must be text.")
        }
        return ["name": asked.name, "description": asked.description, "body": asked.body]
    }
}
