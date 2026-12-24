import Foundation

/// Whether git could undo BT's edits in a folder, for the menu that turns them on.
enum GitCheck {
    static let noRepository = "This folder isn't in a git repository, so git can't undo BT's edits."
    static let uncommitted = "This folder has uncommitted changes. BT's edits would mix with them."

    /// Nil when there is nothing to warn about, or git can't say in time.
    static func warning(in folder: String) async -> String? {
        // A repository's own settings can name a program that `status` would run on its files.
        guard let filters = await git(["config", "--show-scope", "--name-only", "--get-regexp", #"^filter\."#], in: folder) else { return nil }
        let isSafe = filters.output.split(separator: "\n").allSatisfy { $0.hasPrefix("global") || $0.hasPrefix("system") }
        guard isSafe, let status = await git(["status", "--porcelain", "--ignore-submodules=all", "--", "."], in: folder) else { return nil }
        return switch status.code {
        case 0: status.output.isEmpty ? nil : uncommitted
        case 128: noRepository
        default: nil
        }
    }

    /// Nil when git can't run or takes too long.
    private static func git(_ arguments: [String], in folder: String) async -> (code: Int32, output: String)? {
        let git = Process()
        git.executableURL = URL(fileURLWithPath: "/usr/bin/git")
        git.arguments = ["--no-optional-locks", "-c", "core.fsmonitor=false", "-C", folder] + arguments
        git.environment = ["PATH": "/usr/bin:/bin", "HOME": NSHomeDirectory()]
        let output = Pipe()
        (git.standardOutput, git.standardError) = (output, FileHandle.nullDevice)
        // `waitUntilExit` can miss the end when it isn't on the main thread, and then never returns.
        let (ended, end) = AsyncStream<Never>.makeStream()
        git.terminationHandler = { _ in end.finish() }
        do { try git.run() } catch { return nil }
        let limit = Task {
            try await Task.sleep(for: .seconds(5))
            git.terminate()
        }
        defer { limit.cancel() }
        // Detached, so closing the menu can't cut the wait short: a running process has no status to read.
        // Read to the end first, or a long list would fill the pipe and git would never finish.
        let text = await Task.detached {
            let data = try? output.fileHandleForReading.readToEnd()
            for await _ in ended {}
            return String(decoding: data ?? Data(), as: UTF8.self)
        }.value
        return git.terminationReason == .exit ? (git.terminationStatus, text) : nil
    }
}
