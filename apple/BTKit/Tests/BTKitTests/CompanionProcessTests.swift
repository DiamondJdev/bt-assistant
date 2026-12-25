#if os(macOS)
import Foundation
import Testing
@testable import BTKit

private let ready = #"{"v":1,"type":"ready","id":"","body":{}}"#
private let sayReady = "echo '\(ready)'; "

/// Real child processes, mostly small shell scripts standing in for the Python runtime.
@Suite struct CompanionProcessTests {
    private let profile: RuntimeProfile
    private let folder: URL

    init() throws {
        folder = FileManager.default.temporaryDirectory.appendingPathComponent("BT tests \(UUID().uuidString)", isDirectory: true)
        profile = try RuntimeProfile.resolve(bundleID: "com.diamondjdev.bt.dev", support: folder)
    }

    private func shell(_ script: String, readyTimeout: Duration = .seconds(5), grace: Duration = .milliseconds(200)) -> CompanionProcess {
        CompanionProcess(launcher: URL(fileURLWithPath: "/bin/sh"), arguments: ["-c", script], readyTimeout: readyTimeout, grace: grace)
    }

    /// Everything the stream gave, and the one way it ended.
    private func drain(_ events: AsyncThrowingStream<RuntimeFrame, Error>) async -> (frames: [RuntimeFrame], end: Error?) {
        var frames: [RuntimeFrame] = []
        do { for try await frame in events { frames.append(frame) } } catch { return (frames, error) }
        return (frames, nil)
    }

    private func isAlive(_ pid: Int32) -> Bool { kill(pid, 0) == 0 }

    @Test func framesMatchTheSharedFixture() throws {
        struct Fixture: Decodable {
            struct Exchange: Decodable { let send: RuntimeFrame?; let receive: [RuntimeFrame] }
            let exchanges: [Exchange], later: [RuntimeFrame]
        }
        let root = URL(fileURLWithPath: #filePath).pathComponents.dropLast(5).joined(separator: "/")
        let data = try Data(contentsOf: URL(fileURLWithPath: root + "/server/tests/fixtures/companion/v1.json"))
        let fixture = try JSONDecoder().decode(Fixture.self, from: data)
        #expect(fixture.exchanges[2].receive == [RuntimeFrame(.ended, id: "t1", body: ["status": "failed", "code": "invalid"])])
        #expect(fixture.later.map(\.type) == [.delta, .activity, .activity, .activity, .toolRequest, .toolResult])
        let raw = try JSONDecoder().decode([String: JSONValue].self, from: data)
        #expect(try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(fixture.later)) == raw["later"])
    }

    @Test func splitFramesAndCancel() async throws {
        let child = shell(sayReady + #"""
            (yes 'noise on stderr' | head -c 3000000 >&2)
            printf '{"v":1,"type":"delta","id":"t","body":{"text":"Ol\303'; sleep 0.1
            printf '\241"}}\n{"v":1,"type":"delta","id":"t","body":{"text":"two"}}\n{"v":1,"type":"delta","id":"t","body":{"text":"three"}}\n'
            read command
            printf '{"v":1,"type":"del'
            """#)
        try await child.start(profile: profile)
        let events = await child.events
        var texts: [JSONValue?] = []
        var terminals: [String] = []
        do {
            for try await frame in events {
                texts.append(frame.body["text"])
                if texts.count == 3 {
                    async let first: Void = child.stop()
                    async let second: Void = child.stop()
                    _ = await (first, second)
                }
            }
            terminals.append("finished")
        } catch { terminals.append("\(error)") }
        #expect(texts == ["Olá", "two", "three"])
        #expect(terminals.count == 1)
        #expect(terminals == ["finished"])
        #expect(await !child.isRunning)
    }

    @Test func aChildThatIgnoresEverythingIsStillStopped() async throws {
        // Its own group with a helper inside, as the runtime has with a provider's CLI.
        let script = "trap '' INT TERM HUP; sleep 60 & echo '{\"v\":1,\"type\":\"delta\",\"id\":\"'$!'\",\"body\":{}}'; while :; do sleep 1; done"
        let child = CompanionProcess(
            launcher: URL(fileURLWithPath: "/usr/bin/perl"),
            arguments: ["-e", "setpgrp(0,0); exec '/bin/sh', '-c', $ARGV[0]", sayReady + script],
            readyTimeout: .seconds(5), grace: .milliseconds(200)
        )
        try await child.start(profile: profile)
        var events = await child.events.makeAsyncIterator()
        let frame = try #require(try await events.next())
        let helper = try #require(Int32(frame.id))
        let pid = try #require(await child.processID)
        #expect(isAlive(pid) && isAlive(helper))
        let begun = ContinuousClock.now
        await child.stop()
        #expect(ContinuousClock.now - begun < .seconds(3))
        #expect(!isAlive(pid))
        try await Task.sleep(for: .milliseconds(100))  // launchd reaps the helper
        #expect(!isAlive(helper))
    }

    @Test func shutdownIsAskedForFirst() async throws {
        let child = shell(sayReady + #"read line; case "$line" in *shutdown*) echo asked > asked.txt;; esac"#, grace: .seconds(5))
        try await child.start(profile: profile)
        await child.stop()
        let written = profile.root.appendingPathComponent("companion/asked.txt")
        #expect(FileManager.default.fileExists(atPath: written.path))
    }

    @Test(arguments: [
        #"{"v":2,"type":"delta","id":"t","body":{}}"#, #"{"v":1,"type":"mystery","id":"t","body":{}}"#,
        #"{"v":1,"type":"delta","id":"t"}"#, "not json", "",
    ])
    func malformedOutputIsTerminal(line: String) async throws {
        let child = shell(sayReady + "echo '\(line)'; echo '\(ready)'; sleep 60")
        try await child.start(profile: profile)
        let (frames, end) = await drain(child.events)
        #expect(frames.isEmpty)
        #expect(end as? CompanionProcess.Failure == .badFrame)
        #expect(await !child.isRunning)
    }

    @Test func anEndlessLineIsTerminal() async throws {
        let child = shell(sayReady + "yes | tr -d '\\n'")
        try await child.start(profile: profile)
        #expect(await drain(child.events).end as? CompanionProcess.Failure == .badFrame)
        #expect(await !child.isRunning)
    }

    /// Otherwise a runaway child fills BT's memory during its grace period.
    @Test func nothingIsReadAfterBadOutput() async throws {
        let child = shell(sayReady + "echo nonsense; read line; head -c 200000000 /dev/zero | tee spill.bin", grace: .milliseconds(500))
        try await child.start(profile: profile)
        #expect(await drain(child.events).end as? CompanionProcess.Failure == .badFrame)
        let spill = profile.root.appendingPathComponent("companion/spill.bin")
        let written = try spill.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
        try? FileManager.default.removeItem(at: folder)
        #expect(written < 20_000_000)
    }

    /// Holds the child's actor, so its output isn't handled, as on a busy Mac.
    private func stall(_: isolated CompanionProcess, then look: @Sendable () -> Int = { 0 }) -> Int {
        Thread.sleep(forTimeInterval: 1)
        return look()
    }

    @Test func aDelayedReaderDoesNotQueueARunawayChild() async throws {
        let child = shell(sayReady + "sleep 0.2; echo nonsense; head -c 200000000 /dev/zero | tee spill.bin; sleep 60")
        try await child.start(profile: profile)
        let spill = profile.root.appendingPathComponent("companion/spill.bin")
        let written = await stall(child) { (try? FileManager.default.attributesOfItem(atPath: spill.path)[.size] as? Int) ?? 0 }
        #expect(await drain(child.events).end as? CompanionProcess.Failure == .badFrame)
        try? FileManager.default.removeItem(at: folder)
        #expect(written < 20_000_000)
    }

    @Test func aDelayedReaderLosesNothingFromAChildThatExits() async throws {
        let frame = #"{"v":1,"type":"delta","id":"t","body":{}}"#
        let child = shell(sayReady + "sleep 0.2; yes '\(frame)' | head -n 3000")
        try await child.start(profile: profile)
        _ = await stall(child)
        let (frames, end) = await drain(child.events)
        #expect(frames.count == 3000)
        #expect(end as? CompanionProcess.Failure == .exited(0))
    }

    @Test func earlyExitIsTerminal() async throws {
        let child = shell(sayReady + #"echo '{"v":1,"type":"delta","id":"t","body":{}}'; printf '{"v":1'; exit 3"#)
        try await child.start(profile: profile)
        let (frames, end) = await drain(child.events)
        #expect(frames.map(\.type) == [.delta])
        #expect(end as? CompanionProcess.Failure == .exited(3))
        await #expect(throws: CompanionProcess.Failure.notRunning) { try await child.send(RuntimeFrame(.status, id: "s")) }
    }

    @Test func aHelperHoldingThePipeCannotHideAnExit() async throws {
        let child = shell(sayReady + "sleep 5 & exit 4")
        try await child.start(profile: profile)
        let begun = ContinuousClock.now
        #expect(await drain(child.events).end as? CompanionProcess.Failure == .exited(4))
        #expect(ContinuousClock.now - begun < .seconds(3))
    }

    @Test(.timeLimit(.minutes(1))) func aHelperFloodingThePipeCannotHideAnExit() async throws {
        // A helper outside the child's group, so stopping the group misses it.
        let frame = #"{"v":1,"type":"delta","id":"t","body":{}}"#
        let child = shell(sayReady + "perl -e 'setpgrp(0,0); print \"$ARGV[0]\\n\" while 1' '\(frame)' & sleep 0.2; exit 4")
        try await child.start(profile: profile)
        let begun = ContinuousClock.now
        var end: Error?
        do { for try await _ in await child.events {} } catch { end = error }
        #expect(end as? CompanionProcess.Failure == .exited(4))
        #expect(ContinuousClock.now - begun < .seconds(5))
    }

    @Test func aFailedStartThrowsAndLeavesNothing() async throws {
        for (script, failure) in [
            ("exit 7", CompanionProcess.Failure.exited(7)), ("echo hello; sleep 60", .badFrame),
            (#"echo '{"v":1,"type":"delta","id":"t","body":{}}'; sleep 60"#, .badFrame), ("sleep 60", .notReady),
        ] {
            let child = shell(script, readyTimeout: .milliseconds(500))
            await #expect(throws: failure, "\(script)") { try await child.start(profile: profile) }
            #expect(await !child.isRunning)
        }
        await #expect(throws: CompanionProcess.Failure.notPackaged) {
            try await CompanionProcess(launcher: nil).start(profile: profile)
        }
        await #expect(throws: CompanionProcess.Failure.notPackaged) {
            try await CompanionProcess(launcher: folder.appendingPathComponent("missing")).start(profile: profile)
        }
    }

    @Test func stoppingDuringStartEndsIt() async throws {
        let child = shell("sleep 60", readyTimeout: .seconds(30))
        let deadline = ContinuousClock.now + .seconds(5)
        let starting = Task { [profile] in try await child.start(profile: profile) }
        while await !child.isRunning, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(5))
        }
        await child.stop()
        await #expect(throws: CompanionProcess.Failure.self) { try await starting.value }
        #expect(await !child.isRunning)
    }

    @Test func restartIsCleanAndOnlyOneRuns() async throws {
        let child = shell(sayReady + #"echo "{\"v\":1,\"type\":\"delta\",\"id\":\"$$\",\"body\":{}}"; read line"#)
        try await child.start(profile: profile)
        await #expect(throws: CompanionProcess.Failure.alreadyRunning) { try await child.start(profile: profile) }
        let first = await child.events
        let firstID = try #require(await child.processID)
        await child.stop()
        try await child.start(profile: profile)
        let second = await child.events
        let secondID = try #require(await child.processID)
        await child.stop()
        #expect(await drain(first).frames.allSatisfy { $0.id == "\(firstID)" })
        let (frames, end) = await drain(second)
        #expect(frames.allSatisfy { $0.id == "\(secondID)" } && end == nil)
    }

    @Test func aChildThatNeverReadsCannotBlockStop() async throws {
        let child = shell(sayReady + "sleep 60")
        try await child.start(profile: profile)
        let big = RuntimeFrame(.toolResult, id: "c", body: ["content": .string(String(repeating: "x", count: 1_000_000))])
        let sending = Task { try await child.send(big) }
        try await Task.sleep(for: .milliseconds(100))
        let begun = ContinuousClock.now
        await child.stop()
        #expect(ContinuousClock.now - begun < .seconds(3))
        await #expect(throws: (any Error).self) { try await sending.value }
        let huge = RuntimeFrame(.toolResult, id: "c", body: ["content": .string(String(repeating: "x", count: CompanionProcess.maxLineBytes))])
        try await child.start(profile: profile)
        await #expect(throws: CompanionProcess.Failure.tooLarge) { try await child.send(huge) }
        await child.stop()
    }

    @Test func theChildSeesOnlyItsOwnEnvironment() async throws {
        setenv("BT_COMPANION_TEST_SECRET", "leak", 1)
        defer { unsetenv("BT_COMPANION_TEST_SECRET") }
        let child = shell(sayReady + "env > env.txt; pwd -P > cwd.txt; read line")
        try await child.start(profile: profile)
        await child.stop()
        let state = profile.root.appendingPathComponent("companion", isDirectory: true)
        let env = try String(contentsOf: state.appendingPathComponent("env.txt"), encoding: .utf8)
        let names = Set(env.split(separator: "\n").compactMap { $0.split(separator: "=").first.map(String.init) })
        #expect(names.subtracting(["PWD", "SHLVL", "_", "OLDPWD", "__CF_USER_TEXT_ENCODING"]) == ["HOME", "USER", "LOGNAME", "SHELL", "PATH", "TMPDIR", "BT_PROFILE"])
        // Claude finds the owner's login through these two.
        #expect(env.contains("HOME=\(NSHomeDirectory())\n") && env.contains("USER=\(NSUserName())\n"))
        #expect(FileManager.default.fileExists(atPath: state.appendingPathComponent("cwd.txt").path))
    }

    /// The real packaged runtime from a moved folder: `BT_COMPANION_DIR=… make test FILTER=CompanionProcessTests`.
    @Test(.enabled(if: ProcessInfo.processInfo.environment["BT_COMPANION_DIR"] != nil))
    func theRelocatedRuntimeAnswersAndRestarts() async throws {
        let moved = folder.appendingPathComponent("Moved App/companion", isDirectory: true)
        try FileManager.default.createDirectory(at: moved.deletingLastPathComponent(), withIntermediateDirectories: true)
        let source = try #require(ProcessInfo.processInfo.environment["BT_COMPANION_DIR"])
        try FileManager.default.copyItem(at: URL(fileURLWithPath: source), to: moved)
        defer { try? FileManager.default.removeItem(at: folder) }
        let child = CompanionProcess(launcher: moved.appendingPathComponent("bin/python3"))
        for _ in 0..<2 {
            try await child.start(profile: profile)
            let events = await child.events
            try await child.send(RuntimeFrame(.status, id: "s"))
            try await child.send(RuntimeFrame(.start, id: "t"))
            try await child.send(RuntimeFrame(.interrupt, id: "t"))
            try await Task.sleep(for: .milliseconds(100))
            await child.stop()
            let (frames, end) = await drain(events)
            #expect(end == nil)
            #expect(frames.filter { $0.type == .ended }.count == 1)
            #expect(frames.first == RuntimeFrame(.status, id: "s", body: ["active": .array([])]))
        }
    }

    /// Both sides have to mean the same folder, which neither side's own tests can show.
    @Test(.enabled(if: ProcessInfo.processInfo.environment["BT_COMPANION_DIR"] != nil))
    @MainActor func theRuntimeReadsFilesWhereTheAppStagesThem() async throws {
        let source = try #require(ProcessInfo.processInfo.environment["BT_COMPANION_DIR"])
        defer { try? FileManager.default.removeItem(at: folder) }
        let service = CompanionService(process: CompanionProcess(launcher: URL(fileURLWithPath: source + "/bin/python3")), profile: profile)
        let staged = await ComposerFiles(root: profile.root) { "p" }.stage([.data(Data("Hi".utf8), name: "notes.txt")])
        let path = try #require(staged.files.first?.url(in: profile.root)).path
        do {
            _ = try await service.fit(["provider": "claude", "text": "Look", "tools": [], "attachments": [
                ["name": "notes.txt", "media_type": "text/plain", "path": .string(path)],
            ]])
        } catch let failure as CompanionService.Failure {
            // This Mac may have no signed-in Claude. That's asked only after the file was read.
            #expect(["auth", "unavailable"].contains(failure.code))
        }
        await service.stop()
    }
}
#endif
