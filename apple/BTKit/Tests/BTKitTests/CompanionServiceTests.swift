#if os(macOS)
import Foundation
import Testing
@testable import BTKit

/// The service over a shell script that answers with the frames in the shared fixture.
@Suite struct CompanionServiceTests {
    private let folder = FileManager.default.temporaryDirectory.appendingPathComponent("BT service \(UUID().uuidString)", isDirectory: true)

    private func service(_ script: String) throws -> CompanionService {
        CompanionService(
            process: CompanionProcess(
                launcher: URL(fileURLWithPath: "/bin/sh"),
                arguments: ["-c", #"echo starts >> starts.txt; echo '{"v":1,"type":"ready","id":"","body":{}}'; "# + script],
                readyTimeout: .seconds(5), grace: .milliseconds(200)
            ),
            profile: try RuntimeProfile.resolve(bundleID: "com.diamondjdev.bt.dev", support: folder)
        )
    }

    private func starts() throws -> Int {
        try String(contentsOf: folder.appendingPathComponent("BT Dev/companion/starts.txt"), encoding: .utf8).split(separator: "\n").count
    }

    /// Answers every line with `type` and `body`, under the id it was asked with.
    private func answering(_ type: String, _ body: String) -> String {
        #"while read -r line; do id=$(printf %s "$line" | sed 's/.*"id":"\([^"]*\)".*/\1/'); printf '{"v":1,"type":"\#(type)","id":"%s","body":%s}\n' "$id" '\#(body)'; done"#
    }

    private func fixtureBody(_ name: String) throws -> String {
        String(decoding: try JSONEncoder().encode(Self.fixture(name)), as: UTF8.self)
            .replacingOccurrences(of: "'", with: #"'\''"#)  // it goes in single quotes in the script
    }

    static func fixture(_ name: String) throws -> [String: JSONValue] {
        struct Fixture: Decodable { let live: [String: RuntimeFrame] }
        let root = URL(fileURLWithPath: #filePath).pathComponents.dropLast(5).joined(separator: "/")
        let data = try Data(contentsOf: URL(fileURLWithPath: root + "/server/tests/fixtures/companion/v1.json"))
        return try #require(try JSONDecoder().decode(Fixture.self, from: data).live[name]).body
    }

    @Test func readsStatusAndStartsOnce() async throws {
        let service = try service(answering("status", fixtureBody("status")))
        async let first = service.providers()
        async let second = service.providers()
        let statuses = try await first + second
        #expect(statuses.map(\.key) == ["codex", "codex"])
        #expect(statuses[0].signedIn && statuses[0].accountLabel == "plus" && statuses[0].version == "0.175.0")
        #expect(try starts() == 1)
        await service.stop()
    }

    @Test func readsTheSignInCode() async throws {
        let service = try service(answering("auth", fixtureBody("auth")))
        let login = try await service.startCodexLogin()
        #expect(login.userCode == "WXYZ-1234" && login.state == "pending")
        #expect(try await service.codexLogin() == login)
        await service.stop()
    }

    @Test func readsWhetherAMessageFits() async throws {
        let service = try service(answering("fit", fixtureBody("fit")))
        #expect(try await service.fit(["text": "Hi"]) == RuntimeFit(fits: false, needed: 130_000, window: 128_000))
        await service.stop()
    }

    @Test func anErrorFrameThrowsAReadableError() async throws {
        let service = try service(answering("error", #"{"code":"unavailable"}"#))
        await #expect(throws: CompanionService.Failure(code: "unavailable")) { try await service.providers() }
        #expect(CompanionService.Failure(code: "unavailable").errorDescription?.isEmpty == false)
        await service.stop()
    }

    @Test func aTurnStreamsItsFramesBesideOtherRequests() async throws {
        let service = try service(#"""
            read line; echo '{"v":1,"type":"delta","id":"t1","body":{"text":"Hi"}}'
            echo '{"v":1,"type":"tool_request","id":"c1","body":{"turn":"t1","name":"focus_get_status","arguments":{}}}'
            read result; case "$result" in *'"tool_result"'*) ok=yes;; esac
            read stop; case "$stop" in *'"interrupt"'*) echo '{"v":1,"type":"ended","id":"t1","body":{"status":"interrupted","text":"'$ok'"}}';; esac
            read line; exit 3
            """#)
        var seen: [RuntimeFrame.Kind] = []
        var last: RuntimeFrame?
        for try await frame in try await service.run(id: "t1", body: [:]) {
            seen.append(frame.type)
            last = frame
            if frame.type == .toolRequest {
                await service.answerTool(id: frame.id, ok: true, content: "Idle")
                await service.interrupt(id: "t1")
            }
        }
        #expect(seen == [.delta, .toolRequest, .ended] && last?.body["text"] == "yes")
        // A runtime that dies mid-turn ends the turn's stream too.
        await #expect(throws: CompanionService.Failure(code: "stopped")) {
            for try await _ in try await service.run(id: "t2", body: [:]) {}
        }
    }

    @Test func readsTheModels() async throws {
        let service = try service(answering("status", fixtureBody("status")))
        let report = try await service.report(on: "codex", refresh: false)
        #expect(report.status.status == "ready" && report.defaultModel == "gpt-x")
        #expect(report.models?.map(\.id) == ["gpt-x", "gpt-y"] && report.models == report.capabilities?.models)
        #expect(report.capabilities?.profile == "mac-dev" && report.capabilities?.session?.usedPercent == 61)
        #expect(report.temporaryProblem == "Codex isn't available for temporary chats.")
        await service.stop()
    }

    @Test func aFailedStartIsNotBlamedOnTheServer() async throws {
        let service = CompanionService(
            process: CompanionProcess(launcher: URL(fileURLWithPath: "/bin/sh"), arguments: ["-c", "exit 1"]),
            profile: try RuntimeProfile.resolve(bundleID: "com.diamondjdev.bt.dev", support: folder)
        )
        await #expect(throws: CompanionService.Failure(code: "stopped")) { try await service.providers() }
    }

    @Test func aCrashFailsTheRequestAndTheNextOneRestarts() async throws {
        let service = try service("read line; exit 3")
        await #expect(throws: CompanionService.Failure(code: "stopped")) { try await service.providers() }
        await #expect(throws: CompanionService.Failure(code: "stopped")) { try await service.providers() }
        #expect(try starts() == 2)
    }
}
#endif
