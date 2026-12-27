import AppKit
import Foundation
import Testing
@testable import BTKit

/// The server's side of `/runtime/v1/attachments`, over the same fake hub. An upload waits while `hold` is on.
@MainActor
final class FakeUploads {
    let hub: FakeHub
    var hold = false
    var failure: (any Error)?
    private(set) var sent: [String] = []
    private var waiting: [String: CheckedContinuation<Void, Never>] = [:]
    var bytes: [String: Data] = [:]
    var isWaiting: Bool { !waiting.isEmpty }

    init(hub: FakeHub) { self.hub = hub }

    func upload(_ file: ChatFile, _ data: Data, _ progress: @Sendable (Double) -> Void) async throws {
        sent.append(file.id)
        progress(0.5)
        if hold { await withCheckedContinuation { waiting[file.id] = $0 } }
        if let failure { throw failure }
        #expect(ChatFile.hash(data) == file.sha256)
        (hub.uploads[file.id], bytes[file.id]) = (file, data)
    }

    func release() {
        waiting.values.forEach { $0.resume() }
        waiting = [:]
    }
}

private struct UploadsAPI: AttachmentAPI {
    let uploads: FakeUploads
    func upload(_ file: ChatFile, from url: URL, as _: String, progress: @escaping @Sendable (Double) -> Void) async throws {
        try await uploads.upload(file, Data(contentsOf: url), progress)
    }
    func download(_ id: String, as _: String) async throws -> Data {
        guard let data = await uploads.bytes[id] else { throw ChatServerError(status: 404, body: Data()) }
        return data
    }
}

/// Files on messages: from the box, through the server, to the model, and back after a restart.
@MainActor
@Suite struct AttachmentTests {
    private let setup = DirectSetup()
    private let uploads: FakeUploads
    private var hub: FakeHub { setup.hub }
    private var provider: FakeRuntime { setup.provider }
    private var folder: URL { ChatFile.folder(setup.root.appendingPathComponent("BT Dev")) }
    private var copies: Int { (try? FileManager.default.contentsOfDirectory(atPath: folder.path).count) ?? 0 }

    init() { uploads = FakeUploads(hub: setup.hub) }

    /// A new one is a new launch: only the files on disk carry over.
    private func launch() throws -> ChatModel {
        let hub = hub, uploads = uploads
        let chat = ChatModel(direct: try setup.coordinator(), makeAPI: { _ in HubAPI(hub: hub) }, makeAttachmentAPI: { _ in UploadsAPI(uploads: uploads) })
        chat.serverAddress = "http://127.0.0.1:8081"
        return chat
    }

    private func connected() async throws -> ChatModel {
        let chat = try launch()
        try await eventually { chat.isReachable == true }
        return chat
    }

    private func note(_ text: String = "inside", name: String = "notes.txt") -> ComposerFiles.Source { .data(Data(text.utf8), name: name) }
    private func isReady(_ chat: ChatModel) -> Bool { !chat.draftFiles.isEmpty && chat.filesProblem == nil }

    static func picture(_ size: Int = 4) -> Data {
        let image = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: 4, bitsPerSample: 8, samplesPerPixel: 4,
                                     hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        return image.representation(using: .png, properties: [:])!
    }

    // MARK: Sending

    @Test func aFileGoesWithTheMessageAndStaysOnIt() async throws {
        let chat = try await connected()
        uploads.hold = true
        chat.draft = "Look"
        await chat.attach([note()])
        let file = try #require(chat.draftFiles.first)
        try await eventually { chat.files?.uploads[file.id] == .sending(0.5) }
        #expect(chat.filesProblem != nil)
        await chat.send()  // Return in the box
        #expect(hub.count("begin") == 0 && chat.draft == "Look")
        uploads.release()
        try await eventually { isReady(chat) }
        #expect(hub.count("begin") == 0)  // ready isn't sent: that takes another press
        await chat.send()
        #expect(chat.draftFiles.isEmpty && chat.turns.first?.files == [file] && hub.turnFiles["s-1-0"] == [file])
        #expect(chat.turns.map(\.text) == ["Look", "Hello!"])
        let path = folder.appendingPathComponent("\(file.id).txt").path
        let expected: JSONValue = [["name": "notes.txt", "media_type": "text/plain", "path": .string(path)]]
        #expect(provider.fitted[0]["attachments"] == expected && provider.bodies[0]["attachments"] == expected)
        #expect(try PrivateFileMode(path) == 0o600)
    }

    @Test func whatDoesNotFitOrIsRefusedStaysADraft() async throws {
        let chat = try await connected()
        chat.draft = "Look"
        await chat.attach([note()])
        try await eventually { isReady(chat) }
        provider.fit = RuntimeFit(fits: false, needed: 9, window: 2)
        await chat.send()
        #expect(chat.draft == "Look" && chat.draftFiles.count == 1 && hub.count("begin") == 0 && chat.turns.isEmpty)
        #expect(chat.errorMessage?.contains("too large") == true && isReady(chat))
    }

    @Test func aRevokedSignInKeepsTheFiles() async throws {
        let chat = try await connected()
        chat.draft = "Look"
        await chat.attach([note()])
        try await eventually { isReady(chat) }
        provider.signedOut = ["claude"]
        await chat.send()
        #expect(chat.draft == "Look" && chat.draftFiles.count == 1 && hub.count("begin") == 0 && chat.turns.isEmpty)
        #expect(chat.errorMessage == "Claude is signed out.")
        provider.signedOut = []
        await chat.send()
        #expect(chat.turns.first?.files.count == 1)
    }

    @Test func aFileTheServerLostIsUploadedAgainAndWaitsForAnotherPress() async throws {
        let chat = try await connected()
        chat.draft = "Look"
        await chat.attach([note()])
        try await eventually { isReady(chat) }
        let old = try #require(chat.draftFiles.first)
        hub.uploads = [:]
        await chat.send()
        #expect(chat.draft == "Look" && hub.history.isEmpty && setup.pending == nil && provider.starts == 0)
        try await eventually { isReady(chat) }
        #expect(chat.draftFiles[0].id != old.id && chat.draftFiles[0].sha256 == old.sha256 && hub.count("begin") == 1)
        await chat.send()
        #expect(chat.turns.first?.files.count == 1 && provider.starts == 1)
    }

    @Test func aSpentLimitKeepsTheFilesForTheOtherProvider() async throws {
        let chat = try await connected()
        chat.draft = "Look"
        await chat.attach([note()])
        try await eventually { isReady(chat) }
        await chat.loadLocalProviders()
        let files = chat.draftFiles
        provider.scripts = [[FakeRuntime.ended(["status": "failed", "code": "usage_limit", "text": "", "native_ref": .null])]]
        await chat.send()
        #expect(chat.switchOffer?.files == files)
        await chat.acceptSwitch()
        #expect(provider.bodies.last?["provider"] == "codex" && provider.bodies.last?["attachments"] == provider.bodies.first?["attachments"])
    }

    // MARK: While files are read

    /// Attaches a file big enough to still be on its way in when this returns.
    private func reading(_ chat: ChatModel) async throws -> Task<Void, Never> {
        let source = note(String(repeating: "x", count: 9_000_000), name: "big.txt")
        let task = Task { await chat.attach([source]) }
        for _ in 0..<10_000 where !chat.isReadingFiles { await Task.yield() }
        try #require(chat.isReadingFiles)
        return task
    }

    @Test func nothingIsSentWhileAFileIsStillBeingRead() async throws {
        let chat = try await connected()
        chat.draft = "Look"
        let attaching = try await reading(chat)
        await chat.send()  // Return in the box
        #expect(chat.draft == "Look" && hub.count("begin") == 0)
        await attaching.value
        try await eventually { isReady(chat) }
        await chat.send()
        #expect(chat.turns.first?.files.map(\.name) == ["big.txt"])
    }

    @Test func aFileReadForOneMessageNeverLandsOnAnother() async throws {
        let chat = try await connected()
        chat.draft = "Hi"
        await chat.send()
        chat.edit(chat.turns[0])
        let attaching = try await reading(chat)
        chat.cancelEdit()
        await attaching.value
        #expect(chat.draftFiles.isEmpty && copies == 0 && chat.attachProblem?.contains("Attach them again") == true)
        #expect(chat.filesProblem == nil)
    }

    @Test func askingFromAnotherScreenLeavesTheDraftAndItsFiles() async throws {
        let chat = try await connected()
        chat.draft = "Private"
        await chat.attach([note()])
        let draft = chat.currentDraft
        let store = AppStore(chat: chat, liveDataOnly: true)
        store.sendToBT("Which event moves?")
        try await eventually { hub.count("begin") == 1 && !chat.isSending }
        #expect(hub.turnFiles["s-1-0"] == [] && chat.turns.first?.text == "Which event moves?" && chat.currentDraft == draft)
    }

    // MARK: Interruptions

    @Test func removingAFileIgnoresItsLateAnswer() async throws {
        let chat = try await connected()
        uploads.hold = true
        await chat.attach([note()])
        let file = try #require(chat.draftFiles.first)
        try await eventually { uploads.isWaiting }
        chat.remove(file)
        uploads.release()
        try await eventually { hub.uploads[file.id] != nil }
        try await Task.sleep(for: .milliseconds(30))
        #expect(chat.draftFiles.isEmpty && chat.files?.uploads.isEmpty == true && chat.filesProblem == nil && copies == 0)
        chat.draft = "Plain"
        await chat.send()
        #expect(hub.turnFiles["s-1-0"] == [])
    }

    @Test func anUploadThatFailsCanBeTriedAgain() async throws {
        let chat = try await connected()
        uploads.failure = ChatServerError(status: 415, body: Data(#"{"detail":"No."}"#.utf8))
        await chat.attach([note()])
        let file = try #require(chat.draftFiles.first)
        try await eventually { chat.files?.uploads[file.id] == .failed("No.") }
        #expect(chat.filesProblem?.contains("remove it") == true)
        uploads.failure = nil
        chat.retry(file)
        try await eventually { isReady(chat) }
        #expect(uploads.sent == [file.id, file.id])
    }

    @Test func aLostConnectionUploadsAgainByItself() async throws {
        let chat = try await connected()
        uploads.failure = URLError(.networkConnectionLost)
        chat.draft = "Look"
        await chat.attach([note()])
        try await eventually { chat.filesProblem?.contains("didn't upload") == true }
        hub.goDown()
        try await eventually { chat.isReachable == false }
        uploads.failure = nil
        hub.isUp = true
        try await eventually { isReady(chat) }
        #expect(chat.draft == "Look" && hub.count("begin") == 0)
    }

    @Test func theDraftAndItsFilesSurviveARestart() async throws {
        hub.isUp = false
        let first = try launch()
        first.draft = "Half a thought"
        await first.attach([note(), .data(Self.picture(), name: "a.png")])
        first.serverAddress = ""
        try Data("stray".utf8).write(to: folder.appendingPathComponent("left-over.txt"))
        hub.isUp = true
        let second = try launch()
        #expect(second.draft == "Half a thought" && second.draftFiles.map(\.name) == ["notes.txt", "a.png"] && copies == 2)
        try await eventually { isReady(second) }
        #expect(hub.count("begin") == 0)
        await second.send()
        #expect(second.turns.first?.files.count == 2)
        try await eventually { !FileManager.default.fileExists(atPath: self.setup.root.appendingPathComponent("BT Dev/direct/draft.json").path) }
    }

    @Test func aVisitToInboxSavesTheDraftOnce() async throws {
        let chat = try await connected()
        await chat.select("other")
        chat.draft = "Half a thought"
        await chat.attach([note()])
        let draft = chat.currentDraft
        let visit = InboxVisit(chat: chat, pitchID: "p")
        await visit.begin()
        #expect(chat.currentDraft.isEmpty && chat.files?.loadDraft() == draft)
        await visit.end()
        #expect(chat.currentDraft == draft && chat.files?.loadDraft() == draft)
    }

    /// BT closed while the message was on its way, and it never arrived.
    @Test func anUnsentMessageComesBackWithItsFiles() async throws {
        let first = try await connected()
        first.draft = "Look"
        await first.attach([note()])
        try await eventually { isReady(first) }
        let files = first.draftFiles
        hub.dropRequest = "begin"
        hub.isUp = false
        await first.send()
        #expect(setup.pending?.files == files)
        first.serverAddress = ""
        hub.isUp = true
        let second = try launch()
        try await eventually { second.draft == "Look" && isReady(second) }
        #expect(second.draftFiles == files && provider.starts == 0 && setup.pending == nil)
    }

    // MARK: Versions

    @Test func anEditKeepsItsFilesAndTheDraftComesBack() async throws {
        let chat = try await connected()
        chat.draft = "Look"
        await chat.attach([note()])
        try await eventually { isReady(chat) }
        await chat.send()
        chat.draft = "Later"
        await chat.attach([note("later", name: "later.txt")])
        chat.edit(chat.turns[0])
        #expect(chat.draftFiles.map(\.name) == ["notes.txt"] && isReady(chat))
        // Another Mac sent it, so there is no copy here.
        for name in try FileManager.default.contentsOfDirectory(atPath: folder.path) { try FileManager.default.removeItem(at: folder.appendingPathComponent(name)) }
        await chat.send()
        #expect(chat.branchID == "b-1" && chat.turns[0].files.map(\.name) == ["notes.txt"] && copies == 1)
        #expect(chat.draft == "Later" && chat.draftFiles.map(\.name) == ["later.txt"])
        await chat.askAgain(chat.turns[0])
        #expect(chat.branchID == "b-2" && chat.turns[0].files.map(\.name) == ["notes.txt"] && chat.draft == "Later")
    }

    /// The server ties a stored file to its conversation, so another one needs its own upload.
    @Test func anEditTakenToAnotherChatUploadsItsFilesAnew() async throws {
        let chat = try await connected()
        chat.draft = "Look"
        await chat.attach([note()])
        try await eventually { isReady(chat) }
        await chat.send()
        let old = try #require(chat.turns.first?.files.first)
        chat.edit(chat.turns[0])
        chat.draft = "Look closer"
        chat.startNewConversation()
        #expect(chat.draft == "Look closer" && !isReady(chat))
        try await eventually { isReady(chat) }
        #expect(chat.draftFiles.map(\.name) == ["notes.txt"] && chat.draftFiles.first?.id != old.id && uploads.sent.count == 2)
    }

    @Test func leavingInboxDuringAnEditKeepsTheDraftsApart() async throws {
        let chat = try await connected()
        hub.history["p"] = [("user", "Yes"), ("bt", "Done")]
        chat.draft = "Half a thought"
        let visit = InboxVisit(chat: chat, pitchID: "p")
        await visit.begin()
        chat.edit(chat.turns[0])
        await visit.end()
        #expect(chat.editing == nil && chat.draft == "Half a thought")
    }

    @Test func anEditSavedBeforeARestartFetchesItsFileAgain() async throws {
        let first = try await connected()
        first.draft = "Look"
        await first.attach([note()])
        try await eventually { isReady(first) }
        await first.send()
        for name in try FileManager.default.contentsOfDirectory(atPath: folder.path) { try FileManager.default.removeItem(at: folder.appendingPathComponent(name)) }
        first.edit(first.turns[0])
        first.draft = "Look closer"
        first.saveDraft()
        // Leaving the server cancels the edit, which quitting doesn't.
        let files = try #require(first.files), saved = files.loadDraft()
        first.serverAddress = ""
        try files.save(saved)
        let second = try await connected()
        try await eventually { isReady(second) }
        #expect(second.draft == "Look closer" && second.draftFiles.count == 1 && copies == 1)
    }

    @Test func anEditWhosePlaceIsGoneStillUploadsItsFiles() async throws {
        let chat = try await connected()
        await chat.attach([note()])
        let file = try #require(chat.draftFiles.first)
        try await eventually { isReady(chat) }
        chat.draftFiles = []
        chat.files?.forgetServer()
        chat.restore("Look", [file], DirectTurnCoordinator.Edit(branchID: "main", after: "gone"), in: "s-9")
        try await eventually { isReady(chat) }
        #expect(chat.draft == "Look" && chat.draftFiles == [file])
    }

    @Test func removingAFileFromAnEditLeavesTheOldVersionAlone() async throws {
        let chat = try await connected()
        chat.draft = "Look"
        await chat.attach([note()])
        try await eventually { isReady(chat) }
        await chat.send()
        chat.edit(chat.turns[0])
        chat.remove(chat.draftFiles[0])
        #expect(copies == 1)
        await chat.send()
        #expect(chat.turns[0].files.isEmpty && hub.turnFiles["s-1-0"]?.count == 1)
    }

    // MARK: What can be attached

    @Test func unusableFilesAreNamed() async throws {
        let chat = try await connected()
        let big = setup.root.appendingPathComponent("big.txt")
        try Data(count: ChatFile.maxBytes + 1).write(to: big)
        await chat.attach([
            .file(big), .file(setup.root), .data(Data([0, 1, 2]), name: "tool.bin"), .data(Data(), name: "empty.txt"),
            .data(Self.picture().prefix(20), name: "broken.png"), .data(Self.picture(8001), name: "wide.png"), note(),
        ])
        #expect(chat.draftFiles.map(\.name) == ["notes.txt"])
        for name in ["big.txt", "tool.bin", "empty.txt", "broken.png", "wide.png"] { #expect(chat.attachProblem?.contains(name) == true) }
        await chat.attach((0..<12).map { note("\($0)") })
        #expect(chat.draftFiles.count == 10 && chat.attachProblem?.contains("up to 10") == true && copies == 10)
    }

    @Test func theTypeIsReadFromTheBytesAsOnTheServer() {
        #expect(ChatFile.mediaType(of: Self.picture()) == "image/png" && ChatFile.mediaType(of: Data([0xFF, 0xD8, 0xFF, 0])) == "image/jpeg")
        #expect(ChatFile.mediaType(of: Data("GIF89a".utf8)) == "image/gif" && ChatFile.mediaType(of: Data("RIFF....WEBP".utf8)) == "image/webp")
        #expect(ChatFile.mediaType(of: Data("héllo\n".utf8)) == "text/plain" && ChatFile.mediaType(of: Data("a\u{1B}[31m".utf8)) == nil)
        #expect(ChatFile.mediaType(of: Data("%PDF".utf8) + Data([0xE2])) == nil)
        // An id from the server never becomes another path.
        #expect(ChatFile(id: "../../x", name: "x", mediaType: "text/plain", size: 1, sha256: "").url(in: folder) == nil)
    }

    /// Quick Look renders a web page by its name, so text keeps an ending only when it's shown as text.
    @Test(arguments: [
        ("notes.txt", "text/plain", "notes.txt"), ("list.md", "text/plain", "list.md"), ("main.py", "text/plain", "main.py"),
        ("data.json", "text/plain", "data.json"), ("page.html", "text/plain", "page.html.txt"), ("logo.svg", "text/plain", "logo.svg.txt"),
        ("link.webloc", "text/plain", "link.webloc.txt"), ("Makefile", "text/plain", "Makefile.txt"), ("photo.JPG", "image/jpeg", "photo.JPG"),
        ("photo.png", "image/jpeg", "photo.png.jpg"), ("../../.zshrc", "text/plain", "-..-.zshrc.txt"), ("..", "text/plain", "File.txt"),
    ])
    func quickLookNamesTheFileAsItWasSent(name: String, type: String, shown: String) {
        #expect(ChatFile(id: UUID().uuidString, name: name, mediaType: type, size: 1, sha256: "").previewName == shown)
    }

    @Test func aPreviewIsACopyThatTheNextLaunchRemoves() async throws {
        let chat = try await connected()
        await chat.attach([note()])
        let (files, file) = (try #require(chat.files), try #require(chat.draftFiles.first))
        let url = try await files.preview(of: file)
        let text = try String(contentsOf: url, encoding: .utf8)
        #expect(url.lastPathComponent == "notes.txt" && text == "inside")
        #expect(try await files.preview(of: file) == url)
        files.keepOnly([file])
        #expect(!FileManager.default.fileExists(atPath: url.path) && copies == 1)
        // Removing the file removes it too.
        let again = try await files.preview(of: file)
        chat.remove(file)
        #expect(!FileManager.default.fileExists(atPath: again.path))
    }

    @Test func imagesGoOnlyToModelsKnownToTakeThem() async throws {
        let chat = try await connected()
        func model(_ id: String, images: Bool) -> RuntimeModel {
            RuntimeModel(id: id, name: id.capitalized, isDefault: images, efforts: [], inputTypes: ["text", "image"], context: nil, fileLimits: images ? ["image": 5_000] : nil)
        }
        chat.runtimes["claude"] = .available(RuntimeReport(
            status: ProviderStatus(key: "claude", installed: true, version: "1", signedIn: true, accountLabel: nil, status: "ready", resetAt: nil, message: nil),
            models: [model("opus", images: true), model("sonnet", images: false)], capabilities: nil
        ))
        chat.draft = "Look"
        await chat.attach([.data(Self.picture(), name: "a.png")])
        try await eventually { isReady(chat) }
        chat.pick(ModelChoice(provider: "claude", model: "sonnet"))
        #expect(chat.filesProblem?.contains("can't send images to Sonnet") == true)
        await chat.send()
        #expect(hub.count("begin") == 0 && chat.draftFiles.count == 1)
        chat.pick(ModelChoice(provider: "claude", model: "opus"))
        #expect(chat.filesProblem == nil)
        let large = ChatFile(id: "x", name: "l.png", mediaType: "image/png", size: 5_001, sha256: "")
        #expect(chat.imageProblem([large], for: chat.choice)?.contains("too large") == true)
    }

    @Test func pastedTextStaysText() throws {
        let board = NSPasteboard(name: .init("bt-test-\(UUID().uuidString)"))
        defer { board.releaseGlobally() }
        func pasted(_ write: (NSPasteboard) -> Void) -> [ComposerFiles.Source] {
            board.clearContents()
            write(board)
            return ComposerFiles.Source.pasted(from: board)
        }
        #expect(pasted { $0.setString("Hi", forType: .string) }.isEmpty)
        #expect(pasted { $0.setString("Hi", forType: .string); $0.setData(Self.picture(), forType: .png) }.isEmpty)
        #expect(try pasted { $0.setData(Self.picture(), forType: .png) }.first?.read().0 == "Pasted image.png")
        let tiff = try #require(NSBitmapImageRep(data: Self.picture())?.tiffRepresentation)
        let converted = try #require(pasted { $0.setData(tiff, forType: .tiff) }.first?.read().1)
        #expect(ChatFile.mediaType(of: converted) == "image/png")
        let file = setup.root.appendingPathComponent("dropped.txt")
        try FileManager.default.createDirectory(at: setup.root, withIntermediateDirectories: true)
        try Data("x".utf8).write(to: file)
        #expect(try pasted { $0.writeObjects([file as NSURL]) }.first?.read().0 == "dropped.txt")
    }

    // MARK: Activity and compaction

    @Test func whatWentWrongShowsWithoutOpeningTheSteps() {
        let good = ActivityStep.tool(id: "a", name: "roadmap_get", worked: true), bad = ActivityStep.tool(id: "b", name: "roadmap_get", worked: false)
        #expect(ChatText.activity([good, good], isThinking: false) == "Worked on this · 2 steps" && ![good, good].contains(where: \.isProblem))
        #expect(ChatText.activity([good, bad], isThinking: false) == "Worked on this · 2 steps, 1 didn't work" && bad.isProblem)
        #expect(ChatText.activity([bad, .declined("command"), good], isThinking: true) == "Read a project's roadmap · 3 steps, 2 didn't work")
        #expect(ChatText.activity([bad], isThinking: false) == "Read a project's roadmap: didn't work")
    }

    @Test func whatTheProviderReportsStaysWithTheReply() async throws {
        let chat = try await connected()
        func activity(_ body: [String: JSONValue]) -> RuntimeFrame { RuntimeFrame(.activity, id: "t", body: body) }
        provider.scripts = [[
            activity(["step": "reasoning", "item": "a", "text": "Check "]), activity(["step": "reasoning", "item": "a", "text": "the week"]),
            RuntimeFrame(.toolRequest, id: "c1", body: ["turn": "t", "name": "calendar_list_events", "arguments": ["start": 3]]),
            activity(["step": "declined", "name": "command"]), activity(["step": "new"]), FakeRuntime.ended(),
        ]]
        chat.draft = "Hi"
        await chat.send()
        let steps = try #require(chat.pastActivity[chat.turns.last?.id ?? ""]?.steps)
        #expect(steps.count == 3 && steps[0] == .reasoning(item: "a", text: "Check the week") && steps[2] == .declined("command"))
        #expect(ChatText.step(steps[2]).contains("a shell command"))
        #expect([ActivityStep.tool(id: "c", name: "x", worked: nil)].settling("c", worked: false) == [.tool(id: "c", name: "x", worked: false)])

        let relaunched = try launch()
        try await eventually { relaunched.isReachable == true }
        await relaunched.select("s-1")
        let kept = relaunched.steps(of: try #require(relaunched.turns.last))
        #expect(kept.map(ChatText.step(_:)) == steps.map(ChatText.step(_:)))
        #expect(kept.first == .reasoning(item: "", text: ""))  // what it thought isn't kept
    }

    @Test func stepsFromTheServerShowUnderOldReplies() throws {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        func turn(_ steps: String) throws -> ChatTurn {
            try decoder.decode(ChatTurn.self, from: Data(#"{"id":"t","ts":1,"role":"bt","text":"Hi","compute":"claude"\#(steps)}"#.utf8))
        }
        let chat = ChatModel()
        // A kind only a newer app knows is left out.
        let known = try turn(#","steps":[{"kind":"new","name":"","worked":null},{"kind":"tool","name":"load_skill","worked":false}]"#)
        #expect(chat.steps(of: known) == [.tool(id: "", name: "load_skill", worked: false)])
        #expect(try chat.steps(of: turn("")).isEmpty && chat.steps(of: turn(#","steps":[]"#)).isEmpty)
    }

    @Test(arguments: [true, false])
    func compactionIsPendingUntilTheProviderAnswers(works: Bool) async throws {
        let chat = try await connected()
        provider.capabilities = ProviderCapabilities(host: "mac", profile: "mac-dev", provider: "claude", version: "1", models: nil, controls: ProviderControls(compaction: .supported))
        chat.draft = "Hi"
        await chat.send()
        await chat.loadLocalProviders()
        #expect(chat.offersCompaction)
        let (gate, open) = AsyncStream<Void>.makeStream()
        provider.onCompact = {
            for await _ in gate { break }
            if !works { throw DirectChannel.Lost() }
        }
        let compacting = Task { await chat.compact() }
        try await eventually { provider.compacted.count == 1 }
        #expect(chat.isCompacting && chat.isSending && chat.notice == nil && chat.errorMessage == nil)
        #expect(provider.compacted[0]["resume_ref"] == "native-1" && provider.compacted[0]["session_id"] == "s-1")
        chat.draft = "More"
        await chat.send()
        #expect(chat.draft == "More" && hub.count("begin") == 1)
        open.yield()
        await compacting.value
        #expect(!chat.isCompacting && (chat.notice != nil) == works && (chat.errorMessage != nil) == !works)
        #expect(chat.turns.count == 2 && hub.history["s-1"]?.count == 2)
    }

    @Test func compactionIsOfferedOnlyWhereItsKnownToWork() async throws {
        let chat = try await connected()
        chat.draft = "Hi"
        await chat.send()
        await chat.loadLocalProviders()
        #expect(!chat.offersCompaction)
    }
}

private func PrivateFileMode(_ path: String) throws -> Int {
    try #require(FileManager.default.attributesOfItem(atPath: path)[.posixPermissions] as? Int)
}
