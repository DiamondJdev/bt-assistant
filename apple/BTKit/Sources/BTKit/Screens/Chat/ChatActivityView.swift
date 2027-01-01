import SwiftUI

/// What BT did while it answered. Opens to list the steps.
struct ChatActivityView: View {
    let steps: [ActivityStep]
    /// Still answering, with nothing written yet.
    let isThinking: Bool
    @State private var isOpen = false

    var body: some View {
        let hue: Mac11.Hue = steps.contains(where: \.isProblem) ? .warn : .suggest
        if !steps.isEmpty {
            DisclosureGroup(isExpanded: $isOpen) {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(Array(steps.enumerated()), id: \.offset) { _, step in
                        if case .reasoning(_, let text) = step, !text.isEmpty {
                            Text(text).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                        } else {
                            Text(ChatText.step(step)).foregroundStyle(.mac11(step.isProblem ? .warn : .suggest))
                        }
                    }
                }
                .foregroundStyle(.mac11(.suggest))
                .frame(maxWidth: 620, alignment: .leading)
                .padding(.top, 4)
            } label: {
                Text(ChatText.activity(steps, isThinking: isThinking))
            }
            .mac11(.meta)
            .foregroundStyle(.mac11(hue))
            .frame(maxWidth: 620, alignment: .leading)
        } else if isThinking {
            Text("Thinking…").mac11(.meta).foregroundStyle(.mac11(.suggest))
        }
    }
}

extension ChatText {
    /// The line over the steps: the newest one while BT works, a count afterwards, and always what went wrong.
    static func activity(_ steps: [ActivityStep], isThinking: Bool) -> String {
        guard let last = steps.last else { return "" }
        if steps.count == 1 { return step(last, isRunning: isThinking) }
        let unsure = steps.count { if case .unconfirmed = $0 { true } else { false } }
        let failed = steps.count(where: \.isProblem) - unsure
        return "\(isThinking ? step(last, isRunning: true) : "Worked on this") · \(steps.count) steps" + (failed > 0 ? ", \(failed) didn't work" : "")
            + (unsure > 0 ? ", \(unsure) not confirmed" : "")
    }

    /// In the box while a question waits, because words sent then are its answer.
    static let answerWithWords = "Say no, and what to do instead…"
    static let answeringInAnotherVersion = "BT is still answering in another version of this conversation."

    static func step(_ step: ActivityStep) -> String { self.step(step, isRunning: false) }

    static func step(_ step: ActivityStep, isRunning: Bool) -> String {
        switch step {
        case .reasoning where isRunning: "Thinking…"
        case .reasoning: "Thought about it"
        case .tool(_, let name, nil) where isRunning: "\(activity(name))…"
        case .tool(_, let name, true?), .tool(_, let name, nil): activity(name)
        case .tool(_, let name, false?): "\(activity(name)): didn't work"
        case .declined(let name): "Asked to use \(declined(name)). BT said no"
        case .file(_, let kind, nil) where isRunning: kind == "command" ? "Running a command…" : kind == "edit" ? "Changing a file…" : "Reading files…"
        case .file(_, let kind, false?): "\(file(kind)): didn't work"
        case .file(_, let kind, _): file(kind)
        case .refused(let kind): "You didn't allow \(asked(kind))"
        case .unconfirmed(let name): "Tried \(asked(name)). BT can't tell whether it worked"
        case .compacted: "Shortened its copy of this conversation"
        }
    }

    private static func file(_ kind: String) -> String {
        switch kind {
        case "command": "Ran a command"
        case "edit": "Changed a file"
        default: "Read files"
        }
    }

    /// What the owner was asked to allow.
    private static func asked(_ kind: String) -> String {
        switch kind {
        case "command": "a command"
        case "edit": "a file change"
        case LibraryTools.save: "saving a memory"
        case ScheduleTools.set: "changing a schedule"
        default: "it"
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
