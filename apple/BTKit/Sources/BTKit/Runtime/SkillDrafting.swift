import Foundation

/// Lets a turn on this Mac write a skill for the owner to review. Firefly keeps the draft, and it does nothing until it's accepted.
@MainActor
struct SkillDrafting: ToolModule {
    /// The same tool as `draft_skill` in `bt/tools/builtin.py`.
    static let name = "draft_skill"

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
    )]
    /// Returns what to tell the model.
    let draft: @MainActor (_ words: [String: String]) async throws -> String

    func call(_ name: String, arguments: Data) async throws -> String {
        struct Arguments: Decodable { let name: String, description: String, body: String }
        let asked: Arguments
        do { asked = try JSONDecoder().decode(Arguments.self, from: arguments) } catch { throw ToolError.badArguments("name, description and body must be text.") }
        do {
            return try await draft(["name": asked.name, "description": asked.description, "body": asked.body])
        } catch {
            throw ToolError.failed(error.localizedDescription)
        }
    }
}
