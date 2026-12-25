import SwiftUI

/// Settings › Providers: each subscription's status and usage on this Mac, then both on BT's server.
struct Mac11ProviderSettings: View {
    let chat: ChatModel
    let local: (any CodexSignInAPI)?
    let serverAddress: String
    @State private var isRefreshing = false
    /// Goes up with each refresh, so the server's section checks again too.
    @State private var refreshes = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Mac11SectionTitle(title: "On this Mac") {
                Button { refresh() } label: { Image(systemName: "arrow.clockwise") }
                    .buttonStyle(.mac11(.ghost))
                    .padding(.trailing, -8)  // the icon lines up with the cards, not its hover fill
                    .disabled(isRefreshing)
                    .help("Refresh provider status")
                    .accessibilityLabel("Refresh provider status")
            }
            VStack(alignment: .leading, spacing: 24) {
                ForEach(ChatModel.directProviders, id: \.self) { provider($0) }
            }
        }
        .task {
            await chat.loadLocalProviders()
            // That shows what's known, and may start a usage read. Not a refresh, which also clears a refused sign-in.
            for wait in [2, 5] {
                guard (try? await Task.sleep(for: .seconds(wait))) != nil else { return }
                await chat.loadLocalProviders()
            }
        }
        if let endpoints = ChatEndpoints(serverAddress: serverAddress) {
            ServerProviders(api: URLSessionChatAPI(endpoints: endpoints), refreshes: refreshes).id(endpoints.providersURL)
        } else {
            Mac11Section("On BT's server") { Mac11NoteRow(text: Mac11Settings.serverSignInProblem(address: serverAddress)) }
        }
    }

    private func refresh() {
        isRefreshing = true
        refreshes += 1
        Task {
            await chat.loadLocalProviders(refresh: true)
            isRefreshing = false
        }
    }

    private func provider(_ key: String) -> some View {
        let state = chat.runtimes[key]
        // Readings go out of date while they're on screen.
        return VStack(alignment: .leading, spacing: 8) {
            TimelineView(.everyMinute) { _ in
                let summary = ProviderSummary(state.map(Self.status), now: Date(), calendar: .current)
                if key == "codex", let local {
                    CodexProviderRow(api: local, summary: summary, known: state?.value?.status, isCard: false, refreshes: refreshes, onSignIn: { await chat.loadLocalProviders() })
                } else {
                    ProviderRow(provider: key, summary: summary).padding(.horizontal, 4)
                        .modifier(RefreshAfterReset(resetAt: state?.value?.status.resetAt) { await chat.loadLocalProviders() })
                }
            }
            TimelineView(.everyMinute) { _ in
                VStack(spacing: 8) {
                    let limits = UsageCardState.limits(of: state?.value?.capabilities)
                    ForEach(limits, id: \.title) { limit in
                        UsageCard(provider: key, title: limit.title, state: UsageCardState(limit.reading, now: Date(), calendar: .current))
                            .modifier(RefreshAfterReset(resetAt: limit.reading?.resetsAt) { await chat.loadLocalProviders() })
                    }
                    if limits.isEmpty { Mac11Section { Mac11NoteRow(text: state == nil || state == .loading ? "Checking usage…" : "Usage not reported") } }
                }
            }
        }
    }

    private static func status(_ state: SourceState<RuntimeReport>) -> SourceState<ProviderStatus> {
        switch state {
        case .loading: .loading
        case .available(let report): .available(report.status)
        case .stale(let report): .stale(report.status)
        case .unavailable(let reason): .unavailable(reason)
        case .denied(let reason): .denied(reason)
        }
    }
}

/// Both subscriptions as BT's server reports them.
private struct ServerProviders: View {
    let api: any CodexSignInAPI
    let refreshes: Int
    @State private var model: CodexSignInModel

    init(api: any CodexSignInAPI, refreshes: Int) {
        self.api = api
        self.refreshes = refreshes
        _model = State(initialValue: CodexSignInModel(api: api))
    }

    var body: some View {
        Mac11Section("On BT's server", footer: "BT uses your subscriptions, never API keys.") {
            TimelineView(.everyMinute) { _ in
                VStack(spacing: 0) {
                    Mac11Row { ProviderRow(provider: "claude", summary: summary("claude")) }
                        .modifier(RefreshAfterReset(resetAt: model.providers.first { $0.key == "claude" }?.resetAt) { await model.refresh() })
                    CodexProviderRow(api: api, model: model, summary: summary("codex"), isCard: true, refreshes: refreshes)
                }
            }
        }
    }

    private func summary(_ key: String) -> ProviderSummary {
        let state: SourceState<ProviderStatus>? = if let status = model.providers.first(where: { $0.key == key }) {
            model.statusError == nil ? .available(status) : .stale(status)
        } else {
            model.statusError.map { .unavailable($0) }
        }
        return ProviderSummary(state, now: Date(), calendar: .current)
    }
}

/// The logo, the name, what's known, and the status. `action` takes the status's place when there's something to do.
private struct ProviderRow<Action: View>: View {
    let provider: String
    let summary: ProviderSummary
    @ViewBuilder let action: Action

    var body: some View {
        HStack(spacing: 12) {
            ProviderMark(provider: provider, size: 20)
            VStack(alignment: .leading, spacing: 2) {
                Text(BTLive.providerName(provider) ?? provider).mac11(.read, semibold: true)
                if let detail = summary.detail {
                    // Some name a command to run, in backticks.
                    Text((try? AttributedString(markdown: detail)) ?? AttributedString(detail))
                        .mac11(.small).foregroundStyle(.mac11(.muted))
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 0)
            Mac11Status(label: summary.label, hue: summary.hue).fixedSize()
            action
        }
        .accessibilityElement(children: .contain)
    }
}

extension ProviderRow where Action == EmptyView {
    init(provider: String, summary: ProviderSummary) {
        self.init(provider: provider, summary: summary) { EmptyView() }
    }
}

/// Codex's row, with the device-code sign-in under it while there is one.
private struct CodexProviderRow: View {
    @State private var model: CodexSignInModel
    let summary: ProviderSummary
    let known: ProviderStatus?
    /// In a group with other rows, or on its own above the usage cards.
    let isCard: Bool
    /// Goes up when the owner asks for a new check.
    let refreshes: Int
    let onSignIn: () async -> Void

    init(
        api: any CodexSignInAPI, model: CodexSignInModel? = nil, summary: ProviderSummary, known: ProviderStatus? = nil, isCard: Bool, refreshes: Int,
        onSignIn: @escaping () async -> Void = {}
    ) {
        _model = State(initialValue: model ?? CodexSignInModel(api: api))
        self.summary = summary
        self.known = known
        self.isCard = isCard
        self.refreshes = refreshes
        self.onSignIn = onSignIn
    }

    var body: some View {
        VStack(alignment: .leading, spacing: isCard ? 0 : 8) {
            if isCard { Mac11Row { row } } else { row.padding(.horizontal, 4) }
            if let login = model.login, model.isPending {
                boxed { pending(login) }
            }
            if let problem = model.error ?? (model.login?.state == "failed" ? model.login?.message : nil), problem != summary.detail {
                boxed { Mac11NoteRow(text: problem, hue: .warn) }
            }
        }
        .modifier(CodexSignInUpkeep(model: model, known: known, onSignIn: onSignIn))
        .onChange(of: refreshes) { Task { await model.refresh(checkAgain: true) } }
    }

    @ViewBuilder private func boxed(@ViewBuilder _ content: () -> some View) -> some View {
        if isCard { content() } else { Mac11Section { content() } }
    }

    private var status: ProviderStatus? { known ?? model.codex }

    private var row: some View {
        ProviderRow(provider: "codex", summary: summary) {
            // Not while the first check is out.
            if !model.isPending, status != nil || model.error != nil, CodexSignInControls.offersSignIn(status, login: model.login) {
                Button("Sign in…") {
                    Task {
                        await model.signIn()
                        await onSignIn()
                    }
                }
                .buttonStyle(.mac11(.secondary))
            }
        }
    }

    private func pending(_ login: CodexLogin) -> some View {
        Mac11Row {
            VStack(alignment: .leading, spacing: 2) {
                Text(login.userCode).font(.mono(22, .medium)).textSelection(.enabled)
                Text("Enter this code on the sign-in page.").mac11(.small).foregroundStyle(.mac11(.muted))
            }
            Spacer(minLength: 0)
            Button("Cancel") { Task { await model.cancel() } }.buttonStyle(.mac11(.ghost))
            Button("Copy code") {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(login.userCode, forType: .string)
            }
            .buttonStyle(.mac11(.secondary))
            Button("Open sign-in page") { NSWorkspace.shared.open(login.verificationURL) }.buttonStyle(.mac11(.primary))
        }
    }
}

/// How much of one limit is used, how much of its time has passed (the marker), and when it resets.
struct UsageCard: View {
    let provider: String
    let title: String
    let state: UsageCardState

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.l, style: .continuous)
        HStack(spacing: 16) {
            VStack(alignment: .leading, spacing: 4) {
                Text(title).mac11(.meta).lineLimit(1)
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    if let percent = state.percent { Text(percent).mac11(.large).foregroundStyle(.mac11(.ink)) }
                    Text(state.caption).mac11(.meta).lineLimit(state.percent == nil ? 2 : 1)
                    if let pace = state.pace { Image(systemName: pace == .ahead ? "arrow.up.right" : "arrow.down.right").mac11(.small) }
                }
                .foregroundStyle(.mac11(.muted))
            }
            .foregroundStyle(.mac11(.ink))
            .frame(width: 168, alignment: .leading)
            bar
        }
        .padding(16)
        .background(.mac11(.panel), in: shape)
        .overlay(shape.strokeBorder(.mac11(.line)))
        .help(paceNote ?? "")
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(BTLive.providerName(provider) ?? provider), \(title)")
        .accessibilityValue([[state.percent, state.caption].compactMap { $0 }.joined(separator: " "), state.resetsIn.map { "resets in \($0)" }, paceNote].compactMap { $0 }.joined(separator: ", "))
    }

    private var paceNote: String? {
        guard let pace = state.pace, let elapsed = state.elapsed else { return nil }
        return "\(BTFormat.percent(elapsed)) of the time has passed, so you're using it \(pace == .ahead ? "faster" : "slower") than it resets"
    }

    private func markerX(_ elapsed: Double, in width: CGFloat) -> CGFloat { (width - 6) * elapsed }

    /// The time left sits at the right end, or left of the marker when that's where the marker is.
    private func chipInset(in width: CGFloat) -> CGFloat {
        let widestChip: CGFloat = 84
        guard let elapsed = state.elapsed, markerX(elapsed, in: width) > width - widestChip else { return 6 }
        return width - markerX(elapsed, in: width) + 6
    }

    private var bar: some View {
        let hue = state.isHigh ? Color.mac11(.warn) : ProviderMark.color(of: provider)
        return GeometryReader { space in
            ZStack(alignment: .leading) {
                Rectangle().fill(.mac11(.bubble))
                if let fraction = state.fraction {
                    ZStack {
                        Rectangle().fill(hue.opacity(0.4))
                        Hatch().stroke(hue.opacity(0.35), lineWidth: 1.5)
                    }
                    .frame(width: space.size.width * fraction)
                    .clipShape(RoundedRectangle(cornerRadius: Mac11.Radius.s, style: .continuous))
                }
                if let elapsed = state.elapsed {
                    Rectangle().fill(.mac11(.ink)).frame(width: 2, height: 26)
                        .padding(.horizontal, 2)
                        .frame(height: 32)
                        .background(.mac11(.panel))
                        .offset(x: markerX(elapsed, in: space.size.width))
                }
                if let resetsIn = state.resetsIn {
                    HStack(spacing: 4) {
                        Image(systemName: "arrow.clockwise")
                        Text(resetsIn)
                    }
                    .mac11(.small)
                    .fixedSize()
                    .padding(.horizontal, 6)
                    .frame(height: 20)
                    .background(.mac11(.panel), in: RoundedRectangle(cornerRadius: Mac11.Radius.s, style: .continuous))
                    .frame(maxWidth: .infinity, alignment: .trailing)
                    .padding(.trailing, chipInset(in: space.size.width))
                }
            }
        }
        .frame(height: 32)
        .clipShape(RoundedRectangle(cornerRadius: Mac11.Radius.s, style: .continuous))
    }
}

/// Diagonal lines, 6pt apart.
private struct Hatch: Shape {
    func path(in rect: CGRect) -> Path {
        Path { path in
            for x in stride(from: rect.minX - rect.height, to: rect.maxX, by: 6) {
                path.move(to: CGPoint(x: x, y: rect.maxY))
                path.addLine(to: CGPoint(x: x + rect.height, y: rect.minY))
            }
        }
    }
}
