import Foundation

/// Decides, as each tool runs, whether a turn on this Mac may run it. The runtime and the CLIs only pass
/// requests along, so one that skips its own prompt still ends up here.
@MainActor
public final class LocalToolDispatcher {
    /// Tools that only read, on this Mac or from BT's own records on Firefly. With `proposals` and `saves`, this is
    /// all that runs, whatever is granted or a module offers.
    public static let safeReads = Set([
        "calendar_list_events", "focus_get_status", "focus_get_stats", "coding_get_stats", "coding_list_sessions", "roadmap_get",
        ConversationReader.name, ScheduleTools.list,
    ]).union(LibraryTools.reads)

    /// Tools that only ask: what they propose happens on Firefly, and only once the owner accepts it there.
    static let proposals: Set<String> = [SkillDrafting.name, SkillDrafting.deletion, ScheduleTools.draft]

    /// Tools that change only BT's own records: its memories, which the owner can correct or delete in Settings, and
    /// whether a schedule they accepted is on, paused or deleted.
    static let saves: Set<String> = [LibraryTools.save, ScheduleTools.set]

    private static let known = safeReads.union(proposals).union(saves)

    /// What BT may use now. Taking a name out also stops turns that were already offered it.
    public var granted = LocalToolDispatcher.known

    private struct Request: Equatable {
        let turnID: String
        let name: String
        let arguments: JSONValue
    }

    /// The app sets these last: the roadmap's module needs the store, which needs the chat.
    public var modules: [any ToolModule]
    /// Live turns, each with the tools made only for it.
    private var turns: [String: [any ToolModule]] = [:]
    /// Calls of live turns by call ID, so a repeated one gets the first one's result.
    private var calls: [String: (request: Request, result: Task<String, any Error>)] = [:]

    public init(modules: [any ToolModule]) {
        self.modules = modules
    }

    /// Lets a turn call tools, and returns the ones to offer it.
    public func begin(turnID: String, with own: [any ToolModule] = []) -> [ToolDefinition] {
        turns[turnID] = own
        return offer(with: own)
    }

    /// What a turn would be offered now.
    func offer(with own: [any ToolModule]) -> [ToolDefinition] {
        (modules + own).flatMap(\.tools).filter(isAllowed)
    }

    /// Call this as soon as a turn ends or is interrupted.
    public func end(turnID: String) {
        turns[turnID] = nil
        for (id, call) in calls where call.request.turnID == turnID {
            call.result.cancel()
            calls[id] = nil
        }
    }

    public func call(turnID: String, callID: String, name: String, arguments: Data) async throws -> String {
        guard let json = try? JSONDecoder().decode(JSONValue.self, from: arguments) else {
            throw ToolError.badArguments("expected a JSON object.")
        }
        let request = Request(turnID: turnID, name: name, arguments: json)
        _ = try module(for: request)
        if let earlier = calls[callID] {
            guard earlier.request == request else { throw ToolError.failed("That call ID belongs to a different request.") }
            return try await earlier.result.value
        }
        // Checked again inside: a grant can go before the task gets to run. Nothing can come between
        // that check and the tool, because both are on the main actor.
        let result = Task { try await self.module(for: request).call(name, arguments: arguments) }
        calls[callID] = (request, result)
        return try await result.value
    }

    private func isAllowed(_ tool: ToolDefinition) -> Bool {
        Self.known.contains(tool.name) && granted.contains(tool.name) && !tool.needsApproval
    }

    /// The module to run `request` now, or an error for the model. macOS's own permissions are the module's to check.
    private func module(for request: Request) throws -> any ToolModule {
        guard let own = turns[request.turnID] else { throw ToolError.failed("That turn has ended.") }
        for module in modules + own {
            guard let tool = module.tools.first(where: { $0.name == request.name }) else { continue }
            guard isAllowed(tool) else { throw ToolError.failed("BT may not use \(request.name) on this Mac.") }
            if let problem = schemaProblem(request.arguments, tool.parameters, at: "arguments") {
                throw ToolError.badArguments(problem)
            }
            return module
        }
        throw ToolError.unknownTool(request.name)
    }
}

/// What is wrong with `value`, or nil. Covers the part of JSON Schema that these tools use; any other rule
/// counts as a problem, so a new one can't go unchecked.
private func schemaProblem(_ value: JSONValue, _ schema: JSONValue, at path: String) -> String? {
    guard case .object(let rules) = schema,
          Set(rules.keys).isSubset(of: ["type", "description", "properties", "required", "additionalProperties", "minimum", "maximum", "enum"])
    else { return "\(path) can't be checked." }
    if let allowed = rules["enum"] {
        guard case .array(let values) = allowed, values.contains(value) else { return "\(path) isn't one of the allowed values." }
    }
    switch (rules["type"], value) {
    case ("object", .object(let fields)):
        guard case .object(let properties)? = rules["properties"] else { return "\(path) can't be checked." }
        if case .array(let required)? = rules["required"] {
            for case .string(let name) in required where fields[name] == nil { return "\(name) is missing." }
        }
        for (name, field) in fields {
            if let rule = properties[name] {
                if let problem = schemaProblem(field, rule, at: name) { return problem }
            } else if rules["additionalProperties"] == false {
                return "\(name) is not an argument."
            }
        }
        return nil
    case ("string", .string):
        return nil
    case ("integer", .number(let number)):
        guard number == number.rounded() else { return "\(path) must be a whole number." }
        if case .number(let minimum)? = rules["minimum"], number < minimum { return "\(path) must be at least \(Int(minimum))." }
        if case .number(let maximum)? = rules["maximum"], number > maximum { return "\(path) must be at most \(Int(maximum))." }
        return nil
    default:
        return "\(path) is invalid."
    }
}
