import SwiftUI

/// Settings' Memory and Skills, read again each time one is opened.
struct Mac11LibrarySettings: View {
    enum Part { case memory, skills }

    let part: Part
    @State private var library: LibraryModel

    init(chat: ChatModel, part: Part) {
        self.part = part
        _library = State(initialValue: LibraryModel(direct: chat.direct) { try await chat.readLibrary() })
    }

    var body: some View {
        Group {
            switch part {
            case .memory: Mac11MemorySettings(library: library)
            case .skills: Mac11SkillSettings(library: library)
            }
        }
        .task { await library.load() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await library.load() }
        }
    }
}

/// Why there's nothing to show, or that what's shown may be old.
private struct LibraryNote: View {
    let library: LibraryModel

    var body: some View {
        switch library.library {
        case .loading: Section { Text("Loading…").foregroundStyle(.mac11(.muted)) }
        case .unavailable(let why), .denied(let why): Section { Text(why).foregroundStyle(.mac11(.muted)) }
        case .stale: Section { Mac11Warning(label: "BT's server isn't answering. This is what it last said.") }
        case .available: EmptyView()
        }
    }
}

struct Mac11MemorySettings: View {
    let library: LibraryModel
    @State private var query = ""
    @State private var editing: ServerLibrary.Memory?
    @State private var deleting: ServerLibrary.Memory?
    @State private var problem: String?

    var body: some View {
        LibraryNote(library: library)
        if let memories = library.library.value?.memories {
            Section {
                LabeledContent("Memories saved", value: "\(memories.count)")
                if !memories.isEmpty { TextField("Find", text: $query, prompt: Text("Words in a memory")) }
                if let problem { Text(problem).foregroundStyle(.mac11(.warn)) }
            }
            let shown = LibraryModel.shown(memories, matching: query)
            Section {
                ForEach(shown, content: row)
                if shown.isEmpty { Text(memories.isEmpty ? "BT hasn't saved any memories." : "No memory has those words.").foregroundStyle(.mac11(.muted)) }
            } header: {
                Text("Memories")
            } footer: {
                Text("Deleting a conversation keeps its memories. Delete a memory here to remove it.")
                    .mac11(.small).foregroundStyle(.mac11(.muted))
            }
            .sheet(item: $editing) { MemoryEditor(memory: $0, library: library) }
            .confirmationDialog("Delete this memory?", isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }), presenting: deleting) { memory in
                Button("Delete", role: .destructive) { Task { problem = await library.delete(memory) } }
            } message: { Text($0.description) }
        }
    }

    private func row(_ memory: ServerLibrary.Memory) -> some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(memory.description)
                Text(memory.updatedAt.map { "Updated \($0.formatted(.dateTime.month(.abbreviated).day()))" } ?? memory.name)
                    .mac11(.small).foregroundStyle(.mac11(.muted))
            }
            Spacer(minLength: 0)
            Menu {
                Button("View or edit…") {
                    problem = nil
                    editing = memory
                }
                Button("Delete…", role: .destructive) {
                    problem = nil
                    deleting = memory
                }
                .disabled(!library.canChange)
            } label: {
                Image(systemName: "ellipsis")
            }
            .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
            .accessibilityLabel("Edit or delete \(memory.description)")
        }
    }
}

struct MemoryEditor: View {
    let library: LibraryModel
    /// The one a save replaces: the one opened, or what it became meanwhile once the owner has been shown that.
    @State private var memory: ServerLibrary.Memory
    @State private var changed: ServerLibrary.Memory?
    @State private var description: String
    @State private var text: String
    @State private var problem: String?
    @Environment(\.dismiss) private var dismiss

    init(memory: ServerLibrary.Memory, library: LibraryModel) {
        self.library = library
        _memory = State(initialValue: memory)
        _description = State(initialValue: memory.description)
        _text = State(initialValue: memory.body)
    }

    private var isUnchanged: Bool { description == memory.description && text == memory.body }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Memory").mac11(.title).accessibilityAddTraits(.isHeader)
            TextField("What BT remembers", text: $description, axis: .vertical).lineLimit(1...4).textFieldStyle(.roundedBorder)
            Text("Details").mac11(.small).foregroundStyle(.mac11(.muted))
            TextEditor(text: $text).mac11(.body).frame(minHeight: 140).accessibilityLabel("Details")
            if let problem { Text(problem).foregroundStyle(.mac11(.warn)).fixedSize(horizontal: false, vertical: true) }
            if let changed {
                Text("It now says: \(changed.description)\n\(changed.body)").mac11(.small).foregroundStyle(.mac11(.muted)).lineLimit(8)
                Text("Save again to replace that with your words.").mac11(.small)
            }
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Save") {
                    Task {
                        problem = await library.correct(memory, description: description, body: text)
                        if problem == nil { return dismiss() }
                        changed = library.newer(than: memory)
                        if let changed { memory = changed }
                    }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(!library.canChange || isUnchanged || description.allSatisfy(\.isWhitespace))
            }
        }
        .padding(20)
        .frame(width: 480)
        .mac11(.body)
        .background(.mac11(.ground))
    }
}

struct Mac11SkillSettings: View {
    let library: LibraryModel

    var body: some View {
        LibraryNote(library: library)
        if let found = library.library.value {
            Section {
                LabeledContent("Skills folder on BT's server") { Text(verbatim: found.skillsFolder).textSelection(.enabled) }
            }
            if !found.skillProblems.isEmpty {
                Section("Couldn't be used") {
                    ForEach(found.skillProblems, id: \.folder) { row($0.folder, $0.reason, warns: true) }
                }
            }
            Section {
                ForEach(found.skills, id: \.name) { skill in
                    VStack(alignment: .leading, spacing: 2) {
                        row(skill.name, skill.description)
                        if !skill.imported { Text("Comes with BT").mac11(.small).foregroundStyle(.mac11(.muted)) }
                        if skill.hasScripts { Mac11Warning(label: "Has scripts, which BT doesn't run") }
                    }
                }
            } header: {
                Text("Installed")
            } footer: {
                Text("BT picks skills by their description. They can't add tools or permissions, and scripts in them don't run. Changes to the folder show up without a restart.")
                    .mac11(.small).foregroundStyle(.mac11(.muted))
            }
        }
    }

    private func row(_ name: String, _ detail: String, warns: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(verbatim: name).mac11(.body, semibold: true)
            Text(verbatim: detail).mac11(.small).foregroundStyle(.mac11(warns ? .warn : .muted))
        }
    }
}
