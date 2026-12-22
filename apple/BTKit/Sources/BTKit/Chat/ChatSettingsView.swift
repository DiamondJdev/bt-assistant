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

/// Codex's status, and the device-code sign-in: the code to type and the page to type it on.
struct CodexSignInSection: View {
    @State private var model: CodexSignInModel

    private let title: String

    init(title: String, api: CodexSignInAPI) {
        self.title = title
        _model = State(initialValue: CodexSignInModel(api: api))
    }

    var body: some View {
        Section(title) {
            Text(statusLine)
                .font(.inter(13))
                .fixedSize(horizontal: false, vertical: true)
                .foregroundStyle(Color.btMuted)
            if let login = model.login, model.isPending {
                Text(login.userCode)
                    .font(.mono(28, .medium))
                    .foregroundStyle(Color.btInk)
                    .textSelection(.enabled)
                HStack {
                    Button("Copy code") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(login.userCode, forType: .string)
                    }
                    .buttonStyle(.pill(.secondary, size: .small))
                    Link("Open sign-in page", destination: login.verificationURL)
                        .font(.inter(13, .medium))
                        .foregroundStyle(Color.btAccentText)
                    Spacer()
                    Button("Cancel") { Task { await model.cancel() } }
                        .buttonStyle(.pill(.secondary, size: .small))
                }
            } else if model.codex?.status != "ready" {
                Button("Sign in") { Task { await model.signIn() } }
                    .buttonStyle(.pill(.cta, size: .small))
            }
            if let message = model.login?.state == "failed" ? model.login?.message : nil {
                Text(message).font(.inter(12)).foregroundStyle(Color.btAccentText)
            }
            if let error = model.error {
                Text(error).font(.inter(12)).foregroundStyle(Color.btAccentText)
            }
        }
        .task { await model.refresh() }
        .onDisappear { model.stop() }
    }

    private var statusLine: String {
        guard let codex = model.codex else { return "Checking…" }
        if codex.status == "ready" {
            return ["Signed in", codex.accountLabel].compactMap { $0 }.joined(separator: " · ")
        }
        return codex.message ?? "Signed out"
    }
}
