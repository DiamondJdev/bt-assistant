import AppKit
import SwiftUI

/// The BT server address, shared with the chat pane through `@AppStorage`.
public struct ChatSettingsView: View {
    @AppStorage("serverAddress") private var serverAddress = ""
    @AppStorage(RuntimeProfile.remoteHubKey) private var allowRemoteHub = false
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
                CodexSignInSection(title: local == nil ? "Codex" : "Codex on the server", api: URLSessionChatAPI(endpoints: endpoints))
                    .id(serverAddress)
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
    let mac11: Bool
    /// Codex's status as the rest of the screen shows it. Without one, this asks for its own.
    let known: ProviderStatus?
    let onSignIn: () async -> Void

    init(api: any CodexSignInAPI, mac11: Bool = false, known: ProviderStatus? = nil, model: CodexSignInModel? = nil, onSignIn: @escaping () async -> Void = {}) {
        self.mac11 = mac11
        self.known = known
        self.onSignIn = onSignIn
        _model = State(initialValue: model ?? CodexSignInModel(api: api))
    }

    var body: some View {
        Group {
            Text(statusLine)
                .font(mac11 ? nil : .inter(13))
                .fixedSize(horizontal: false, vertical: true)
                .foregroundStyle(mac11 ? Color.mac11(.muted) : Color.btMuted)
                .task { await model.refresh() }
                .task(id: codex?.resetAt) { await refreshAfterReset() }
                .onDisappear { model.stop() }
                // The settings window keeps this model while it's closed.
                .task { if await model.resume() { await onSignIn() } }
            if let login = model.login, model.isPending {
                Text(login.userCode)
                    .font(.mono(28, .medium))
                    .foregroundStyle(mac11 ? Color.mac11(.ink) : Color.btInk)
                    .textSelection(.enabled)
                HStack {
                    action("Copy code") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(login.userCode, forType: .string)
                    }
                    Link(destination: login.verificationURL) {
                        Text("Open sign-in page")
                            .font(mac11 ? nil : .inter(13, .medium))
                            .underline(mac11)
                            .foregroundStyle(mac11 ? Color.mac11(.ink) : Color.btAccentText)
                    }
                    Spacer()
                    action("Cancel") { Task { await model.cancel() } }
                }
            } else if Self.offersSignIn(codex, login: model.login) {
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

    @ViewBuilder private func action(_ label: String, primary: Bool = false, perform: @escaping () -> Void) -> some View {
        if mac11 {
            Button(label, action: perform).buttonStyle(.mac11(primary ? .primary : .secondary))
        } else {
            Button(label, action: perform).buttonStyle(.pill(primary ? .cta : .secondary, size: .small))
        }
    }

    private func error(_ message: String) -> some View {
        Text(message)
            .font(mac11 ? nil : .inter(12))
            .foregroundStyle(mac11 ? Color.mac11(.warn) : Color.btAccentText)
    }

    /// The status on screen.
    private var codex: ProviderStatus? { known ?? model.codex }

    /// A limit can reset between the answer and this screen showing it, which still needs a check.
    private static let justReset: TimeInterval = 30

    /// Waits out the limit on screen, then checks until it's gone, a few times at most. A reset time long past isn't waited for.
    private func refreshAfterReset() async {
        guard let wait = codex?.resetAt?.timeIntervalSinceNow, wait > -Self.justReset else { return }
        // More than one check, for a server clock behind this one or a network still down after sleep.
        for delay in [max(wait, 0) + 1, 5, 30, 60] {
            // A new reset time, or closing Settings, cancels this.
            guard (try? await Task.sleep(for: .seconds(delay))) != nil else { return }
            // Its own task, so the first call's new reset time can't cancel the second.
            await Task {
                await model.refresh()
                await onSignIn()
            }.value
        }
    }

    private var statusLine: String {
        guard let codex else { return model.error == nil ? "Checking Codex…" : "Codex status unavailable" }
        return Self.statusLine(codex, now: .now, calendar: .current)
    }

    static func offersSignIn(_ codex: ProviderStatus?, login: CodexLogin? = nil) -> Bool {
        guard let codex else { return true }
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
