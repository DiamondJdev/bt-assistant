import Foundation
import Observation

/// Codex's status and the device-code sign-in shown in the settings window.
@MainActor @Observable
public final class CodexSignInModel {
    public private(set) var codex: ProviderStatus?
    public private(set) var login: CodexLogin?
    public private(set) var error: String?

    private let api: CodexSignInAPI
    private let pollInterval: Duration
    /// How long polls may keep failing before the sign-in is given up.
    private let retryFor: Duration
    private var starting = false
    private var stopped = false
    private var polling: Task<Void, Never>?

    public init(api: CodexSignInAPI, pollInterval: Duration = .seconds(2), retryFor: Duration = .seconds(30)) {
        self.api = api
        self.pollInterval = pollInterval
        self.retryFor = retryFor
    }

    public var isPending: Bool { login?.state == "pending" }

    public func refresh() async {
        do {
            codex = try await api.providers().first { $0.key == "codex" }
            error = nil
        } catch {
            self.error = Self.message(error)
        }
    }

    /// Starts a sign-in (or picks up the pending one) and polls until it ends.
    public func signIn() async {
        guard !starting, polling == nil else { return }
        starting = true
        stopped = false
        if error != nil {
            // An earlier try may have gone through while the server was out of reach.
            let wasSignedIn = codex?.signedIn == true
            await refresh()
            if error != nil || (!wasSignedIn && codex?.signedIn == true) {
                starting = false
                return
            }
        }
        do {
            login = try await api.startCodexLogin()
            error = nil
        } catch {
            self.error = Self.message(error)
            starting = false
            return
        }
        starting = false
        if stopped { return }
        let task = Task { await self.pollUntilDone() }
        polling = task
        await task.value
        polling = nil
        if stopped { return }
        let gaveUp = login == nil ? error : nil
        await refresh()
        // The status check clears `error`. Keep it unless the sign-in went through or was started again.
        if let gaveUp, login == nil, codex?.signedIn != true { error = gaveUp }
    }

    public func cancel() async {
        stop()
        do {
            login = try await api.cancelCodexLogin()
            await refresh()
        } catch {
            login = nil  // nothing polls it now; "Sign in" picks it up if it's still pending
            self.error = Self.message(error)
        }
    }

    /// Stops polling, as when the settings window closes. The sign-in itself goes on.
    public func stop() {
        stopped = true
        polling?.cancel()
    }

    /// Failed polls show their error and are tried again. After `retryFor` without an answer, `login` is cleared
    /// so "Sign in" comes back; the server answers that with the same code if it's still pending.
    private func pollUntilDone() async {
        var lastAnswer = SuspendingClock.now  // doesn't count time asleep
        while isPending, !Task.isCancelled {
            try? await Task.sleep(for: pollInterval)
            if Task.isCancelled { return }
            do {
                login = try await api.codexLogin()
                error = nil
                lastAnswer = .now
            } catch {
                if Task.isCancelled { return }
                self.error = Self.message(error)
                if Self.isForgotten(error) || .now - lastAnswer >= retryFor {
                    login = nil
                    return
                }
            }
        }
    }

    /// The server or this Mac's runtime restarted and no longer has the sign-in.
    private static func isForgotten(_ error: Error) -> Bool {
        (error as? ChatServerError)?.status == 404 || (error as? CompanionService.Failure)?.code == "not_started"
    }

    private static func message(_ error: Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? "Could not reach the BT server."
    }
}
