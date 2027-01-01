import Foundation

/// Lets a turn on this Mac draft, list and set what BT does by itself. The same three tools as in `bt/tools/schedules.py`.
@MainActor
struct ScheduleTools: ToolModule {
    /// Firefly's commands have the same names as `draft` and `set`.
    static let draft = "draft_schedule", list = "list_schedules", set = "set_schedule"

    let id = "schedules"
    let snapshot: String? = nil
    let tools = [
        ToolDefinition(
            name: draft,
            description: "Write a schedule for the Pilot to review: something you do by yourself at set times, such as looking at something and "
                + "texting them only when it matters. It goes to their Inbox, and nothing runs until they accept it. A name that exists "
                + "already proposes a change to that schedule, so give it in full again. The old version runs until the change is accepted. "
                + "Give either at or every_minutes.",
            parameters: [
                "type": "object",
                "properties": [
                    "name": ["type": "string", "description": "A short name the Pilot will know it by, for example Morning mail."],
                    "instruction": [
                        "type": "string",
                        "description": .string("What to do each time, in full. Each run sees only this and the last messages in Inbox, and can use only BT's tools on "
                            + "its server: environment_report (free disk and memory, uptime), memories and skills. It can't run commands, read files "
                            + "or use the web."),
                    ],
                    "posts_when": ["type": "string", "description": "What is worth a message in Inbox, for example: always, or only if a bill is due this week."],
                    "at": ["type": "string", "description": "The time of day, as HH:MM on a 24-hour clock."],
                    "days": ["type": "string", "description": "With at: every day, weekdays, weekends, or names such as mon, wed, fri. Every day if left out."],
                    "every_minutes": ["type": "integer", "description": "Instead of at: minutes between runs, 15 or more."],
                    "time_zone": ["type": "string", "description": "With at: a name such as America/Chicago. The Pilot's own if left out."],
                ],
                "required": ["name", "instruction", "posts_when"],
            ]
        ),
        ToolDefinition(
            name: list,
            description: "List what you do by yourself: each schedule's name, when it runs next, what it does, when it posts, and how its last run ended."
        ),
        ToolDefinition(
            name: set,
            description: "Turn one of the schedules on, pause it or delete it, when the Pilot asks for that. A run that is already going isn't stopped.",
            parameters: [
                "type": "object",
                "properties": [
                    "name": ["type": "string", "description": "The schedule's name, as list_schedules gives it."],
                    "state": ["type": "string", "enum": ["on", "paused", "deleted"], "description": "What it should be. Deleting can't be undone."],
                ],
                "required": ["name", "state"],
            ]
        ),
    ]
    /// Firefly's list, as text for the model.
    let list: @MainActor () async throws -> String
    /// Sends a draft or a change to Firefly, and returns what to tell the model.
    let change: @MainActor (_ tool: String, _ words: [String: JSONValue]) async throws -> String

    func call(_ name: String, arguments: Data) async throws -> String {
        guard let asked = try? JSONDecoder().decode([String: JSONValue].self, from: arguments) else {
            throw ToolError.badArguments("expected a JSON object.")
        }
        do {
            return switch name {
            case Self.list: try await list()
            case Self.draft: try await change(name, Self.zoned(asked))
            default: try await change(name, asked)
            }
        } catch {
            throw ToolError.fromFirefly(error)
        }
    }

    /// A time of day without a zone is the owner's own, which Firefly can't know.
    private static func zoned(_ words: [String: JSONValue]) -> [String: JSONValue] {
        func isBlank(_ key: String) -> Bool {
            guard case .string(let text)? = words[key] else { return true }
            return text.trimmingCharacters(in: .whitespaces).isEmpty
        }
        guard !isBlank("at"), isBlank("time_zone") else { return words }
        return words.merging(["time_zone": .string(TimeZone.current.identifier)]) { $1 }
    }
}
