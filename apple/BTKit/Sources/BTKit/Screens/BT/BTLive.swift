import SwiftUI

/// The BT screen on the real server: `AppStore.chat` supplies the conversations, streamed
/// replies and tool approvals. Ledger and memories stay local until the server sends them.
enum BTLive {
    static let streamingID = "streaming"

    /// Server turns as BT messages, with the reply streaming so far last.
    static func messages(turns: [ChatTurn], streaming: String?, now: Date) -> [Message] {
        let saved = turns.map {
            Message(id: $0.id, role: $0.role == "user" ? .user : .bt, text: $0.text,
                    time: Date(timeIntervalSince1970: $0.ts), provider: providerName($0.compute))
        }
        guard let streaming else { return saved }
        return saved + [Message(id: streamingID, role: .bt, text: streaming.isEmpty ? "…" : streaming, time: now)]
    }

    /// The server's `compute` value as a label, so the badge says which model answered.
    static func providerName(_ compute: String?) -> String? {
        switch compute {
        case "claude": "Claude"
        case "codex": "Codex"
        case "openai": "OpenAI"
        case "ollama": "Ollama"
        default: nil
        }
    }

    /// The composer switch's label: "Codex", or "Codex (fell back from Claude)".
    static func switchLabel(provider: String, fallbackFrom: String?) -> String {
        let name = providerName(provider) ?? provider
        guard let fallbackFrom else { return name }
        return "\(name) (fell back from \(providerName(fallbackFrom) ?? fallbackFrom))"
    }

    /// One menu item: the name, plus why it can't be picked when it isn't ready.
    static func optionLabel(_ status: ProviderStatus, now: Date, calendar: Calendar) -> String {
        let name = providerName(status.key) ?? status.key
        let why: String
        switch status.status {
        case "ready": return name
        case "limited":
            why = BTFormat.resetText(status.resetAt, now: now, calendar: calendar).map { "limited until \($0.hasPrefix("at ") ? String($0.dropFirst(3)) : $0)" } ?? "limited"
        default:
            why = !status.installed ? "not installed" : !status.signedIn ? "signed out" : "unavailable"
        }
        return "\(name) · \(why)"
    }

    /// Why the other provider answered this turn. Same copy as the browser client.
    static func fallbackNotice(from: String, to: String, kind: String, resetAt: Date?, now: Date, calendar: Calendar) -> String {
        let from = providerName(from) ?? from
        let to = providerName(to) ?? to
        switch kind {
        case "usage_limit":
            let retry = BTFormat.resetText(resetAt, now: now, calendar: calendar).map { " Try \(from) again \($0)." } ?? ""
            return "\(from)'s usage limit was reached, so \(to) answered.\(retry)"
        case "auth": return "\(from) is signed out, so \(to) answered."
        default: return "\(from) failed, so \(to) answered."
        }
    }

    /// Why a turn on this Mac failed. No other provider is tried, so it says whose failure it was.
    static func directFailure(_ outcome: DirectTurnCoordinator.Outcome, provider: String, now: Date, calendar: Calendar) -> String {
        if let message = outcome.message { return BTFormat.usageLimit(message, resetAt: outcome.resetAt, now: now, calendar: calendar) }
        let name = providerName(provider) ?? provider
        return switch outcome.code {
        case "auth": "\(name) is signed out on this Mac. \(provider == "claude" ? "Run `claude auth login` in Terminal." : "Sign in from BT's settings.")"
        case "usage_limit": BTFormat.usageLimit("\(name)'s usage limit was reached.", resetAt: outcome.resetAt, now: now, calendar: calendar)
        case "attachment_missing", "unsupported_attachment", "attachments_too_large": "\(name) couldn't be given the files on this message."
        case "unsupported_model", "unsupported_effort": "\(name) no longer offers that model."
        default: "\(name) stopped before it finished. Try again."
        }
    }

    /// Who is asking, for a request card. Outside agents on /mcp report as "mcp".
    static func requestLabel(_ request: ServerRequest) -> String {
        let asker = ["mcp": "An agent", "job": "A Firefly job"][request.provider] ?? providerName(request.provider) ?? request.provider
        return "\(asker) asks to run \(request.kind)"
    }

    /// The server's memory index as "BT remembers" rows, tagged by memory type.
    static func memories(_ server: [ServerMemory]) -> [Memory] {
        let iso = ISO8601DateFormatter()
        return server.map {
            Memory(id: $0.name, text: $0.description, tag: $0.type.uppercased(), createdAt: iso.date(from: $0.updated) ?? .distantPast)
        }
    }
}

extension AppStore {
    /// True when BT talks to a server instead of the sample responder.
    var btIsLive: Bool { chat?.endpoints != nil }

    /// Server memories when live, else the sample ones.
    var shownMemories: [Memory] {
        guard let chat, btIsLive else { return memories }
        return BTLive.memories(chat.memories)
    }
}

extension BTFormat {
    /// Thread row meta: "NOW", "2H", "TUE", "OCT 1"; "NEW" when nothing was said yet.
    static func age(_ date: Date?, now: Date, calendar: Calendar) -> String {
        guard let date else { return "NEW" }
        guard calendar.isDate(date, inSameDayAs: now) else {
            let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date), to: calendar.startOfDay(for: now)).day ?? 0
            return (days < 7 ? weekday(date, calendar) : monthDay(date, calendar)).uppercased()
        }
        let hours = Int(now.timeIntervalSince(date) / 3600)
        return hours < 1 ? "NOW" : "\(hours)H"
    }
}

/// A tool call waiting for the owner, as a paper card with Deny / Approve.
struct BTApprovalCard: View {
    let approval: ToolApproval
    let chat: ChatModel

    var body: some View {
        PaperCard {
            VStack(alignment: .leading, spacing: 8) {
                Text("BT wants to run \(approval.toolName)").monoLabel(10, color: .btAccentText)
                Text(approval.summary).font(.inter(15, .semibold))
                ForEach(approval.arguments, id: \.self) { line in
                    Text(line).font(.mono(11)).foregroundStyle(Color.btMuted).textSelection(.enabled)
                }
                HStack(spacing: 8) {
                    Button("Approve") { Task { await chat.approve(approval.id) } }.buttonStyle(.pill(.primary))
                    Button("Deny") { Task { await chat.deny(approval.id) } }.buttonStyle(.pill(.secondary))
                }
                .padding(.top, 4)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(maxWidth: 460, alignment: .leading)
    }
}

/// A saved approval request from the server, answerable from any client.
struct BTRequestCard: View {
    let request: ServerRequest
    let chat: ChatModel

    var body: some View {
        PaperCard {
            VStack(alignment: .leading, spacing: 8) {
                Text(BTLive.requestLabel(request)).monoLabel(10, color: .btAccentText)
                Text(request.summary).font(.mono(11)).foregroundStyle(Color.btMuted).textSelection(.enabled)
                HStack(spacing: 8) {
                    Button("Allow") { Task { await chat.answer(request.id, "accept") } }.buttonStyle(.pill(.primary))
                    if request.conversationID != nil {
                        Button("Allow for this chat") { Task { await chat.answer(request.id, "accept_for_session") } }
                            .buttonStyle(.pill(.secondary))
                    }
                    Button("Deny") { Task { await chat.answer(request.id, "decline") } }.buttonStyle(.pill(.secondary))
                }
                .padding(.top, 4)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(maxWidth: 460, alignment: .leading)
    }
}

/// A reply BT couldn't save. Discarding it is the owner's choice, because the reply is lost.
struct BTStuckTurnRow: View {
    let reason: String
    let chat: ChatModel

    var body: some View {
        HStack(spacing: 12) {
            Text(reason).font(.mono(11)).foregroundStyle(Color.btAccentText)
            Spacer()
            Button("Try again") { Task { await chat.retry() } }.buttonStyle(.monoLink).frame(minHeight: 44)
            Button("Discard reply") { Task { await chat.discardStuckTurn() } }.buttonStyle(.monoLink).frame(minHeight: 44)
        }
    }
}

/// The server's error with a Retry link.
struct BTErrorRow: View {
    let message: String
    let chat: ChatModel

    var body: some View {
        HStack(spacing: 12) {
            Text(message).font(.mono(11)).foregroundStyle(Color.btAccentText)
            Spacer()
            Button("Retry") { Task { await chat.retry() } }.buttonStyle(.monoLink).frame(minHeight: 44)
        }
    }
}

/// Shown over the sample threads while no server address is set.
struct BTOfflineNotice: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Sample data").monoLabel(10, color: .btAccentText)
            Text("Set your BT server address in Settings to talk to BT.").font(.inter(13)).foregroundStyle(Color.btMuted)
            SettingsLink { Text("Open Settings →") }.buttonStyle(.monoLink).frame(minHeight: 44)
        }
    }
}

/// Keeps `chat.serverAddress` in step with the address saved in Settings.
struct BTServerAddressSync: ViewModifier {
    let chat: ChatModel?
    @AppStorage("serverAddress") private var serverAddress = ""
    @AppStorage(RuntimeProfile.remoteHubKey) private var allowRemoteHub = false

    func body(content: Content) -> some View {
        content.task(id: "\(allowRemoteHub) \(serverAddress)") {
            guard let chat else { return }
            // BT Dev just lost permission for this server, so drop its open socket too.
            if chat.serverAddress == serverAddress, chat.endpoints == nil { chat.startNewConversation() }
            if chat.serverAddress == serverAddress {
                await chat.loadSessions()
                return
            }
            // Settings edits arrive per keystroke; wait until typing pauses.
            if !chat.serverAddress.isEmpty {
                guard (try? await Task.sleep(for: .milliseconds(700))) != nil else { return }
            }
            chat.serverAddress = serverAddress
        }
    }
}
