import SwiftUI

/// What BT did while it answered. Opens to list the steps.
struct ChatActivityView: View {
    let steps: [ActivityStep]
    /// Still answering, with nothing written yet.
    let isThinking: Bool
    @State private var isOpen = false

    var body: some View {
        if let last = steps.last {
            DisclosureGroup(isExpanded: $isOpen) {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(Array(steps.enumerated()), id: \.offset) { _, step in
                        if case .reasoning(_, let text) = step {
                            Text(text).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                        } else {
                            Text(ChatText.step(step))
                        }
                    }
                }
                .frame(maxWidth: 620, alignment: .leading)
                .padding(.top, 4)
            } label: {
                let now = isThinking || steps.count == 1 ? ChatText.step(last, isRunning: isThinking) : "Worked on this"
                Text(steps.count == 1 ? now : "\(now) · \(steps.count) steps")
            }
            .mac11(.meta)
            .foregroundStyle(.mac11(.muted))
            .frame(maxWidth: 620, alignment: .leading)
        } else if isThinking {
            Text("Thinking…").mac11(.meta).foregroundStyle(.mac11(.muted))
        }
    }
}

extension ChatText {
    static func step(_ step: ActivityStep) -> String { self.step(step, isRunning: false) }

    static func step(_ step: ActivityStep, isRunning: Bool) -> String {
        switch step {
        case .reasoning where isRunning: "Thinking…"
        case .reasoning: "Thought about it"
        case .tool(_, let name, nil) where isRunning: "\(activity(name))…"
        case .tool(_, let name, true?), .tool(_, let name, nil): activity(name)
        case .tool(_, let name, false?): "\(activity(name)): didn't work"
        case .declined(let name): "Asked to use \(declined(name)). BT said no"
        case .compacted: "Shortened its copy of this conversation"
        }
    }

    private static func declined(_ name: String) -> String {
        switch name {
        case "command": "a shell command"
        case "file_change": "a file change"
        case "app": "a ChatGPT app"
        case "question": "a question card"
        default: name
        }
    }
}
