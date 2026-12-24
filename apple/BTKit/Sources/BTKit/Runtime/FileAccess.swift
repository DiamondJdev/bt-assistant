import Foundation

/// How much a chat may do in its folder without asking. The CLIs enforce it; see `file_access.py`.
public enum PermissionMode: String, Codable, CaseIterable, Sendable {
    case readOnly = "read-only"

    var name: String {
        switch self {
        case .readOnly: "Read-only"
        }
    }

    var note: String {
        switch self {
        case .readOnly: "Reads files. Asks before anything else."
        }
    }

    var symbol: String {
        switch self {
        case .readOnly: "lock"
        }
    }
}

/// A folder on this Mac that a chat works in.
public struct FileAccess: Codable, Equatable, Sendable {
    public let folder: String
    public let mode: PermissionMode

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

    var json: JSONValue { ["folder": .string(folder), "mode": .string(mode.rawValue)] }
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
    let folder: String
    /// The CLI's id for what it asked to do, which its result carries too.
    let call: String

    /// Nil when it can't be shown, and what can't be shown isn't allowed.
    init?(_ frame: RuntimeFrame, provider: String, access: FileAccess?) {
        guard let access, case .string(let kind)? = frame.body["kind"], case .string(let title)? = frame.body["title"], !title.isEmpty,
              case .string(let text)? = frame.body["text"] else { return nil }
        (id, self.kind, self.title, self.text, self.provider) = (frame.id, kind, title, text, provider)
        if case .string(let place)? = frame.body["folder"], !place.isEmpty { folder = place } else { folder = access.folder }
        if case .string(let call)? = frame.body["call"] { self.call = call } else { call = "" }
    }
}
