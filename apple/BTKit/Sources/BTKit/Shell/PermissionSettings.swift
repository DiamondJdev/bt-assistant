import SwiftUI

/// Settings › Permissions: what always holds, what coding agents may run without asking, and the folders chats work in.
struct PermissionSettings: View {
    let permissions: ChatPermissions?
    let isDev: Bool

    var body: some View {
        Section("Always on") {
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
        LabeledContent {
            Label("Required", systemImage: "lock").foregroundStyle(.mac11(.muted))
        } label: {
            Text(title)
            if let note { Text(note) }
        }
    }

    private func agents(_ permissions: ChatPermissions) -> some View {
        let rules = permissions.rules
        return Section {
            Picker("When Codex or Claude Code wants to run a command", selection: Bindable(rules).asksEveryTime) {
                Text("Ask every time").tag(true)
                Text("Ask unless always allowed").tag(false)
            }
            .pickerStyle(.menu)
            ForEach(rules.saved) { rule in
                LabeledContent {
                    Button("Remove") { rules.remove(rule) }.accessibilityLabel("Remove \(rule.rule)")
                } label: {
                    Text(rule.rule).font(.system(size: 13, design: .monospaced)).textSelection(.enabled)
                    Text("Always allowed in \(URL(fileURLWithPath: rule.folder).lastPathComponent) for \(BTLive.providerName(rule.provider) ?? rule.provider)")
                }
                .help((rule.folder as NSString).abbreviatingWithTildeInPath)
            }
        } header: {
            Text("Coding agents")
        } footer: {
            Text("A chat's own mode decides what else runs without asking. Changes apply from the next message.")
        }
    }

    private func folders(_ permissions: ChatPermissions) -> some View {
        Section("Folders BT can read") {
            if permissions.folders.isEmpty {
                Text("None. Choose one under the message box in a chat.").foregroundStyle(.mac11(.muted))
            }
            ForEach(permissions.folders, id: \.path) { folder in
                let name = (folder.path as NSString).abbreviatingWithTildeInPath
                LabeledContent {
                    Button("Remove") { permissions.removeFolder(folder.path) }
                        .help("Takes it from these chats, with what you allowed there")
                        .accessibilityLabel("Remove \(name)")
                } label: {
                    Text(name).lineLimit(1).truncationMode(.middle)
                    Text((folder.chats == 1 ? "1 chat" : "\(folder.chats) chats") + (permissions.bypassFolders.contains(folder.path) ? " · Bypass permissions confirmed" : ""))
                }
            }
        }
    }
}
