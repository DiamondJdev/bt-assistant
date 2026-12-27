import SwiftUI

/// Mac 11's menu commands. Nil router (the installed BT) adds nothing. Commands whose screen
/// isn't built yet stay visible but disabled, so their shortcuts are already spoken for.
public struct Mac11Commands: Commands {
    private let router: Mac11Router?

    public init(router: Mac11Router?) {
        self.router = router
    }

    private var isInChat: Bool { router.map { $0.selected == .chat && $0.store.temporary?.isShown != true } == true }

    public var body: some Commands {
        if let router {
            CommandGroup(replacing: .newItem) {
                Button("New Chat") { router.newChat() }
                    .keyboardShortcut("n")
                Button("New Temporary Chat") { router.newTemporaryChat() }
                    .keyboardShortcut("n", modifiers: [.command, .shift])
                    .disabled(router.store.temporary == nil)
                if let chat = router.store.chat, isInChat, chat.followUp != nil {
                    Button("Edit Queued Message") { chat.editFollowUp() }
                        .keyboardShortcut(.upArrow, modifiers: .option)
                        .disabled(chat.editing != nil || chat.isEditingFollowUp)
                }
                // One shortcut for both: Firefly takes what's in the box, so with an empty one it's free.
                if let chat = router.store.chat, isInChat, chat.isBoxEmpty, chat.canSendFollowUp {
                    Button("Send Queued Message Now") { Task { await chat.sendFollowUpNow() } }
                        .keyboardShortcut(.return, modifiers: [.command, .shift])
                } else if let chat = router.store.chat, let inbox = router.store.inbox {
                    Button("Send to Firefly") { Task { await chat.delegate(to: inbox) } }
                        .keyboardShortcut(.return, modifiers: [.command, .shift])
                        .disabled(router.selected != .chat || router.store.temporary?.isShown == true || chat.delegationProblem(inbox) != nil)
                }
                Button("Files and Permissions…") { router.showsPermissions = true }
                    .keyboardShortcut("a", modifiers: [.command, .shift])
                    .disabled(router.selected != .chat || router.store.temporary?.isShown == true || router.store.chat == nil)
                Button("New Project (Not Available Yet)") {}
                    .keyboardShortcut("n", modifiers: [.command, .option])
                    .disabled(true)
            }
            CommandMenu("Go") {
                ForEach(Array(Mac11Tab.allCases.enumerated()), id: \.element) { index, tab in
                    Button(tab.title) { router.selectTab(number: index + 1) }
                        .keyboardShortcut(KeyEquivalent(Character("\(index + 1)")))
                        .disabled(router.pickerOwnsDigits)
                }
                Divider()
                Button("Go to Today") { router.goToToday() }
                    .keyboardShortcut("t")
                    .disabled(router.selected != .calendar)
                Mac11SearchCommand(router: router)
                Button(router.showsSideList ? "Hide Side List" : "Show Side List") { router.showsSideList.toggle() }
                    .keyboardShortcut("s", modifiers: [.command, .control])
                    .disabled(router.selected != .chat)
            }
        }
    }
}

extension FocusedValues {
    /// Set while the Settings window is in front.
    @Entry var searchSettings: (() -> Void)?
}

/// ⌘F searches the window in front.
private struct Mac11SearchCommand: View {
    let router: Mac11Router
    @FocusedValue(\.searchSettings) private var searchSettings

    var body: some View {
        let title = searchSettings != nil ? "Search Settings" : router.selected == .chat ? "Search Chats" : "Search This Screen (Not Available Yet)"
        Button(title) { if let searchSettings { searchSettings() } else { router.searchChats() } }
            .keyboardShortcut("f")
            .disabled(searchSettings == nil && router.selected != .chat)
    }
}
