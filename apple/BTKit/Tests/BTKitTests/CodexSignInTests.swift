import AppKit
import SwiftUI
import Testing
@testable import BTKit

@MainActor
struct CodexSignInTests {
    @Test func decodesProviderStatus() throws {
        let json = #"{"key":"codex","installed":true,"version":"0.175.0","signed_in":true,"account_label":"plus","status":"ready","reset_at":null,"message":null}"#
        let status = try ChatJSON.decoder.decode(ProviderStatus.self, from: Data(json.utf8))
        #expect(status.accountLabel == "plus")
        #expect(status.signedIn && status.status == "ready" && status.resetAt == nil)
    }

    @Test func decodesResetTimeAndLogin() throws {
        let status = try ChatJSON.decoder.decode(ProviderStatus.self, from: Data(
            #"{"key":"codex","installed":true,"version":null,"signed_in":true,"account_label":null,"status":"limited","reset_at":1900000000,"message":null}"#.utf8))
        #expect(status.resetAt == Date(timeIntervalSince1970: 1_900_000_000))
        let login = try ChatJSON.decoder.decode(CodexLogin.self, from: Data(
            #"{"login_id":"l1","user_code":"WXYZ-1234","verification_url":"https://auth.example.invalid/device","state":"pending","message":null}"#.utf8))
        #expect(login.loginID == "l1" && login.userCode == "WXYZ-1234")
        #expect(login.verificationURL.absoluteString == "https://auth.example.invalid/device")
    }

    @Test func aLimitedCodexIsStillSignedIn() {
        let now = Date(timeIntervalSince1970: 1_796_313_600) // 2026-12-03 16:00 UTC
        var utc = Calendar(identifier: .gregorian)
        utc.timeZone = .gmt
        let limited = Self.status("limited", reset: now.addingTimeInterval(600))
        #expect(CodexSignInControls.statusLine(limited, now: now, calendar: utc) == "Codex · limited until 4:10 PM")
        #expect(CodexSignInControls.statusLine(Self.status("limited"), now: now, calendar: utc) == "Codex · limited")
        #expect(!CodexSignInControls.offersSignIn(limited))
        // The failed sign-in's message says to start it again.
        #expect(CodexSignInControls.offersSignIn(limited, login: Self.login("failed")))
    }

    /// The server keeps "limited" over a failed check, with `signed_in` false and the check's message.
    @Test(arguments: ["error", "limited"])
    func aCodexThatIsNotSignedInOffersSignIn(status: String) {
        let checked = Self.status(status, signedIn: false, message: "Could not check Codex's status.")
        #expect(CodexSignInControls.statusLine(checked, now: .now, calendar: .current) == "Could not check Codex's status.")
        #expect(CodexSignInControls.statusLine(Self.status(status, signedIn: false), now: .now, calendar: .current) == "Signed out")
        #expect(CodexSignInControls.offersSignIn(checked))
        #expect(CodexSignInControls.offersSignIn(nil))
    }

    /// The messages are the server's, from `bt/llm/status.py`.
    @Test(arguments: [
        ("Codex is signed out. Sign in from BT's settings in the Mac app.", "Codex is signed out."),
        ("Codex is not signed in with ChatGPT. Sign in from BT's settings in the Mac app.", "Codex is not signed in with ChatGPT."),
        ("Claude is signed out. Run `claude auth login` in Terminal.", "Claude is signed out. Run `claude auth login` in Terminal."),
        ("Could not check Codex's status.", "Could not check Codex's status."),
    ])
    func settingsDropsTheHintToOpenSettings(message: String, shown: String) {
        let status = ProviderStatus(key: "codex", installed: true, version: nil, signedIn: false, accountLabel: nil,
                                    status: "error", resetAt: nil, message: message)
        #expect(status.settingsMessage == shown)
        #expect(status.message == message)
    }

    @Test func signInPollsUntilSucceeded() async {
        let api = FakeSignInAPI()
        api.polls = [Self.login("pending"), Self.login("succeeded")]
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1))
        await model.signIn()
        #expect(model.login?.state == "succeeded")
        #expect(api.providerCalls == 1)
        #expect(model.codex?.status == "ready")
    }

    @Test func secondSignInDoesNotStartASecondPoll() async {
        let api = FakeSignInAPI()
        api.polls = [Self.login("pending"), Self.login("succeeded")]
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1))
        async let first: Void = model.signIn()
        async let second: Void = model.signIn()
        _ = await (first, second)
        #expect(api.starts == 1)
    }

    @Test func cancelClearsPendingLogin() async {
        let api = FakeSignInAPI()
        let model = CodexSignInModel(api: api, pollInterval: .seconds(60))
        let signingIn = Task { await model.signIn() }
        while model.login == nil { await Task.yield() }
        await model.cancel()
        await signingIn.value
        #expect(api.cancels == 1)
        #expect(model.login?.state == "failed")
    }

    @Test func serverErrorShowsMessage() async {
        let api = FakeSignInAPI()
        api.startError = ChatServerError(status: 503, body: Data(#"{"detail":"Could not start the Codex sign-in."}"#.utf8))
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1))
        await model.signIn()
        #expect(model.error == "Could not start the Codex sign-in.")
        #expect(model.login == nil)
    }

    // MARK: The limit's reset time, with Settings open

    @Test func fetchesAgainOnceTheLimitResets() async throws {
        let api = FakeSignInAPI()
        api.limit = .init(resetsIn: 1, answers: 1)
        let model = CodexSignInModel(api: api)
        var shared = 0
        let window = Self.show(model, api) { shared += 1 }
        defer { window.close() }
        try await eventually { model.codex?.status == "ready" && shared == 1 }
        // Ready now, so there is nothing left to wait for.
        try await Task.sleep(for: .seconds(6))
        #expect(api.providerCalls == 2 && shared == 1)
    }

    /// The server's clock can be behind, and the network can still be down after sleep.
    @Test(arguments: [false, true])
    func checksAgainWhenTheFirstCheckDoesNotHelp(fails: Bool) async throws {
        let api = FakeSignInAPI()
        api.limit = .init(resetsIn: 1, answers: 2, lastFails: fails)
        let model = CodexSignInModel(api: api)
        let window = Self.show(model, api)
        defer { window.close() }
        try await eventually { model.codex?.status == "ready" }
        #expect(api.providerCalls == 3 && model.error == nil)
    }

    @Test(arguments: [-60, nil] as [TimeInterval?])
    func aPastOrMissingResetTimeIsNotWaitedFor(reset: TimeInterval?) async throws {
        let api = FakeSignInAPI()
        api.limit = .init(resetsIn: reset, answers: 50)
        let window = Self.show(CodexSignInModel(api: api), api)
        defer { window.close() }
        try await eventually { api.providerCalls == 1 }
        try await Task.sleep(for: .seconds(3))
        #expect(api.providerCalls == 1)
    }

    @Test func closingSettingsStopsTheWait() async throws {
        let api = FakeSignInAPI()
        api.limit = .init(resetsIn: 1, answers: 1)
        let model = CodexSignInModel(api: api)
        let window = Self.show(model, api)
        try await eventually { model.codex != nil }
        try await Task.sleep(for: .milliseconds(100))
        // The Settings scene removes its view on close; a bare NSWindow keeps it.
        window.contentView = nil
        window.close()
        try await Task.sleep(for: .seconds(3))
        #expect(api.providerCalls == 1)
    }

    @Test func aPendingSignInCarriesOnPastTheReset() async throws {
        let api = FakeSignInAPI()
        api.limit = .init(resetsIn: 1, answers: 1)
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(5))
        let window = Self.show(model, api)
        defer { window.close() }
        let signingIn = Task { await model.signIn() }
        try await eventually { model.codex?.status == "ready" }
        #expect(model.isPending)
        api.polls = [Self.login("succeeded")]
        await signingIn.value
        #expect(model.login?.state == "succeeded")
    }

    private static func show(_ model: CodexSignInModel, _ api: FakeSignInAPI, onSignIn: @escaping () -> Void = {}) -> NSWindow {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 400, height: 200), styleMask: [.titled, .closable], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: CodexSignInControls(api: api, model: model, onSignIn: { onSignIn() }))
        window.orderBack(nil)
        return window
    }

    private static func status(_ status: String, signedIn: Bool = true, reset: Date? = nil, message: String? = nil) -> ProviderStatus {
        ProviderStatus(key: "codex", installed: true, version: nil, signedIn: signedIn, accountLabel: "plus",
                       status: status, resetAt: reset, message: message)
    }

    nonisolated static func login(_ state: String) -> CodexLogin {
        CodexLogin(loginID: "l1", userCode: "WXYZ-1234", verificationURL: URL(string: "https://auth.example.invalid/device")!,
                   state: state, message: state == "failed" ? "Sign-in was cancelled." : nil)
    }
}

private final class FakeSignInAPI: CodexSignInAPI, @unchecked Sendable {
    /// "limited" for the first `answers` status checks, then "ready".
    struct Limit {
        var resetsIn: TimeInterval?
        var answers: Int
        var lastFails = false
    }

    private var reset: Date?
    var polls: [CodexLogin] = []
    var limit: Limit?
    var startError: Error?
    var starts = 0
    var cancels = 0
    var providerCalls = 0

    func providers() async throws -> [ProviderStatus] {
        providerCalls += 1
        if let limit, providerCalls <= limit.answers {
            if limit.lastFails, providerCalls == limit.answers { throw URLError(.notConnectedToInternet) }
            // Counted from the first answer, so a slow start can't use it up.
            if providerCalls == 1 { reset = limit.resetsIn.map { .now + $0 } }
            return [ProviderStatus(key: "codex", installed: true, version: "0.175.0", signedIn: true,
                                   accountLabel: "plus", status: "limited", resetAt: reset, message: nil)]
        }
        return [ProviderStatus(key: "codex", installed: true, version: "0.175.0", signedIn: true,
                               accountLabel: "plus", status: "ready", resetAt: nil, message: nil)]
    }

    func startCodexLogin() async throws -> CodexLogin {
        starts += 1
        await Task.yield()
        if let startError { throw startError }
        return CodexSignInTests.login("pending")
    }

    func codexLogin() async throws -> CodexLogin {
        polls.isEmpty ? CodexSignInTests.login("pending") : polls.removeFirst()
    }

    func cancelCodexLogin() async throws -> CodexLogin {
        cancels += 1
        return CodexSignInTests.login("failed")
    }
}
