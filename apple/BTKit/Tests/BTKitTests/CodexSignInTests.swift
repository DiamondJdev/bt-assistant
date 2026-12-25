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

    @Test func signInSurvivesAFailedPoll() async {
        let api = FakeSignInAPI()
        api.failedPolls = 1
        api.polls = [Self.login("pending"), Self.login("succeeded")]
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1))
        await model.signIn()
        #expect(model.login?.state == "succeeded")
        #expect(model.error == nil)
    }

    /// The status check answers here, and must not hide why the sign-in ended.
    @Test func signInGivesUpWithAnErrorAndCanStartAgain() async {
        let api = FakeSignInAPI()
        api.failedPolls = .max
        api.codexStatus = "error"
        api.signedIn = false
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1), retryFor: .milliseconds(20))
        await model.signIn()
        #expect(!model.isPending)
        #expect(model.error == "Could not reach the BT server.")

        api.failedPolls = 0
        api.polls = [Self.login("succeeded")]
        await model.signIn()
        #expect(api.starts == 2)
        #expect(model.login?.state == "succeeded")
        #expect(model.error == nil)
    }

    @Test(arguments: [true, false])
    func pollingEndsAtOnceWhilePollsFail(cancelling: Bool) async throws {
        let api = FakeSignInAPI()
        api.failedPolls = .max
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1))
        let signingIn = Task { await model.signIn() }
        try await eventually { api.pollCalls >= 2 }
        if cancelling { await model.cancel() } else { model.stop() }
        await signingIn.value
        let calls = api.pollCalls
        try await Task.sleep(for: .milliseconds(20))
        #expect(api.pollCalls == calls)
        #expect(model.login?.state == (cancelling ? "failed" : "pending"))
        if cancelling { #expect(model.error == nil) }
    }

    /// The account can be at its usage limit, so its status isn't "ready".
    @Test func signingInAgainFindsASignInFinishedDuringTheOutage() async {
        let api = FakeSignInAPI()
        api.failedPolls = .max
        api.providersError = CocoaError(.featureUnsupported)
        api.codexStatus = "limited"
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1), retryFor: .zero)
        await model.signIn()
        #expect(model.login == nil && model.error != nil)

        api.providersError = nil
        await model.signIn()
        #expect(api.starts == 1)
        #expect(model.codex?.signedIn == true && model.error == nil)
    }

    @Test func givingUpShowsNoErrorWhenTheAccountIsSignedIn() async {
        let api = FakeSignInAPI()
        api.failedPolls = .max
        api.codexStatus = "limited"
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1), retryFor: .zero)
        await model.signIn()
        #expect(model.login == nil && model.error == nil)
    }

    @Test func failedCancelShowsAnErrorAndOffersSignInAgain() async throws {
        let api = FakeSignInAPI()
        api.cancelError = CocoaError(.featureUnsupported)
        let model = CodexSignInModel(api: api, pollInterval: .seconds(60))
        let signingIn = Task { await model.signIn() }
        try await eventually { model.isPending }
        await model.cancel()
        await signingIn.value
        #expect(!model.isPending)
        #expect(model.error == "Could not reach the BT server.")
    }

    @Test func stopWhileStartingPreventsPolling() async throws {
        let api = FakeSignInAPI()
        api.polls = [Self.login("succeeded")]
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1))
        api.onStart = { await model.stop() }
        await model.signIn()
        #expect(api.starts == 1 && api.pollCalls == 0)
    }

    /// The server restarted and lost the sign-in, so the code is dead.
    @Test func aSignInTheServerForgotEndsAtOnce() async {
        let api = FakeSignInAPI()
        api.failedPolls = 1
        api.pollError = ChatServerError(status: 404, body: Data(#"{"detail":"No Codex sign-in has been started."}"#.utf8))
        api.polls = [Self.login("succeeded")]
        api.signedIn = false
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1))
        await model.signIn()
        #expect(api.pollCalls == 1 && model.login == nil)
        #expect(model.error == "No Codex sign-in has been started.")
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

    /// Claude's row on the same screen comes from the same answer, which was fine.
    @Test func aFailedSignInDoesNotMakeTheStatusesOld() async {
        let api = FakeSignInAPI()
        let model = CodexSignInModel(api: api)
        await model.refresh()
        api.startError = ChatServerError(status: 503, body: Data())
        await model.signIn()
        #expect(model.error != nil && model.statusError == nil)
        api.providersError = URLError(.notConnectedToInternet)
        await model.refresh()
        #expect(model.statusError != nil)
        api.providersError = nil
        await model.refresh()
        #expect(model.statusError == nil)
    }

    @Test func noSignInWithoutTheCLI() {
        let missing = ProviderStatus(key: "codex", installed: false, version: nil, signedIn: false, accountLabel: nil, status: "error", resetAt: nil, message: nil)
        #expect(!CodexSignInControls.offersSignIn(missing))
    }

    @Test func onlyARefreshAsksTheServerToCheckAgain() {
        let endpoints = ChatEndpoints(serverAddress: "http://127.0.0.1:8081")
        #expect(endpoints?.providersURL(refresh: true).absoluteString == "http://127.0.0.1:8081/providers?refresh=true")
        #expect(endpoints?.providersURL(refresh: false) == endpoints?.providersURL)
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

    /// A busy Mac can take longer to show the answer than the limit had left.
    @Test func aLimitThatResetsBeforeItIsShownIsCheckedAgain() async throws {
        let api = FakeSignInAPI()
        api.limit = .init(resetsIn: -5, answers: 1)
        let model = CodexSignInModel(api: api)
        let window = Self.show(model, api)
        defer { window.close() }
        try await eventually { model.codex?.status == "ready" }
        #expect(api.providerCalls == 2)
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
        // A check that began before the close can still be on its way.
        try await Task.sleep(for: .milliseconds(100))
        let calls = api.providerCalls
        try await Task.sleep(for: .seconds(3))
        #expect(api.providerCalls == calls)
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
    var failedPolls = 0
    var pollCalls = 0
    var pollError: Error = CocoaError(.featureUnsupported)
    var providersError: Error?
    var cancelError: Error?
    var onStart: () async -> Void = {}
    var codexStatus = "ready"
    var signedIn = true
    var starts = 0
    var cancels = 0
    var providerCalls = 0

    func providers() async throws -> [ProviderStatus] {
        providerCalls += 1
        if let providersError { throw providersError }
        if let limit, providerCalls <= limit.answers {
            if limit.lastFails, providerCalls == limit.answers { throw URLError(.notConnectedToInternet) }
            // Counted from the first answer, so a slow start can't use it up.
            if providerCalls == 1 { reset = limit.resetsIn.map { .now + $0 } }
            return [ProviderStatus(key: "codex", installed: true, version: "0.175.0", signedIn: true,
                                   accountLabel: "plus", status: "limited", resetAt: reset, message: nil)]
        }
        return [ProviderStatus(key: "codex", installed: true, version: "0.175.0", signedIn: signedIn,
                               accountLabel: "plus", status: codexStatus, resetAt: nil, message: nil)]
    }

    func startCodexLogin() async throws -> CodexLogin {
        starts += 1
        await Task.yield()
        await onStart()
        if let startError { throw startError }
        return CodexSignInTests.login("pending")
    }

    func codexLogin() async throws -> CodexLogin {
        pollCalls += 1
        if failedPolls > 0 {
            failedPolls -= 1
            throw pollError
        }
        return polls.isEmpty ? CodexSignInTests.login("pending") : polls.removeFirst()
    }

    func cancelCodexLogin() async throws -> CodexLogin {
        cancels += 1
        if let cancelError { throw cancelError }
        return CodexSignInTests.login("failed")
    }
}

/// The settings window keeps its model when it closes, so a pending sign-in is picked up when it opens again.
@MainActor
struct CodexSignInResumeTests {
    /// Signs in, then closes Settings with a poll in flight that hasn't noticed yet.
    private func closedDuringAPoll(retryFor: Duration = .seconds(30)) async throws -> (CodexSignInModel, HeldPollsAPI, Task<Void, Never>) {
        let api = HeldPollsAPI()
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1), retryFor: retryFor)
        let signingIn = Task { await model.signIn() }
        try await eventually { api.waiting == 1 }
        model.stop()
        return (model, api, signingIn)
    }

    @Test(arguments: ["succeeded", "failed"])
    func reopeningPollsAPendingSignInToItsEnd(state: String) async throws {
        let (model, api, signingIn) = try await closedDuringAPoll()
        api.answer("pending")
        await signingIn.value
        #expect(model.isPending)

        let resuming = Task { await model.resume() }
        try await eventually { api.waiting == 1 }
        let checks = api.providerCalls
        api.answer(state)
        #expect(await resuming.value)
        #expect(model.login?.state == state)
        #expect(api.providerCalls == checks + 1)
        #expect(api.starts == 1)
    }

    @Test func reopeningWaitsForTheOldPollAndRunsOnlyOne() async throws {
        let (model, api, signingIn) = try await closedDuringAPoll()
        let first = Task { await model.resume() }
        let second = Task { await model.resume() }
        try await Task.sleep(for: .milliseconds(20))
        #expect(api.polls == 1)

        api.answer("pending")
        await signingIn.value
        try await eventually { api.waiting == 1 }
        try await Task.sleep(for: .milliseconds(20))
        #expect(api.polls == 2 && api.waiting == 1)
        api.answer("succeeded")
        let resumed = await [first.value, second.value]
        #expect(resumed.filter { $0 }.count == 1)
        #expect(model.login?.state == "succeeded")
    }

    @Test func closingAgainEndsAResumedPoll() async throws {
        let (model, api, signingIn) = try await closedDuringAPoll()
        api.answer("pending")
        await signingIn.value
        let resuming = Task { await model.resume() }
        try await eventually { api.waiting == 1 }
        model.stop()
        api.answer("pending")
        #expect(await !resuming.value)
        try await Task.sleep(for: .milliseconds(20))
        #expect(api.polls == 2 && api.waiting == 0)
    }

    /// Settings opened and closed again before the old poll ended.
    @Test func aCancelledResumeDoesNotPoll() async throws {
        let (model, api, signingIn) = try await closedDuringAPoll()
        let resuming = Task { await model.resume() }
        try await Task.sleep(for: .milliseconds(5))
        resuming.cancel()
        api.answer("pending")
        await signingIn.value
        #expect(await !resuming.value)
        try await Task.sleep(for: .milliseconds(20))
        #expect(api.polls == 1)
    }

    /// The reopened view may have read the old status before this answer came.
    @Test func reopeningSeesASignInTheOldPollFinished() async throws {
        let (model, api, signingIn) = try await closedDuringAPoll()
        let resuming = Task { await model.resume() }
        try await Task.sleep(for: .milliseconds(5))
        api.answer("succeeded")
        await signingIn.value
        #expect(await resuming.value)
        #expect(api.polls == 1 && api.providerCalls == 2)
    }

    /// URLSession throws from the request a cancel interrupts.
    @Test func cancellingAResumedPollShowsNoError() async throws {
        let (model, api, signingIn) = try await closedDuringAPoll()
        api.answer("pending")
        await signingIn.value
        let resuming = Task { await model.resume() }
        try await eventually { api.waiting == 1 }
        api.beforeCancelAnswers = {
            api.fail()
            _ = await resuming.value
        }
        await model.cancel()
        #expect(model.login?.state == "failed" && model.error == nil)
    }

    /// The status check that follows must not hide why polling stopped.
    @Test func aResumedPollThatGivesUpKeepsItsError() async throws {
        let (model, api, signingIn) = try await closedDuringAPoll(retryFor: .zero)
        api.answer("pending")
        await signingIn.value
        let resuming = Task { await model.resume() }
        try await eventually { api.waiting == 1 }
        api.fail()
        #expect(await resuming.value)
        #expect(!model.isPending && model.error == "Could not reach the BT server.")
    }

    @Test func openingWithNoSignInDoesNotPoll() async {
        let api = HeldPollsAPI()
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1))
        #expect(await !model.resume())
        #expect(api.polls == 0 && api.starts == 0)
    }
}

/// Each poll waits for `answer`, even when its task is cancelled.
@MainActor
private final class HeldPollsAPI: CodexSignInAPI {
    private var held: [CheckedContinuation<CodexLogin, any Error>] = []
    private(set) var polls = 0
    private(set) var starts = 0
    private(set) var providerCalls = 0
    var beforeCancelAnswers: () async -> Void = {}
    var waiting: Int { held.count }

    func answer(_ state: String) {
        held.removeFirst().resume(returning: CodexSignInTests.login(state))
    }

    func fail() { held.removeFirst().resume(throwing: CocoaError(.featureUnsupported)) }

    func providers() async throws -> [ProviderStatus] {
        providerCalls += 1
        return []
    }

    func startCodexLogin() async throws -> CodexLogin {
        starts += 1
        return CodexSignInTests.login("pending")
    }

    func codexLogin() async throws -> CodexLogin {
        polls += 1
        return try await withCheckedThrowingContinuation { held.append($0) }
    }

    func cancelCodexLogin() async throws -> CodexLogin {
        await beforeCancelAnswers()
        return CodexSignInTests.login("failed")
    }
}
