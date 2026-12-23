import Foundation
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

    nonisolated static func login(_ state: String) -> CodexLogin {
        CodexLogin(loginID: "l1", userCode: "WXYZ-1234", verificationURL: URL(string: "https://auth.example.invalid/device")!,
                   state: state, message: state == "failed" ? "Sign-in was cancelled." : nil)
    }
}

private final class FakeSignInAPI: CodexSignInAPI, @unchecked Sendable {
    var polls: [CodexLogin] = []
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
