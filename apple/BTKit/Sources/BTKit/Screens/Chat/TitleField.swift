import SwiftUI

/// A chat's title being changed where it stands. The words stay where they were; only the outline is new.
struct TitleField: View {
    let title: String
    /// Called once, with nil after Esc or when nothing changed.
    let done: (String?) -> Void
    @State private var text: String
    @State private var isDone = false
    /// Opening a chat gives its message box the keyboard for a moment, which mustn't end the edit.
    @State private var hasSettled = false
    @State private var clicks: Any?
    @State private var pressedElsewhere = false
    @FocusState private var isFocused: Bool

    init(title: String, done: @escaping (String?) -> Void) {
        (self.title, self.done) = (title, done)
        _text = State(initialValue: title)
    }

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.s, style: .continuous)
        TextField("Chat title", text: $text)
            .textFieldStyle(.plain)
            .focused($isFocused)
            .onSubmit { finish(text) }
            .onExitCommand { finish(nil) }
            .accessibilityLabel("Chat title")
            .padding(.horizontal, 6).padding(.vertical, 2)
            .background(.mac11(.panel), in: shape)
            .overlay(shape.strokeBorder(.mac11(.act)))
            .padding(.horizontal, -6).padding(.vertical, -2)
            .task {
                isFocused = true
                try? await Task.sleep(for: .milliseconds(200))
                guard !Task.isCancelled else { return }
                if !isFocused { isFocused = true }
                try? await Task.sleep(for: .milliseconds(50))
                hasSettled = true
            }
            .onChange(of: isFocused) { if hasSettled, !isFocused { finish(text) } }
            .onAppear {
                // Most of the window doesn't take the keyboard, so a click there wouldn't end the edit by itself.
                // Saving waits for the release to be handled: a refusal moves the list, and the click would miss its chat.
                clicks = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .leftMouseUp]) { event in
                    if event.type == .leftMouseDown { pressedElsewhere = !Self.isInField(event) } else if pressedElsewhere { Task { finish(text) } }
                    return event
                }
            }
            .onDisappear {
                if let clicks { NSEvent.removeMonitor(clicks) }
                finish(text)
            }
    }

    private static func isInField(_ event: NSEvent) -> Bool {
        guard let editor = event.window?.firstResponder as? NSTextView else { return false }
        return editor.bounds.contains(editor.convert(event.locationInWindow, from: nil))
    }

    private func finish(_ name: String?) {
        guard !isDone else { return }
        isDone = true
        done(name.flatMap { Self.name($0, was: title) })
    }

    /// Nil when nothing was typed. BT may have named the chat meanwhile, and that name stays.
    static func name(_ text: String, was title: String) -> String? { text == title ? nil : text }
}
