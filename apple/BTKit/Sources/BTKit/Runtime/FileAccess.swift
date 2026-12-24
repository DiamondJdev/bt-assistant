import Foundation

/// How much a chat may do in its folder without asking. The CLIs enforce it; see `file_access.py`.
public enum PermissionMode: String, Codable, CaseIterable, Sendable {
    case readOnly = "read-only"
    case acceptEdits = "accept-edits"
    case auto, bypass

    var name: String {
        switch self {
        case .readOnly: "Read-only"
        case .acceptEdits: "Auto-accept edits"
        case .auto: "Auto"
        case .bypass: "Bypass permissions"
        }
    }

    func note(for provider: String) -> String {
        switch self {
        case .readOnly: "Reads files. Asks before anything else."
        case .acceptEdits where provider == "codex": "Edits files and runs commands in Codex's sandbox. Asks to go beyond it."
        case .acceptEdits: "Edits files. Asks before most commands."
        case .auto where provider == "codex": "Edits files. Codex reviews what goes beyond its sandbox, instead of you."
        case .auto: "Edits files. Claude reviews each command instead of you, and may still ask."
        case .bypass: "Never asks. Can reach your whole Mac."
        }
    }

    var symbol: String {
        switch self {
        case .readOnly: "lock"
        case .acceptEdits: "square.and.pencil"
        case .auto: "checkmark.shield"
        case .bypass: "lock.open"
        }
    }
}

/// A folder on this Mac that a chat works in.
public struct FileAccess: Codable, Equatable, Sendable {
    public let folder: String
    public let mode: PermissionMode
    /// Commands the owner always allows here. Added for each message and never kept with the chat.
    var rules: [String] = []

    private enum CodingKeys: CodingKey { case folder, mode }

    var name: String { URL(fileURLWithPath: folder).lastPathComponent }

    var exists: Bool {
        var isFolder: ObjCBool = false
        return FileManager.default.fileExists(atPath: folder, isDirectory: &isFolder) && isFolder.boolValue
    }

    /// Before anything is sent: the folder may have moved, or its disk isn't connected.
    func check() throws {
        guard !exists else { return }
        throw DirectTurnCoordinator.Failure.refused("BT can't find this chat's folder, \(name). Choose it again below the message box, or remove it.")
    }

    var json: JSONValue {
        var fields: [String: JSONValue] = ["folder": .string(folder), "mode": .string(mode.rawValue)]
        if !rules.isEmpty { fields["rules"] = .array(rules.map(JSONValue.string)) }
        return .object(fields)
    }
}

/// Something a CLI wants to do, which waits for the owner.
public struct PermissionAsk: Identifiable, Equatable, Sendable {
    public let id: String
    /// command, edit, read or other
    let kind: String
    /// The command, or what happens to which file.
    let title: String
    /// The change, or why the CLI asks.
    let text: String
    let provider: String
    /// The chat's folder.
    let project: String
    /// Where a command runs.
    let folder: String
    /// The CLI's id for what it asked to do, which its result carries too.
    let call: String
    /// What "Always allow" would cover. Empty when the provider suggests nothing that fits on a card.
    let rule: String

    /// Nil when it can't be shown, and what can't be shown isn't allowed.
    init?(_ frame: RuntimeFrame, provider: String, access: FileAccess?) {
        guard let access, case .string(let kind)? = frame.body["kind"], case .string(let title)? = frame.body["title"], !title.isEmpty,
              case .string(let text)? = frame.body["text"] else { return nil }
        (id, self.kind, self.title, self.text, self.provider) = (frame.id, kind, title, text, provider)
        project = access.folder
        if case .string(let rule)? = frame.body["rule"] { self.rule = rule } else { rule = "" }
        if case .string(let place)? = frame.body["folder"], !place.isEmpty { folder = place } else { folder = access.folder }
        if case .string(let call)? = frame.body["call"] { self.call = call } else { call = "" }
    }
}
