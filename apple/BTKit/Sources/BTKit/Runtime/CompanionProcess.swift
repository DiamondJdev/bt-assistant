#if os(macOS)
import Foundation
import OSLog

/// Starts BT's bundled Python runtime, passes frames over its pipes and always stops it.
///
/// One child at a time. However a child ends (a stop, a crash, unreadable output), `events` ends exactly
/// once, and only after the child's whole process group is gone.
public actor CompanionProcess {
    public enum Failure: Error, Equatable {
        /// This build has no runtime inside.
        case notPackaged
        case alreadyRunning, notRunning
        /// It started but didn't say it was ready in time.
        case notReady
        /// It wrote something that isn't a frame of this version.
        case badFrame
        /// The frame to send is longer than one line may be.
        case tooLarge
        case exited(Int32)
    }

    /// Everything that belongs to one child, so nothing from it can reach the next one.
    /// Unchecked because its variables are only touched on the actor; the constants are safe anywhere.
    private final class Run: @unchecked Sendable {
        let process = Process()
        /// Writes and the closing of stdin, in order and off the actor: a child that stops reading blocks them.
        let writes = DispatchQueue(label: "BTKit.CompanionProcess.writes")
        let input: FileHandle
        let output: FileHandle
        let events: AsyncThrowingStream<RuntimeFrame, Error>.Continuation
        var ready: CheckedContinuation<Void, Error>?
        var isReady = false
        var stopping = false
        var failure: Failure?
        var termination: Task<Void, Never>?
        var reader: Task<Void, Never>?
        /// Signalled for each chunk handled. The pipe isn't read again until then, so one chunk at most is
        /// queued and a child that writes faster than BT reads blocks.
        let handled = DispatchSemaphore(value: 0)
        /// Held while a chunk is between the pipe and the queue, where the drain check would miss it.
        let reading = NSLock()

        init(input: FileHandle, output: FileHandle, events: AsyncThrowingStream<RuntimeFrame, Error>.Continuation) {
            self.input = input
            self.output = output
            self.events = events
        }
    }

    static let maxLineBytes = 8 * 1024 * 1024  // the same in bt/companion/wire.py
    private static let logger = Logger(subsystem: "BTKit", category: "Runtime")

    /// The runtime inside this app, or nil in a build without one.
    public static var bundledLauncher: URL? {
        Bundle.main.resourceURL?.appendingPathComponent("companion/bin/python3")
    }

    private static var loginShell: String {
        getpwuid(getuid()).flatMap { $0.pointee.pw_shell.map { String(cString: $0) } } ?? "/bin/zsh"
    }

    /// The current child's frames. Each start makes a new stream.
    public private(set) var events = AsyncThrowingStream<RuntimeFrame, Error> { $0.finish() }

    private let launcher: URL?
    private let arguments: [String]
    private let readyTimeout: Duration
    private let grace: Duration
    private var current: Run?

    var isRunning: Bool { current != nil }
    var processID: Int32? { current?.process.processIdentifier }

    /// - Parameter grace: how long the child gets after being asked to stop, and again after SIGTERM.
    public init(
        launcher: URL?, arguments: [String] = ["-I", "-m", "bt.companion", "--serve"],
        readyTimeout: Duration = .seconds(20), grace: Duration = .seconds(2)
    ) {
        self.launcher = launcher
        self.arguments = arguments
        self.readyTimeout = readyTimeout
        self.grace = grace
    }

    /// Returns once the child is ready. If it throws, no child is left.
    public func start(profile: RuntimeProfile) async throws {
        guard current == nil else { throw Failure.alreadyRunning }
        guard let launcher, FileManager.default.isExecutableFile(atPath: launcher.path) else { throw Failure.notPackaged }
        let begun = ContinuousClock.now
        let run = try launch(launcher, profile: profile)
        let timeout = Task { [readyTimeout] in
            try await Task.sleep(for: readyTimeout)
            await fail(run, .notReady)
        }
        defer { timeout.cancel() }
        try await withCheckedThrowingContinuation { run.ready = $0 }
        Self.logger.info("companion ready ms=\((ContinuousClock.now - begun) / .milliseconds(1), format: .fixed(precision: 0))")
    }

    public func send(_ frame: RuntimeFrame) async throws {
        guard let run = current, run.isReady, run.termination == nil else { throw Failure.notRunning }
        try await write(frame, to: run)
    }

    /// Asks the child to finish, then insists. Returns when it is gone; safe to call again.
    public func stop() async {
        guard let run = current else { return }
        run.stopping = true
        await terminate(run)
        await run.reader?.value
    }

    private func launch(_ launcher: URL, profile: RuntimeProfile) throws -> Run {
        let state = profile.root.appendingPathComponent("companion", isDirectory: true)
        try FileManager.default.createDirectory(at: state, withIntermediateDirectories: true)
        let input = Pipe(), output = Pipe()
        let (stream, continuation) = AsyncThrowingStream<RuntimeFrame, Error>.makeStream()
        let run = Run(input: input.fileHandleForWriting, output: output.fileHandleForReading, events: continuation)
        // Writing to a child that has died must be an error, not a signal that ends BT.
        _ = fcntl(run.input.fileDescriptor, F_SETNOSIGPIPE, 1)
        run.process.executableURL = launcher
        run.process.arguments = arguments
        run.process.currentDirectoryURL = state
        // Nothing from BT's own environment. Claude finds the owner's login through HOME and USER, and the
        // runtime asks SHELL where the CLIs are.
        run.process.environment = [
            "HOME": NSHomeDirectory(), "USER": NSUserName(), "LOGNAME": NSUserName(), "SHELL": Self.loginShell,
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": NSTemporaryDirectory(),
            "BT_PROFILE": profile.id,
        ]
        run.process.standardInput = input
        run.process.standardOutput = output
        // Never kept or logged, because it can hold private text. The null device can't fill up and block the child.
        run.process.standardError = FileHandle.nullDevice

        let chunks = pipeOutput(of: run)
        do {
            try run.process.run()
        } catch {
            run.output.readabilityHandler = nil
            throw error
        }
        current = run
        events = stream
        run.reader = Task {
            await read(chunks, from: run)
            // Lets the pipe's handler go if it is waiting on a chunk that will never be handled.
            run.output.readabilityHandler = nil
            run.handled.signal()
        }
        return run
    }

    /// The child's output in chunks. It also sets what happens when the child exits.
    private func pipeOutput(of run: Run) -> AsyncStream<Data> {
        let (chunks, continuation) = AsyncStream<Data>.makeStream()
        run.output.readabilityHandler = { handle in
            let queued = run.reading.withLock { () -> Bool in
                let data = handle.availableData
                guard !data.isEmpty else {
                    handle.readabilityHandler = nil
                    continuation.finish()
                    return false
                }
                if case .enqueued = continuation.yield(data) { return true }
                return false
            }
            if queued { run.handled.wait() }
        }
        run.process.terminationHandler = { [grace] _ in
            // The end of the output normally follows at once. A helper that kept the pipe open can't hold it back.
            Task {
                await self.terminate(run)
                // What the child wrote last may still be in the pipe. The limit is for a helper that keeps writing.
                let deadline = ContinuousClock.now + .seconds(2)
                repeat { try? await Task.sleep(for: min(grace, .milliseconds(200))) }
                while Self.hasUnread(run) && ContinuousClock.now < deadline
                run.output.readabilityHandler = nil
                continuation.finish()
            }
        }
        return chunks
    }

    private static func hasUnread(_ run: Run) -> Bool {
        run.reading.withLock {
            // On macOS a pipe's size is what it holds unread.
            var status = stat()
            return fstat(run.output.fileDescriptor, &status) == 0 && status.st_size > 0
        }
    }

    private func read(_ chunks: AsyncStream<Data>, from run: Run) async {
        var buffer = LineBuffer(limit: Self.maxLineBytes)
        let decoder = JSONDecoder()
        do {
            for await chunk in chunks {
                for line in try buffer.lines(adding: chunk) {
                    try receive(decoder.decode(RuntimeFrame.self, from: line), from: run)
                }
                run.handled.signal()
            }
        } catch {
            run.failure = run.failure ?? .badFrame
            // Nobody reads the rest, so let the child block instead of piling it up in memory.
            run.output.readabilityHandler = nil
        }
        await terminate(run)
        end(run)
    }

    private func receive(_ frame: RuntimeFrame, from run: Run) throws {
        if run.isReady {
            run.events.yield(frame)
        } else if frame.type == .ready {
            run.isReady = true
            run.ready?.resume()
            run.ready = nil
        } else {
            throw Failure.badFrame
        }
    }

    private func fail(_ run: Run, _ failure: Failure) async {
        guard !run.isReady else { return }
        run.failure = run.failure ?? failure
        await terminate(run)
    }

    /// The only place that reports an end.
    private func end(_ run: Run) {
        let failure = run.failure ?? (run.stopping ? nil : .exited(run.process.terminationStatus))
        if let failure { Self.logger.error("companion ended reason=\(String(describing: failure), privacy: .public)") }
        current = nil
        run.ready?.resume(throwing: failure ?? .notRunning)
        run.ready = nil
        run.events.finish(throwing: failure)
    }

    /// Every caller waits for the same one shutdown.
    private func terminate(_ run: Run) async {
        if run.termination == nil {
            run.termination = Task { await shutDown(run) }
        }
        await run.termination?.value
    }

    private func shutDown(_ run: Run) async {
        let shutdown = try? Self.line(RuntimeFrame(.shutdown, id: "shutdown"))
        run.writes.async {
            if let shutdown { try? run.input.write(contentsOf: shutdown) }
            try? run.input.close()
        }
        for signal in [SIGTERM, SIGKILL] where await !exits(run, within: grace) {
            self.signal(run, signal)
        }
        while run.process.isRunning { try? await Task.sleep(for: .milliseconds(10)) }
        // Whatever the child started and left behind.
        self.signal(run, SIGKILL)
    }

    private func exits(_ run: Run, within limit: Duration) async -> Bool {
        let deadline = ContinuousClock.now + limit
        while run.process.isRunning, ContinuousClock.now < deadline { try? await Task.sleep(for: .milliseconds(10)) }
        return !run.process.isRunning
    }

    private func signal(_ run: Run, _ signal: Int32) {
        let pid = run.process.processIdentifier
        guard pid > 1 else { return }
        // The runtime leads its own group. A child that never got that far is signalled alone.
        if kill(-pid, signal) != 0, run.process.isRunning { kill(pid, signal) }
    }

    private static func line(_ frame: RuntimeFrame) throws -> Data {
        let line = try JSONEncoder().encode(frame) + Data([0x0A])
        guard line.count <= maxLineBytes else { throw Failure.tooLarge }
        return line
    }

    private func write(_ frame: RuntimeFrame, to run: Run) async throws {
        let line = try Self.line(frame)
        try await withCheckedThrowingContinuation { (done: CheckedContinuation<Void, Error>) in
            run.writes.async { [input = run.input] in done.resume(with: Result { try input.write(contentsOf: line) }) }
        }
    }
}
#endif
