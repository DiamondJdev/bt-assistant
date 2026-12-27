import AppKit
import SwiftUI

/// The BT server address, shared with the chat pane through `@AppStorage`.
public struct ChatSettingsView: View {
    @AppStorage("serverAddress") private var serverAddress = ""
    @AppStorage(RuntimeProfile.remoteHubKey) private var allowRemoteHub = false
    /// The address once typing paused. Half an address can be another server's.
    @State private var typed: String?
    private let isDev: Bool
    /// This Mac's own sign-in. Nil in a build that only talks to the server.
    private let local: (any CodexSignInAPI)?

    public init(isDev: Bool = false, local: (any CodexSignInAPI)? = nil) {
        self.isDev = isDev
        self.local = local
    }

    public var body: some View {
        Form {
            TextField("Server address", text: $serverAddress, prompt: Text("https://bt.example.ts.net"))
                .autocorrectionDisabled()
            if isDev {
                Toggle("Allow a server that isn't on this Mac", isOn: $allowRemoteHub)
            }
            if let endpoints = ChatEndpoints(serverAddress: serverAddress) {
                let title = local == nil ? "Codex" : "Codex on the server"
                if typed == serverAddress {
                    CodexSignInSection(title: title, api: URLSessionChatAPI(endpoints: endpoints)).id(serverAddress)
                } else {
                    Section(title) { Text("Checking Codex…").font(.inter(13)).foregroundStyle(Color.btMuted) }
                }
            } else {
                Text(isDev && !allowRemoteHub
                    ? "BT Dev only connects to this Mac. Use an address like http://127.0.0.1:8081, or allow other servers above."
                    : "Enter a full address starting with https://")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            if let local {
                CodexSignInSection(title: "Codex on this Mac", api: local)
            }
        }
        .padding()
        .frame(width: 420)
        .task(id: serverAddress) {
            // As long as `BTServerAddressSync` waits. The saved address needs no wait.
            if typed != nil { guard (try? await Task.sleep(for: .milliseconds(700))) != nil else { return } }
            typed = serverAddress
        }
    }
}

/// Codex's status and device-code sign-in.
struct CodexSignInSection: View {
    let title: String
    let api: any CodexSignInAPI

    var body: some View {
        Section(title) { CodexSignInControls(api: api) }
    }
}

struct CodexSignInControls: View {
    @State private var model: CodexSignInModel
    let onSignIn: () async -> Void

    init(api: any CodexSignInAPI, model: CodexSignInModel? = nil, onSignIn: @escaping () async -> Void = {}) {
        self.onSignIn = onSignIn
        _model = State(initialValue: model ?? CodexSignInModel(api: api))
    }

    var body: some View {
        Group {
            Text(statusLine)
                .font(.inter(13))
                .fixedSize(horizontal: false, vertical: true)
                .foregroundStyle(Color.btMuted)
                .modifier(CodexSignInUpkeep(model: model, onSignIn: onSignIn))
            if let login = model.login, model.isPending {
                Text(login.userCode)
                    .font(.mono(28, .medium))
                    .foregroundStyle(Color.btInk)
                    .textSelection(.enabled)
                HStack {
                    action("Copy code") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(login.userCode, forType: .string)
                    }
                    Link(destination: login.verificationURL) {
                        Text("Open sign-in page").font(.inter(13, .medium)).foregroundStyle(Color.btAccentText)
                    }
                    Spacer()
                    action("Cancel") { Task { await model.cancel() } }
                }
            } else if Self.offersSignIn(model.codex, login: model.login) {
                action("Sign in", primary: true) {
                    Task {
                        await model.signIn()
                        await onSignIn()
                    }
                }
            }
            if let message = model.login?.state == "failed" ? model.login?.message : nil {
                error(message)
            }
            if let message = model.error {
                error(message)
            }
        }
    }

    private func action(_ label: String, primary: Bool = false, perform: @escaping () -> Void) -> some View {
        Button(label, action: perform).buttonStyle(.pill(primary ? .cta : .secondary, size: .small))
    }

    private func error(_ message: String) -> some View {
        Text(message).font(.inter(12)).foregroundStyle(Color.btAccentText)
    }

    private var statusLine: String {
        guard let codex = model.codex else { return model.error == nil ? "Checking Codex…" : "Codex status unavailable" }
        return Self.statusLine(codex, now: .now, calendar: .current)
    }

    static func offersSignIn(_ codex: ProviderStatus?, login: CodexLogin? = nil) -> Bool {
        guard let codex else { return true }
        guard codex.installed else { return false }
        return codex.status != "ready" && (!isLimited(codex) || login?.state == "failed")
    }

    /// Signed in, but out of usage. The server also says "limited" when it can't confirm the sign-in; that still needs one.
    private static func isLimited(_ codex: ProviderStatus) -> Bool {
        codex.status == "limited" && codex.signedIn
    }

    static func statusLine(_ codex: ProviderStatus, now: Date, calendar: Calendar) -> String {
        if isLimited(codex) { return BTLive.optionLabel(codex, now: now, calendar: calendar) }
        if codex.status == "ready" {
            return ["Signed in", codex.accountLabel].compactMap { $0 }.joined(separator: " · ")
        }
        return codex.settingsMessage ?? "Signed out"
    }
}

/// Keeps a sign-in's status right while it's on screen. For one view, not a `Group`, which would run it for each child.
struct CodexSignInUpkeep: ViewModifier {
    let model: CodexSignInModel
    /// Codex's status as the rest of the screen shows it. Without one, the model's own counts.
    var known: ProviderStatus?
    let onSignIn: () async -> Void

    func body(content: Content) -> some View {
        content
            .task { await model.refresh() }
            .modifier(RefreshAfterReset(resetAt: (known ?? model.codex)?.resetAt) {
                await model.refresh()
                await onSignIn()
            })
            .onDisappear { model.stop() }
            // The settings window keeps this model while it's closed.
            .task { if await model.resume() { await onSignIn() } }
    }
}

/// Checks a provider again once a limit on screen has reset.
struct RefreshAfterReset: ViewModifier {
    let resetAt: Date?
    let refresh: () async -> Void

    func body(content: Content) -> some View {
        content.task(id: resetAt) { await refreshAfterReset() }
    }

    /// A limit can reset between the answer and this screen showing it, which still needs a check.
    private static let justReset: TimeInterval = 30

    /// Waits out the limit on screen, then checks until it's gone, a few times at most. A reset time long past isn't waited for.
    private func refreshAfterReset() async {
        guard let wait = resetAt?.timeIntervalSinceNow, wait > -Self.justReset else { return }
        // More than one check, for a server clock behind this one or a network still down after sleep.
        for delay in [max(wait, 0) + 1, 5, 30, 60] {
            // A new reset time, or closing Settings, cancels this.
            // On a busy Mac the wait can be over before this hears of the cancel, so that's checked too.
            guard (try? await Task.sleep(for: .seconds(delay))) != nil, !Task.isCancelled else { return }
            // Its own task, so the first call's new reset time can't cancel the second.
            await Task { await refresh() }.value
        }
    }
}
