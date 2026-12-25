import SwiftUI

/// A provider's logo. The colors are the providers' own, so they aren't Mac 11 tokens.
struct ProviderMark: View {
    let provider: String
    var size: CGFloat = 14

    var body: some View {
        Group {
            if let mark = Self.marks[provider] { Image(nsImage: mark).resizable() }
        }
        .foregroundStyle(Self.color(of: provider))
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }

    static func color(of provider: String) -> Color { Color(hex: provider == "claude" ? 0xD97757 : 0xE8E6E1) }

    @MainActor static let marks: [String: NSImage] = ["claude": "claude", "codex": "openai"].compactMapValues { name in
        let image = Bundle.module.url(forResource: name, withExtension: "svg").flatMap(NSImage.init(contentsOf:))
        image?.isTemplate = true
        return image
    }
}

/// The current model. Opens the picker, which owns ⌘1 to ⌘9 while it's open.
struct ModelChip: View {
    let chat: ChatModel
    let picks: any PicksModel
    @Bindable var router: Mac11Router
    /// Home has no effort chip beside this one, and draws it with a border.
    var isOnHome = false

    var body: some View {
        let model = chat.model(for: picks.choice)
        let effort = isOnHome ? (picks.choice?.effort ?? model?.defaultEffort).map(ChatText.effort) : nil
        let name = [model?.name ?? picks.choice?.model ?? BTLive.providerName(picks.answering) ?? picks.answering, effort]
            .compactMap { $0 }.joined(separator: " · ")
        let button = Button { router.pickerOwnsDigits.toggle() } label: {
            HStack(spacing: 8) {
                ProviderMark(provider: picks.answering)
                Text(name).lineLimit(1).foregroundStyle(.mac11(.ink))
            }
        }
        Group {
            if isOnHome { button.buttonStyle(HomeChipStyle()) } else { button.buttonStyle(.mac11(.ghost)) }
        }
        .help("Choose a model")
        .accessibilityLabel("Model, \(name)")
        // At its start, so the picker stays put while the name in the chip changes.
        .popover(isPresented: $router.pickerOwnsDigits, attachmentAnchor: .point(.topLeading), arrowEdge: .top) {
            ModelPicker(chat: chat, picks: picks, router: router)
        }
    }
}

private struct ModelPicker: View {
    let chat: ChatModel
    let picks: any PicksModel
    let router: Mac11Router
    @State private var query = ""
    /// A provider, or nil for the favorites.
    @State private var tab: String?
    @FocusState private var searching: Bool

    init(chat: ChatModel, picks: any PicksModel, router: Mac11Router) {
        self.chat = chat
        self.picks = picks
        self.router = router
        _tab = State(initialValue: chat.favorites.isEmpty ? picks.answering : nil)
    }

    private var rows: [ModelRow] { ModelRow.rows(in: chat, tab: tab, query: query).filter { picks.problem(of: $0.provider) == nil } }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 0) {
                rail
                Rectangle().fill(.mac11(.line)).frame(width: 1)
                VStack(spacing: 0) {
                    search
                    list
                }
                Rectangle().fill(.mac11(.line)).frame(width: 1)
                EffortList(picks: picks, model: chat.model(for: picks.choice)).frame(width: 160)
            }
            Rectangle().fill(.mac11(.line)).frame(height: 1)
            footer
        }
        .frame(width: 560, height: 420)
        .background(.mac11(.raise))
        .foregroundStyle(.mac11(.ink))
        .mac11(.body)
        .preferredColorScheme(.dark)
        .onAppear { searching = true }
        // Someone may have signed in since.
        .task { await chat.loadLocalProviders() }
    }

    private var rail: some View {
        VStack(spacing: 8) {
            tabButton(nil, label: "Favorites") { Image(systemName: "star") }
            ForEach(ChatModel.directProviders, id: \.self) { provider in
                tabButton(provider, label: BTLive.providerName(provider) ?? provider) { ProviderMark(provider: provider, size: 20) }
                    .overlay(alignment: .trailing) {
                        if provider == picks.answering {
                            Capsule().fill(.mac11(.ink)).frame(width: 3, height: 20).offset(x: 8)
                        }
                    }
            }
            Spacer()
        }
        .padding(8)
    }

    private func tabButton(_ value: String?, label: String, @ViewBuilder icon: () -> some View) -> some View {
        let selected = tab == value && query.isEmpty
        return Button {
            tab = value
            query = ""
        } label: {
            icon()
                .frame(width: 40, height: 40)
                .background(selected ? .mac11(.bubble) : .clear, in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(label)
        .accessibilityLabel(value == picks.answering ? "\(label), in use" : label)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private var search: some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass").foregroundStyle(.mac11(.muted))
            TextField("Search models…", text: $query)
                .textFieldStyle(.plain)
                .focused($searching)
                .onSubmit {
                    guard let first = rows.first else { return }
                    pick(first)
                    router.pickerOwnsDigits = false
                }
                .accessibilityLabel("Search all models")
        }
        .padding(12)
        .overlay(alignment: .bottom) { Rectangle().fill(.mac11(.edge)).frame(height: 1).padding(.horizontal, 12) }
    }

    private var list: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                let rows = rows
                ForEach(Array(rows.enumerated()), id: \.element.id) { index, row in line(row, number: index + 1) }
                ForEach(notes(isEmpty: rows.isEmpty), id: \.self) { note in
                    Text(note).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true).padding(12)
                }
            }
            .padding(8)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// Why models are missing from the list. A provider that couldn't be read isn't one without models.
    private func notes(isEmpty: Bool) -> [String] {
        let shown = query.isEmpty ? tab.map { [$0] } ?? [] : ChatModel.directProviders
        let gaps: [String] = shown.compactMap {
            if let problem = picks.problem(of: $0) { return problem }
            return switch chat.models(of: $0) {
            case .loading: "Loading \(BTLive.providerName($0) ?? $0)'s models…"
            case .unavailable(let why): why
            default: nil
            }
        }
        if !isEmpty || !gaps.isEmpty { return gaps }
        return [query.isEmpty && tab == nil ? "Star a model to keep it here." : "No models match."]
    }

    private func line(_ row: ModelRow, number: Int) -> some View {
        let selected = picks.choice?.provider == row.provider && picks.choice?.model == row.model.id
        let starred = chat.favorites.contains(row.id)
        return HStack(spacing: 4) {
            Button { pick(row) } label: {
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(row.model.name).mac11(.body, semibold: true).lineLimit(1)
                        HStack(spacing: 4) {
                            ProviderMark(provider: row.provider, size: 12)
                            Text(row.providerName).mac11(.small).foregroundStyle(.mac11(.muted))
                        }
                    }
                    Spacer(minLength: 0)
                    if number < 10 { Text("⌘\(number)").mac11(.small).foregroundStyle(.mac11(.muted)) }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .keyboardShortcut(number < 10 ? KeyboardShortcut(KeyEquivalent(Character("\(number)"))) : nil)
            .accessibilityAddTraits(selected ? .isSelected : [])
            Button { chat.toggleFavorite(row.id) } label: {
                Image(systemName: starred ? "star.fill" : "star")
                    .foregroundStyle(.mac11(starred ? .warn : .muted))
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(starred ? "Remove \(row.model.name) from favorites" : "Add \(row.model.name) to favorites")
        }
        .padding(8)
        .background(selected ? .mac11(.bubble) : .clear, in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
    }

    private var footer: some View {
        HStack {
            Spacer()
            Button("Manage usage") { router.open(.settings(.providers)) }
                .buttonStyle(.mac11(.ghost))
                .help("Opens Settings")
        }
        .mac11(.meta)
        .foregroundStyle(.mac11(.muted))
        .padding(.horizontal, 12)
        .padding(.vertical, 4)
    }

    /// Stays open, so the reasoning can be picked next.
    private func pick(_ row: ModelRow) { picks.pick(model: row.model.id, of: row.provider) }
}

/// How hard the picked model thinks, beside the models.
private struct EffortList: View {
    let picks: any PicksModel
    let model: RuntimeModel?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // The model may not be in the list beside this: another tab or a search is showing.
            VStack(alignment: .leading, spacing: 4) {
                Text("Effort").mac11(.body, semibold: true).accessibilityAddTraits(.isHeader)
                if let model { Text(model.name).mac11(.small).foregroundStyle(.mac11(.muted)).lineLimit(1) }
            }
            .padding(8)
            if let model, !model.efforts.isEmpty {
                line(ChatText.defaultEffort(of: model), nil)
                ForEach(model.efforts, id: \.self) { line(ChatText.effort($0), $0) }
            } else {
                Text(model == nil ? "Pick a model first." : "This model has no effort levels.")
                    .mac11(.meta).foregroundStyle(.mac11(.muted)).fixedSize(horizontal: false, vertical: true).padding(.horizontal, 8)
            }
            Spacer(minLength: 0)
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func line(_ name: String, _ effort: String?) -> some View {
        let selected = picks.choice?.effort == effort
        return Button { picks.pick(effort: effort) } label: {
            Text(name)
                .lineLimit(1)
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(selected ? .mac11(.bubble) : .clear, in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}
