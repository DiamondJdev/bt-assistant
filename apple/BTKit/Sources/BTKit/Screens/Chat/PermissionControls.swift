import SwiftUI

/// Which folder the chat works in and how much it may do there. In the tray, as in T3 Code's composer.
struct PermissionChip: View {
    let chat: ChatModel
    @Bindable var router: Mac11Router
    @State private var isChoosing = false

    var body: some View {
        let access = chat.fileAccess
        let label = access.map { "\($0.mode.name) · \($0.name)" } ?? "No folder"
        Button { router.showsPermissions.toggle() } label: {
            let face = Label { Text(label).lineLimit(1).truncationMode(.middle) } icon: { Image(systemName: access?.mode.symbol ?? "folder") }
            if access?.mode == .bypass { face.foregroundStyle(.mac11(.warn)) } else { face }
        }
        .buttonStyle(.mac11(.ghost))
        .help("Files and permissions (⇧⌘A)")
        .accessibilityLabel("Files and permissions, \(label)")
        .popover(isPresented: $router.showsPermissions, attachmentAnchor: .point(.topLeading), arrowEdge: .top) {
            PermissionMenu(chat: chat) { choose() } close: { router.showsPermissions = false }
        }
        // Another model, another chat, or the models have loaded.
        .onChange(of: access.flatMap { chat.problem(with: $0.mode) }, initial: true) { chat.dropModeModelCannotRun() }
        .fileImporter(isPresented: $isChoosing, allowedContentTypes: [.folder]) { result in
            if case .success(let folder) = result { chat.choose(folder) }
        }
        .fileDialogMessage("Choose the folder BT works in for this chat.")
        .fileDialogConfirmationLabel("Choose")
    }

    /// The panel can't open over a popover that is still closing.
    private func choose() {
        router.showsPermissions = false
        Task {
            try? await Task.sleep(for: .milliseconds(200))
            isChoosing = true
        }
    }
}

private struct PermissionMenu: View {
    let chat: ChatModel
    let choose: () -> Void
    let close: () -> Void
    @State private var warning: String?
    @State private var isAsking = false

    var body: some View {
        let access = chat.fileAccess
        VStack(alignment: .leading, spacing: 4) {
            if isAsking, let access { confirmation(access) } else { choices(access) }
        }
        .padding(8)
        .frame(width: 320, alignment: .leading)
        .background(.mac11(.raise))
        .foregroundStyle(.mac11(.ink))
        .mac11(.body)
        .preferredColorScheme(.dark)
        .task(id: access?.folder) {
            warning = nil
            if let folder = access?.folder { warning = await GitCheck.warning(in: folder) }
        }
    }

    /// Once for each folder.
    private func confirmation(_ access: FileAccess) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("Turn on Bypass permissions in \(access.name)?", systemImage: PermissionMode.bypass.symbol)
                .mac11(.body, semibold: true).foregroundStyle(.mac11(.warn))
            Text("BT will change files and run commands without asking you. A command can reach any file you can, and the internet.")
            Text("Calendar changes through BT still need your approval.").foregroundStyle(.mac11(.muted))
            warningLabel
            HStack(spacing: 8) {
                Spacer(minLength: 0)
                Button("Cancel") { isAsking = false }.buttonStyle(.mac11(.ghost)).keyboardShortcut(.cancelAction)
                Button("Turn on") {
                    chat.agreeToBypass()
                    close()
                }
                .buttonStyle(.mac11(.secondary))
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .padding(8)
    }

    @ViewBuilder private var warningLabel: some View {
        if let warning {
            Label(warning, systemImage: "exclamationmark.triangle")
                .mac11(.small).foregroundStyle(.mac11(.warn)).fixedSize(horizontal: false, vertical: true)
        }
    }

    @ViewBuilder private func choices(_ access: FileAccess?) -> some View {
        ForEach(PermissionMode.allCases, id: \.self) { mode in
            let problem = chat.problem(with: mode)
            row(mode.name, problem ?? mode.note(for: chat.answering), mode.symbol, isOn: access?.mode == mode) {
                if chat.turnOn(mode) { close() } else { isAsking = true }
            }
            .disabled(access == nil || problem != nil)
        }
        Rectangle().fill(.mac11(.line)).frame(height: 1).padding(.vertical, 4)
        if let access {
            row(access.name, (access.folder as NSString).abbreviatingWithTildeInPath, "folder", isOn: false, wraps: false, action: choose)
                .help("Choose another folder")
            if warning != nil { warningLabel.padding(.horizontal, 8).padding(.bottom, 4) }
            row("Remove folder", nil, "xmark", isOn: false) {
                chat.work(in: nil)
                close()
            }
        } else {
            row("Choose a folder…", "BT can't see your files until you pick one.", "folder.badge.plus", isOn: false, action: choose)
        }
        Text("\(chat.isSending ? "Changes apply from your next message. " : "")What BT reads goes to \(BTLive.providerName(chat.answering) ?? chat.answering), like your messages do.")
            .mac11(.small).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true).padding(8)
    }

    private func row(_ name: String, _ note: String?, _ symbol: String, isOn: Bool, wraps: Bool = true, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: symbol).frame(width: 18).foregroundStyle(.mac11(.muted)).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(name).mac11(.body, semibold: true).lineLimit(1)
                    if let note { Text(note).mac11(.small).foregroundStyle(.mac11(.muted)).lineLimit(wraps ? nil : 1).truncationMode(.middle).fixedSize(horizontal: false, vertical: true) }
                }
                Spacer(minLength: 0)
                if isOn { Image(systemName: "checkmark").accessibilityHidden(true) }
            }
            .padding(8)
            .background(isOn ? .mac11(.bubble) : .clear, in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(isOn ? .isSelected : [])
    }
}

/// A command or change that waits for the owner, with all of it to read. Follows Inbox's permission card.
struct PermissionCard: View {
    let ask: PermissionAsk
    let chat: ChatModel
    /// Set outside the chat it belongs to.
    var open: (() -> Void)?

    var body: some View {
        let offersRule = !ask.rule.isEmpty && !chat.permissions.rules.asksEveryTime
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.decisionCard, style: .continuous)
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Permission").mac11(.small).foregroundStyle(.mac11(.muted))
                    Text(ask.question).mac11(.read, semibold: true).accessibilityAddTraits(.isHeader)
                }
                PermissionWords(text: ask.title)
                if !ask.text.isEmpty {
                    if ask.kind == "edit" { PermissionWords(text: ask.text) } else {
                        Text(ask.text).foregroundStyle(.mac11(.muted)).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    }
                }
                // An edit or a read names its whole path, which can be outside the folder.
                if ask.kind == "command" {
                    Text("In \((ask.folder as NSString).abbreviatingWithTildeInPath)").mac11(.small).foregroundStyle(.mac11(.muted)).lineLimit(1).truncationMode(.middle)
                }
            }
            .padding(16)
            if offersRule {
                VStack(alignment: .leading, spacing: 8) {
                    // It can cover more than the command above.
                    Text("“Always allow” covers this in \(URL(fileURLWithPath: ask.project).lastPathComponent)\(ask.rule.contains("*") ? ", with anything in place of *" : ""):")
                        .mac11(.small).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true)
                    PermissionWords(text: ask.rule)
                    if ask.provider == "codex" {
                        Text("Codex runs it outside its sandbox.").mac11(.small).foregroundStyle(.mac11(.muted))
                    }
                }
                .padding([.horizontal, .bottom], 16)
            }
            HStack(spacing: 8) {
                Text("\(BTLive.providerName(ask.provider) ?? ask.provider) is waiting").mac11(.meta).foregroundStyle(.mac11(.muted))
                Spacer(minLength: 0)
                if let open { Button("Open in Chat", action: open).buttonStyle(.mac11(.ghost)) }
                Button("Deny") { Task { await chat.answer(ask, allow: false) } }.buttonStyle(.mac11(.ghost))
                if offersRule {
                    Button("Always allow in this project") { Task { await chat.answer(ask, allow: true, always: true) } }.buttonStyle(.mac11(.flat))
                }
                Button("Allow once") { Task { await chat.answer(ask, allow: true) } }.buttonStyle(.mac11(.primary))
            }
            .padding(.horizontal, 16).padding(.vertical, 12)
            .background(.mac11(.panel))
            .overlay(alignment: .top) { Rectangle().fill(.mac11(.line)).frame(height: 1) }
        }
        .mac11(.body)
        .frame(maxWidth: open == nil ? 620 : .infinity, alignment: .leading)  // as wide as Inbox's other cards
        .background(.mac11(.raise), in: shape)
        .overlay(shape.strokeBorder(.mac11(.edge)))
        .clipShape(shape)
        .accessibilityElement(children: .contain)
    }
}

/// Code as it is, whole. Long text scrolls in its own box, so the buttons stay in reach.
private struct PermissionWords: View {
    let text: String

    var body: some View {
        ViewThatFits(in: .vertical) {
            words
            ScrollView { words }
        }
        .frame(maxHeight: 240)
        .fixedSize(horizontal: false, vertical: true)
        .background(.mac11(.ground), in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
    }

    private var words: some View {
        Text(text).font(.system(size: 13, design: .monospaced)).textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
            .padding(8)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

extension PermissionAsk {
    var question: String {
        switch kind {
        case "command": "Allow this command?"
        case "edit": "Allow this change?"
        case "read": "Allow BT to read this?"
        default: "Allow this?"
        }
    }
}
