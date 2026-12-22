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
    private var starting = false
    private var polling: Task<Void, Never>?

    public init(api: CodexSignInAPI, pollInterval: Duration = .seconds(2)) {
        self.api = api
        self.pollInterval = pollInterval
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
        do {
            login = try await api.startCodexLogin()
            error = nil
        } catch {
            self.error = Self.message(error)
            starting = false
            return
        }
        starting = false
        let task = Task { await self.pollUntilDone() }
        polling = task
        await task.value
        polling = nil
        await refresh()
    }

    public func cancel() async {
        stop()
        do {
            login = try await api.cancelCodexLogin()
        } catch {
            self.error = Self.message(error)
        }
    }

    /// Stops polling, as when the settings window closes. The sign-in itself goes on.
    public func stop() {
        polling?.cancel()
    }

    private func pollUntilDone() async {
        while isPending, !Task.isCancelled {
            try? await Task.sleep(for: pollInterval)
            if Task.isCancelled { return }
            do {
                login = try await api.codexLogin()
            } catch {
                self.error = Self.message(error)
                return
            }
        }
    }

    private static func message(_ error: Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? "Could not reach the BT server."
    }
}
