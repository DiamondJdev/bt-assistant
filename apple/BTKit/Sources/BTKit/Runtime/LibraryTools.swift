import Foundation

/// Lets a turn on this Mac use the memories and skills on Firefly. The same tools as in `bt/tools/builtin.py`.
@MainActor
struct LibraryTools: ToolModule {
    static let reads: Set<String> = ["memory_search", "memory_read", "load_skill"]
    static let save = "memory_write"

    let id = "library"
    let snapshot: String? = nil
    let tools = [
        ToolDefinition(
            name: "memory_search",
            description: "Search stored memories about the Pilot and the system. Returns each match with its full text, so answer from the result directly.",
            parameters: [
                "type": "object",
                "properties": ["query": ["type": "string", "description": "Words to look for."]],
                "required": ["query"],
            ]
        ),
        ToolDefinition(
            name: "memory_read",
            description: "Read one stored memory in full, by the name memory_search reported.",
            parameters: [
                "type": "object",
                "properties": ["name": ["type": "string", "description": "The memory's name."]],
                "required": ["name"],
            ]
        ),
        ToolDefinition(
            name: "load_skill",
            description: "Open a skill and read its instructions in full. Call this before working through a task a skill covers. Without a name it lists every skill.",
            parameters: [
                "type": "object",
                "properties": [
                    "name": ["type": "string", "description": "The skill name as listed."],
                    "file": ["type": "string", "description": "One of the skill's own text files, by the path its instructions give."],
                ],
            ]
        ),
        ToolDefinition(
            name: save,
            description: "Record a durable fact about the Pilot or the system so it survives this conversation. Writing to an existing name replaces it, "
                + "so use the same name to correct a fact rather than inventing a new one.",
            parameters: [
                "type": "object",
                "properties": [
                    "name": ["type": "string", "description": "Short identifier in kebab case, for example operator-callsign."],
                    "description": ["type": "string", "description": "One sentence stating the fact. This is what search returns."],
                    "body": ["type": "string", "description": "The fact in full, with any context worth keeping."],
                    "type": [
                        "type": "string", "enum": ["user", "feedback", "project", "reference"],
                        "description": "user for who the Pilot is, feedback for how they want you to work, project for ongoing work, reference for pointers to external resources.",
                    ],
                ],
                "required": ["name", "description", "body"],
            ]
        ),
    ]
    /// Has Firefly run one of `reads`, and returns what it said.
    let read: @MainActor (_ tool: String, _ arguments: [String: JSONValue]) async throws -> String
    /// Saves a memory, and returns the name it got.
    let save: @MainActor (_ words: [String: JSONValue]) async throws -> String

    func call(_ name: String, arguments: Data) async throws -> String {
        guard let asked = try? JSONDecoder().decode([String: JSONValue].self, from: arguments) else {
            throw ToolError.badArguments("expected a JSON object.")
        }
        do {
            return name == Self.save ? "Saved as \(try await save(asked))." : try await read(name, asked)
        } catch {
            throw ToolError.fromFirefly(error)
        }
    }
}

extension ToolError {
    /// What the model hears when Firefly refused a call or couldn't be asked.
    static func fromFirefly(_ error: any Error) -> ToolError {
        switch error {
        case let refusal as DirectRefusal: .failed(refusal.message)
        case is DirectChannel.Lost: .failed("BT's server isn't answering.")
        default: .failed(error.localizedDescription)
        }
    }
}
