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
    var starts = 0
    var cancels = 0
    var providerCalls = 0

    func providers() async throws -> [ProviderStatus] {
        providerCalls += 1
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

/// The settings window keeps its model when it closes, so a pending sign-in is picked up when it opens again.
@MainActor
struct CodexSignInResumeTests {
    /// Signs in, then closes Settings with a poll in flight that hasn't noticed yet.
    private func closedDuringAPoll() async throws -> (CodexSignInModel, HeldPollsAPI, Task<Void, Never>) {
        let api = HeldPollsAPI()
        let model = CodexSignInModel(api: api, pollInterval: .milliseconds(1))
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

    /// The status check runs beside the poll, and must not hide that it stopped.
    @Test func aStatusCheckKeepsTheErrorOfAFailedPoll() async throws {
        let (model, api, signingIn) = try await closedDuringAPoll()
        api.answer("pending")
        await signingIn.value
        let resuming = Task { await model.resume() }
        try await eventually { api.waiting == 1 }
        api.fail()
        #expect(await !resuming.value)
        await model.refresh()
        #expect(model.isPending && model.error == "Could not reach the BT server.")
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
