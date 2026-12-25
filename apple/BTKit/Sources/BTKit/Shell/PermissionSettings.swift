import SwiftUI

/// Settings › Permissions: what always holds, what coding agents may run without asking, and the folders chats work in.
struct PermissionSettings: View {
    let permissions: ChatPermissions?
    let isDev: Bool

    var body: some View {
        Mac11Section("Always on") {
            required("Calendar changes need your approval", isDev ? "BT Dev can't change your calendar" : nil)
            required("Temporary chats stay isolated", "Nothing is remembered or shared with other chats")
            required("Skills and automations can't add permissions")
        }
        if let permissions {
            agents(permissions)
            folders(permissions)
        }
    }

    private func required(_ title: String, _ note: String? = nil) -> some View {
        Mac11SettingRow(title: title, note: note) {
            Label("Required", systemImage: "lock").mac11(.small).foregroundStyle(.mac11(.muted))
        }
    }

    private func agents(_ permissions: ChatPermissions) -> some View {
        let rules = permissions.rules
        return Mac11Section("Coding agents", footer: "A chat's own mode decides what else runs without asking. Changes apply from the next message.") {
            let title = "When Codex or Claude Code wants to run a command"
            Mac11SettingRow(title: title) {
                Mac11Menu(label: title, selection: Bindable(rules).asksEveryTime, options: [(true, "Ask every time"), (false, "Ask unless always allowed")])
            }
            ForEach(rules.saved) { rule in
                Mac11Row {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(rule.rule).font(.system(size: 13, design: .monospaced)).textSelection(.enabled)
                        Text("Always allowed in \(URL(fileURLWithPath: rule.folder).lastPathComponent) for \(BTLive.providerName(rule.provider) ?? rule.provider)")
                            .mac11(.small).foregroundStyle(.mac11(.muted))
                    }
                    Spacer(minLength: 0)
                    Button("Remove") { rules.remove(rule) }.buttonStyle(.mac11(.secondary)).accessibilityLabel("Remove \(rule.rule)")
                }
                .help((rule.folder as NSString).abbreviatingWithTildeInPath)
            }
        }
    }

    private func folders(_ permissions: ChatPermissions) -> some View {
        Mac11Section("Folders BT can read") {
            if permissions.folders.isEmpty { Mac11NoteRow(text: "None. Choose one under the message box in a chat.") }
            ForEach(permissions.folders, id: \.path) { folder in
                let name = (folder.path as NSString).abbreviatingWithTildeInPath
                Mac11Row {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(name).lineLimit(1).truncationMode(.middle)
                        Text((folder.chats == 1 ? "1 chat" : "\(folder.chats) chats") + (permissions.bypassFolders.contains(folder.path) ? " · Bypass permissions confirmed" : ""))
                            .mac11(.small).foregroundStyle(.mac11(.muted))
                    }
                    Spacer(minLength: 0)
                    Button("Remove") { permissions.removeFolder(folder.path) }
                        .buttonStyle(.mac11(.secondary))
                        .help("Takes it from these chats, with what you allowed there")
                        .accessibilityLabel("Remove \(name)")
                }
            }
        }
    }
}
