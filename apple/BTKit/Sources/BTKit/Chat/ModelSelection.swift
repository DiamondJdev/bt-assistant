import Foundation

/// Who answers a turn, exactly as it was picked.
public struct ModelChoice: Codable, Equatable, Sendable {
    public let provider: String
    public let model: String
    /// Nil for the model's own default.
    public let effort: String?

    public init(provider: String, model: String, effort: String? = nil) {
        self.provider = provider
        self.model = model
        self.effort = effort
    }
}

/// One model a runtime on this Mac offers. Nil fields are ones the provider didn't report.
public struct RuntimeModel: Decodable, Equatable, Sendable {
    public let id: String
    public let name: String
    public let isDefault: Bool
    /// The reasoning levels it takes, lowest first. Empty when it's known to have none.
    public let reportedEfforts: [String]?
    public let defaultEffort: String?
    /// "text", "image" and so on.
    public let inputTypes: [String]?
    /// Tokens it can hold.
    public let context: Int?
    /// The largest file it takes in bytes, by input type.
    public let fileLimits: [String: Int]?
    /// Whether it can run in Auto.
    public let auto: Bool?

    /// The levels that can be offered. An unknown list offers none.
    public var efforts: [String] { reportedEfforts ?? [] }

    init(
        id: String, name: String, isDefault: Bool, efforts: [String]?, defaultEffort: String? = nil,
        inputTypes: [String]? = nil, context: Int?, fileLimits: [String: Int]? = nil, auto: Bool? = nil
    ) {
        self.id = id
        self.name = name
        self.isDefault = isDefault
        self.reportedEfforts = efforts
        self.defaultEffort = defaultEffort
        self.inputTypes = inputTypes
        self.context = context
        self.fileLimits = fileLimits
        self.auto = auto
    }

    private enum CodingKeys: String, CodingKey {
        case id, name, isDefault = "default", reportedEfforts = "efforts", defaultEffort, inputTypes, context, fileLimits, auto
    }
}

extension [RuntimeModel] {
    /// BT used to list the Claude CLI's own "default" as a model, so a saved pick may still be that one.
    func named(_ id: String) -> RuntimeModel? { first { $0.id == id } ?? (id == "default" ? first(where: \.isDefault) : nil) }
}

/// The owner's picks, kept across launches: which provider, and which model for each.
struct ModelSelection: Codable, Equatable {
    static let key = "chatModelSelection"

    var provider: String?
    var models: [String: ModelChoice] = [:]
    /// `ModelRow.id`s, in the order they were starred.
    var favorites: [String] = []

    static func load(_ defaults: UserDefaults?) -> ModelSelection {
        defaults?.data(forKey: key).flatMap { try? JSONDecoder().decode(ModelSelection.self, from: $0) } ?? ModelSelection()
    }

    func save(_ defaults: UserDefaults?) {
        defaults?.set(try? JSONEncoder().encode(self), forKey: Self.key)
    }
}

/// Whose next message a model is for: the regular chat's or the temporary one's.
@MainActor
protocol PicksModel: AnyObject {
    var answering: String { get }
    var choice: ModelChoice? { get }
    /// How full the conversation is, once a reply has said.
    var contextUse: ContextUse? { get }
    func pick(_ choice: ModelChoice)
    /// Switches model, keeping the reasoning level when the new one has it too.
    func pick(model id: String, of provider: String)
    /// Why `provider` can't be picked here, beyond what its list of models says. Nil when it can.
    func problem(of provider: String) -> String?
}

extension PicksModel {
    /// Nil leaves it to the model.
    func pick(effort: String?) {
        guard let choice else { return }
        pick(ModelChoice(provider: choice.provider, model: choice.model, effort: effort))
    }
}

/// The other provider, offered after a usage limit stopped a reply. Only the owner accepts it.
struct SwitchOffer: Equatable {
    let from: String
    let to: String
    /// The message that got no answer.
    let text: String
    var files: [ChatFile] = []
    /// Why `to` can't take it now.
    let problem: String?
}

extension ChatModel: PicksModel {
    static let directProviders = ["claude", "codex"]

    /// Switches the conversation's provider from the next message on.
    public func choose(_ key: String) {
        picked = key
    }

    /// The model for the next message, and for new conversations from now on.
    func pick(_ choice: ModelChoice) {
        picked = choice.provider
        keep(choice)
    }

    /// For new conversations only.
    func keep(_ choice: ModelChoice) {
        selection.provider = choice.provider
        selection.models[choice.provider] = choice
        selection.save(defaults)
    }

    func toggleFavorite(_ id: String) {
        selection.favorites = favorites
        if selection.favorites.contains(id) { selection.favorites.removeAll { $0 == id } } else { selection.favorites.append(id) }
        selection.save(defaults)
    }

    /// Both subscriptions, in server order, for the composer switch; nil when there is nothing to switch.
    public var switchOptions: [ProviderStatus]? {
        // Local mode lists ollama, and every turn goes to it whatever the switch says.
        if provider == "ollama" || providers.contains(where: { $0.key == "ollama" }) { return nil }
        let options = providers.filter { ["claude", "codex"].contains($0.key) }
        return options.count == 2 ? options : nil
    }

    /// Asks this Mac's runtime who can answer and with which models.
    /// `refresh` checks each CLI again instead of using its recent status.
    public func loadLocalProviders(refresh: Bool = false) async {
        guard let direct else { return }
        providerLoads += 1
        let load = providerLoads
        // Together, so a CLI that answers late doesn't hold up the other one's models.
        let asking = Self.directProviders.map { provider in
            Task { await show(direct.report(on: provider, refresh: refresh), of: provider, from: load) }
        }
        var overtaken = false
        for answer in asking where await !answer.value { overtaken = true }
        let found = Self.directProviders.compactMap { runtimes[$0]?.value?.status }
        if !found.isEmpty { providers = found }
        // The load that overtook a refresh may show what was known before it. The runtime has the new answer now.
        if refresh, overtaken { await loadLocalProviders() }
    }

    /// False when a newer load has answered: this one must not replace it, or bring back what a sign-out dropped.
    private func show(_ report: SourceState<RuntimeReport>, of provider: String, from load: Int) -> Bool {
        guard load > shownLoads[provider, default: 0] else { return false }
        shownLoads[provider] = load
        runtimes[provider] = report
        return true
    }

    /// Who answers the next message. The conversation's own provider wins over the owner's usual one.
    var answering: String {
        [provider, selection.provider].compactMap { $0 }.first(where: Self.directProviders.contains) ?? "claude"
    }

    /// Exactly what the next message asks for, and what the composer shows. Nil until the models are known.
    var choice: ModelChoice? { choice(from: answering) }

    /// What `key` would be asked for.
    func choice(from key: String) -> ModelChoice? {
        let kept = selection.models[key]
        guard let models = models(of: key).value else { return kept }
        guard let kept, let model = models.named(kept.model) else {
            return models.first(where: \.isDefault).map { ModelChoice(provider: key, model: $0.id) }
        }
        return ModelChoice(provider: key, model: model.id, effort: kept.effort.flatMap { model.efforts.contains($0) ? $0 : nil })
    }

    /// The model behind a pick, once the runtime has listed it.
    func model(for choice: ModelChoice?) -> RuntimeModel? {
        choice.flatMap { choice in models(of: choice.provider).value?.first { $0.id == choice.model } }
    }

    func problem(of provider: String) -> String? { nil }

    var favorites: [String] {
        selection.favorites.reduce(into: []) { kept, id in
            let provider = Self.directProviders.first { id == "\($0)/default" }
            let id = provider.flatMap { key in models(of: key).value?.named("default").map { "\(key)/\($0.id)" } } ?? id
            if !kept.contains(id) { kept.append(id) }
        }
    }

    func models(of provider: String) -> SourceState<[RuntimeModel]> {
        switch runtimes[provider] {
        case nil, .loading?: return .loading
        case .unavailable(let why)?, .denied(let why)?: return .unavailable(why)
        case .available(let report)?, .stale(let report)?:
            if let models = report.models { return .available(models) }
            let name = BTLive.providerName(provider) ?? provider
            return .unavailable(report.status.message ?? "\(name) didn't say which models it has.")
        }
    }

    func capabilities(of provider: String) -> ProviderCapabilities? { runtimes[provider]?.value?.capabilities }

    func pick(model id: String, of provider: String) { pick(chosen(id, of: provider, effort: choice?.effort)) }

    func chosen(_ id: String, of provider: String, effort: String?) -> ModelChoice {
        let efforts = models(of: provider).value?.first { $0.id == id }?.efforts ?? []
        return ModelChoice(provider: provider, model: id, effort: effort.flatMap { efforts.contains($0) ? $0 : nil })
    }

    /// Offered only after a usage limit, with the reason when the other provider isn't ready either.
    var switchOffer: SwitchOffer? {
        guard let limited, let other = Self.directProviders.first(where: { $0 != limited.provider }) else { return nil }
        let name = BTLive.providerName(other) ?? other
        let problem: String? = switch runtimes[other] {
        case .available(let report)? where report.status.status == "ready": imageProblem(limited.files, for: choice(from: other))
        case .available(let report)?: BTLive.optionLabel(report.status, now: Date(), calendar: .current)
        default: "\(name) isn't answering on this Mac."
        }
        return SwitchOffer(from: limited.provider, to: other, text: limited.text, files: limited.files, problem: problem)
    }

    /// Asks the other provider the same thing, once.
    func acceptSwitch() async {
        guard let offer = switchOffer, offer.problem == nil, !isSending else { return }
        choose(offer.to)
        await send(offer.text, files: offer.files)
    }
}

/// The picks for the conversation Home's message starts, whichever one is open in Chat.
@MainActor
final class HomePicks: PicksModel {
    private let chat: ChatModel
    let contextUse: ContextUse? = nil

    init(chat: ChatModel) { self.chat = chat }

    var answering: String { chat.selection.provider.flatMap { ChatModel.directProviders.contains($0) ? $0 : nil } ?? "claude" }
    var choice: ModelChoice? { chat.choice(from: answering) }
    func pick(_ choice: ModelChoice) { chat.keep(choice) }
    func pick(model id: String, of provider: String) { chat.keep(chat.chosen(id, of: provider, effort: choice?.effort)) }
    func problem(of provider: String) -> String? { nil }
}

/// A row of the model picker.
struct ModelRow: Identifiable, Equatable {
    let provider: String
    let model: RuntimeModel
    var id: String { "\(provider)/\(model.id)" }
    var providerName: String { BTLive.providerName(provider) ?? provider }

    /// A search covers every provider. Without one, `tab` is a provider, or nil for the favorites.
    @MainActor static func rows(in chat: ChatModel, tab: String?, query: String) -> [ModelRow] {
        let all = ChatModel.directProviders.flatMap { provider in
            (chat.models(of: provider).value ?? []).map { ModelRow(provider: provider, model: $0) }
        }
        let words = query.split(whereSeparator: \.isWhitespace)
        if !words.isEmpty {
            return all.filter { row in words.allSatisfy { "\(row.providerName) \(row.model.name)".localizedCaseInsensitiveContains($0) } }
        }
        if let tab { return all.filter { $0.provider == tab } }
        return chat.favorites.compactMap { id in all.first { $0.id == id } }
    }
}

/// The words around the messages.
enum ChatText {
    /// False until a streaming reply has more than an opening code fence.
    static func hasSomethingToShow(_ text: String) -> Bool {
        // Most replies say so on their first line, and this is asked again for every piece that arrives.
        let first = text.prefix { !$0.isNewline }
        if !first.isEmpty, !first.utf8.contains(where: { $0 == UInt8(ascii: "`") || $0 == UInt8(ascii: "~") }) { return true }
        return !MarkdownPart.split(text).allSatisfy(\.text.isEmpty)
    }

    /// Nil without messages.
    static func count(_ turns: [ChatTurn], hasEarlier: Bool = false) -> String? {
        if turns.isEmpty { return nil }
        return turns.count == 1 ? "1 message" : "\(turns.count)\(hasEarlier ? "+" : "") messages"
    }

    /// Shown above a message only when it came half an hour or more after the one before.
    static func timeLabel(before index: Int, in turns: [ChatTurn], now: Date, calendar: Calendar) -> String? {
        guard index > 0, turns[index].ts - turns[index - 1].ts >= 30 * 60 else { return nil }
        return time(Date(timeIntervalSince1970: turns[index].ts), now: now, calendar: calendar)
    }

    /// "2:00 PM" today, "Mon 3:00 PM" this week, "Dec 2 3:00 PM" before that.
    static func time(_ date: Date, now: Date, calendar: Calendar) -> String {
        let clock = BTFormat.clockWithPeriod(date, calendar)
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date), to: calendar.startOfDay(for: now)).day ?? 0
        return switch days {
        case 0: clock
        case 1..<7: "\(BTFormat.weekday(date, calendar)) \(clock)"
        default: "\(BTFormat.monthDay(date, calendar)) \(clock)"
        }
    }

    /// A tool BT used, in plain words.
    static func activity(_ tool: String) -> String {
        switch tool {
        case "calendar_list_events": "Read your calendar"
        case "focus_get_status": "Checked the focus timer"
        case "focus_get_stats": "Read your focus history"
        case "coding_get_stats", "coding_list_sessions": "Read your coding history"
        case ConversationReader.name: "Read earlier messages"
        case "roadmap_get": "Read a project's roadmap"
        case SkillDrafting.name: "Drafted a skill"
        case SkillDrafting.deletion: "Asked to delete a skill"
        case "memory_search", "memory_read": "Looked through BT's memories"
        case "load_skill": "Opened a skill"
        case LibraryTools.save: "Saved a memory"
        case ScheduleTools.draft: "Drafted a schedule"
        case ScheduleTools.list: "Looked at BT's schedules"
        case ScheduleTools.set: "Changed a schedule"
        default: tool
        }
    }

    /// The message an action on `turn` is about: itself, or the one a reply answers.
    static func question(for turn: ChatTurn, in turns: [ChatTurn]) -> ChatTurn? {
        guard turn.role != "user" else { return turn }
        guard let index = turns.firstIndex(where: { $0.id == turn.id }), index > 0, turns[index - 1].role == "user" else { return nil }
        return turns[index - 1]
    }

    /// Whether `text` says something, and not the same as `old`. Messages are sent without the space around them.
    static func isChanged(_ text: String, from old: String) -> Bool {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return !text.isEmpty && text != old
    }

    static func defaultEffort(of model: RuntimeModel) -> String { model.defaultEffort.map { "Default (\(effort($0)))" } ?? "Default" }

    static func effort(_ level: String) -> String { level == "xhigh" ? "Extra high" : level.capitalized }
}
