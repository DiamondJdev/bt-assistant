import Foundation

public struct RuntimeReport: Equatable, Sendable {
    public let status: ProviderStatus
    /// Nil when the runtime couldn't list them, for example while it's signed out.
    public let models: [RuntimeModel]?
    /// What the provider can do and how much of it is used. Nil when the runtime sent no record.
    public let capabilities: ProviderCapabilities?
    /// Why it can't run a temporary chat. Nil only when the runtime said it can.
    public var temporaryProblem: String? = "This build's runtime can't run temporary chats."

    var defaultModel: String? { models?.first(where: \.isDefault)?.id }
}

/// Whether a message fits the model it's for, in tokens, with room for a reply.
public struct RuntimeFit: Decodable, Equatable, Sendable {
    public let fits: Bool
    public let needed: Int
    public let window: Int
}

/// The runtime that runs a turn on this Mac. `CompanionService`, or a fake in tests.
public protocol DirectRuntime: Sendable {
    /// `refresh` asks the CLI again instead of using what it said in the last few minutes.
    func report(on provider: String, refresh: Bool) async throws -> RuntimeReport
    func fit(_ body: [String: JSONValue]) async throws -> RuntimeFit
    /// Has a provider shorten its own session. Returns once it's done, with how full it is then.
    func compact(_ body: [String: JSONValue]) async throws -> [String: JSONValue]
    func run(id: String, body: [String: JSONValue]) async throws -> AsyncThrowingStream<RuntimeFrame, Error>
    func interrupt(id: String) async
    func answerTool(id: String, ok: Bool, content: String) async
    func answerPermission(id: String, allow: Bool, reason: String?, always: Bool) async
}
