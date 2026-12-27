import AppKit
import SwiftData
import SwiftUI
import Testing
@testable import BTKit

/// How much main-thread time the Mac 11 window costs for what the owner does most. `make bench` runs it in an
/// optimized build; `make test` skips it. The window, models and views are the app's own. Only the server and the
/// provider are fakes, so a run never waits for a network or a model.
///
/// Main-thread CPU time decides whether the window keeps up, and other programs disturb it less than wall time.
@MainActor
@Suite(.serialized, .enabled(if: ProcessInfo.processInfo.environment["BT_BENCH"] != nil)) struct ClientBenchmark {
    private static let session = "s-long"
    private static let turns = 200
    private static let rounds = Int(ProcessInfo.processInfo.environment["BT_BENCH"] ?? "") ?? 5

    @Test func measure() async throws {
        let app = try await BenchmarkApp(turns: Self.turns, session: Self.session)
        defer { app.close() }
        var results: [(name: String, samples: [Double])] = []

        @MainActor func record(_ name: String, per steps: Int = 1, _ work: @MainActor () async throws -> Void) async throws {
            let start = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID)
            try await work()
            let spent = Double(clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - start) / 1e6 / Double(steps)
            if let index = results.firstIndex(where: { $0.name == name }) { results[index].samples.append(spent) } else { results.append((name, [spent])) }
        }

        for round in 0...Self.rounds {
            if round == 1 { results = [] }  // the first round fills caches
            app.router.select(.chat)
            app.chat.startNewConversation()
            try await app.settle()

            try await record("open a chat with \(Self.turns) messages") {
                await app.chat.select(Self.session)
                try await app.settle()
            }
            let shown = app.chat.turns.count
            #expect(shown >= Self.turns)
            try #expect(app.isAtBottom, "the chat didn't open at its newest message")

            try await Task.sleep(for: .milliseconds(250))  // then it's ready to draw older messages
            try await app.settle()
            try #expect(app.isAtBottom, "it left its newest message")
            // Fast for reading: 120 points a frame is 7,200 a second. The messages come into view for the first time.
            try await record("scroll up in it, per frame", per: 60) { try await app.scroll(by: -120, frames: 60) }
            try await record("type in it, per letter", per: 20) {
                for letter in "Twenty letters typed" {
                    app.chat.draft.append(letter)
                    try await app.settle()
                }
            }
            app.chat.draft = ""
            try await app.settle()
            try await record("one second passing in it", per: 10) {
                for _ in 0..<10 {
                    app.clock.now += 1
                    app.store.tick()
                    try await app.settle()
                }
            }
            try await app.stream("stream into it, per update", record: record)
            #expect(app.chat.turns.count == shown + 2)
            try #expect(app.isAtBottom, "the end of the reply isn't on screen")
            if round == Self.rounds { try app.draw("chat") }

            app.chat.startNewConversation()
            try await app.settle()
            try await app.stream("stream into a new chat, per update", record: record)

            await app.chat.select(Self.session)
            try await app.settle()
            try await record("leave the chat for Home and come back") {
                app.router.select(.home)
                try await app.settle()
                app.router.select(.chat)
                try await app.settle()
            }
            app.router.select(.home)
            try await app.settle()
            try await record("one second passing on Home", per: 10) {
                for _ in 0..<10 {
                    app.clock.now += 1
                    app.store.tick()
                    try await app.settle()
                }
            }
            if round == Self.rounds { try app.draw("home") }

            // Last, because it leaves every message drawn.
            app.router.select(.chat)
            app.chat.startNewConversation()
            try await app.settle()
            await app.chat.select(Self.session)
            try await app.settle()
            try await Task.sleep(for: .milliseconds(250))
            try await app.settle()
            var screens = 0
            try await record("scroll up through all of it, in total") { screens = try await app.scrollToTheFirstMessage() }
            #expect(screens > Self.turns / 10, "it stopped before the first message")
            if round == Self.rounds { print("BENCH scrolled \(screens) screens") }
        }

        #expect(app.chat.errorMessage == nil)
        print("BENCH main-thread ms: median (lowest to highest) of \(Self.rounds) rounds")
        for (name, samples) in results {
            let sorted = samples.sorted()
            print("BENCH \(name)\t\(Self.format(sorted[sorted.count / 2]))\t\(Self.format(sorted[0]))\t\(Self.format(sorted[sorted.count - 1]))")
        }
    }

    private static func format(_ value: Double) -> String { String(format: "%.3f", value) }
}

/// The Mac 11 window over fakes, off the edge of the screen.
@MainActor
final class BenchmarkApp {
    private static let deltas = 60

    private var replies = 0

    let setup = DirectSetup()
    let chat: ChatModel
    let store: AppStore
    let router: Mac11Router
    let window: NSWindow
    private let host: NSView
    /// Kept until the tests end: closing a window wakes its clock for one last tick, which still reads the focus log.
    private static var containers: [ModelContainer] = []

    init(turns: Int, session: String) async throws {
        let hub = setup.hub
        for index in 0..<60 { hub.history["s-\(index)-short"] = [("user", "Hi"), ("bt", "Hello")] }
        hub.history[session] = (0..<turns).map { $0.isMultiple(of: 2) ? ("user", Self.question($0)) : ("bt", Self.reply($0)) }
        chat = ChatModel(direct: try setup.coordinator(), defaults: UserDefaults(suiteName: UUID().uuidString)!, makeAPI: { _ in HubAPI(hub: hub) })
        let container = try ModelContainer(for: FocusSession.self, configurations: ModelConfiguration(isStoredInMemoryOnly: true))
        Self.containers.append(container)
        let clock = TestClock(Date(timeIntervalSince1970: 1_798_000_000))
        let pomodoro = PomodoroModule(
            modelContext: container.mainContext, defaults: UserDefaults(suiteName: UUID().uuidString)!, notifier: FakeNotifier(),
            now: { clock.now }
        )
        store = AppStore(clock: { clock.now }, chat: chat, pomodoro: pomodoro, liveDataOnly: true)
        router = Mac11Router(store: store)
        window = NSWindow(contentRect: NSRect(x: -4000, y: -4000, width: 1440, height: 900), styleMask: [.titled, .resizable], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        host = NSHostingView(rootView: Mac11Shell(store: store, router: router))
        window.contentView = host
        window.orderBack(nil)
        self.clock = clock
        chat.serverAddress = "http://127.0.0.1:8081"
        try await eventually { [chat] in chat.isReachable == true && !chat.sessions.isEmpty }
        await chat.loadLocalProviders()
        try await settle()
    }

    let clock: TestClock

    /// Lets pending work run, then lays out and draws what changed, as one frame does.
    func settle() async throws {
        try await Task.sleep(for: .milliseconds(1))
        host.layoutSubtreeIfNeeded()
        window.displayIfNeeded()
        CATransaction.flush()
        // What the frame put off runs before the next event, as in the app's own run loop.
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
    }

    /// One reply, `deltas` pieces long. Only the pieces are measured.
    func stream(_ name: String, record: @MainActor (String, Int, @MainActor () async throws -> Void) async throws -> Void) async throws {
        setup.provider.scripts = [[]]
        setup.provider.hold = true
        let before = setup.provider.starts
        let sending = Task { await chat.send("And then?") }
        try await eventually { [setup] in setup.provider.starts == before + 1 }
        try await settle()
        // New text each time, so nothing parsed for an earlier reply helps.
        replies += 1
        let text = "Reply \(replies). " + Self.reply(1) + "\n\n\(replies) " + Self.reply(3) + "\n\n\(replies) " + Self.reply(5)
        let size = text.count / Self.deltas + 1
        let pieces = stride(from: 0, to: text.count, by: size).map { String(text.dropFirst($0).prefix(size)) }
        try await record(name, pieces.count) {
            var said = 0
            for piece in pieces {
                setup.provider.say(piece)
                said += piece.count
                while chat.streamingText?.count != said { await Task.yield() }
                try await settle()
            }
        }
        setup.provider.finish(FakeRuntime.ended(["text": .string(text)]))
        await sending.value
        try await settle()
    }

    private var thread: NSScrollView { get throws { try #require(scrollViews(in: host).max { $0.frame.width < $1.frame.width }) } }

    var isAtBottom: Bool {
        get throws {
            let thread = try thread
            return try abs(#require(thread.documentView).frame.height - thread.documentVisibleRect.maxY) < 40  // the thread's own padding, below the end it scrolls to
        }
    }

    var height: Double { get throws { try #require(thread.documentView).frame.height } }

    var offset: Double { get throws { try thread.contentView.bounds.minY } }

    func scroll(by points: Double, frames: Int) async throws {
        let thread = try thread
        // From the end, because older messages may be added above.
        @MainActor func distance() -> Double { (thread.documentView?.frame.height ?? 0) - thread.contentView.bounds.minY }
        let start = distance()
        for _ in 0..<frames {
            thread.contentView.scroll(to: NSPoint(x: 0, y: thread.contentView.bounds.minY + points))
            thread.reflectScrolledClipView(thread.contentView)
            try await settle()
        }
        #expect(abs(distance() - start + points * Double(frames)) < 2, "it jumped or stopped")
    }

    /// A screen at a time, until nothing older is drawn. Returns how many screens that took.
    func scrollToTheFirstMessage() async throws -> Int {
        let thread = try thread
        var (screens, atTop) = (0, 0)
        while atTop < 3 {
            atTop = thread.contentView.bounds.minY < 1 ? atTop + 1 : 0
            if atTop == 0 { screens += 1 }
            thread.contentView.scroll(to: NSPoint(x: 0, y: max(0, thread.contentView.bounds.minY - thread.contentSize.height)))
            thread.reflectScrolledClipView(thread.contentView)
            try await settle()
        }
        return screens
    }

    func scrollToTheEnd() async throws {
        let thread = try thread
        thread.contentView.scroll(to: NSPoint(x: 0, y: (thread.documentView?.frame.height ?? 0) - thread.contentSize.height))
        thread.reflectScrolledClipView(thread.contentView)
        try await settle()
    }

    private func scrollViews(in view: NSView) -> [NSScrollView] {
        view.subviews.flatMap { scrollViews(in: $0) } + [view as? NSScrollView].compactMap(\.self)
    }

    /// Set BT_RENDER to a folder to check that the window drew what was measured.
    func draw(_ name: String) throws {
        guard let folder = ProcessInfo.processInfo.environment["BT_RENDER"], let image = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return }
        host.cacheDisplay(in: host.bounds, to: image)
        try image.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: folder).appendingPathComponent("\(name).png"))
    }

    func close() {
        window.contentView = nil
        window.close()
    }

    private static func question(_ index: Int) -> String { "Question \(index): what changed in the parser this week, and does the release still fit before Friday?" }

    private static func reply(_ index: Int) -> String {
        """
        Here is what I found for **question \(index)**. The parser now reads `__init__` as written, and the [release notes](https://example.com/notes) say so.

        - The first fix handles **bold names** inside a list, which used to lose their marks.
        - The second one keeps `code spans` on one line, even when the line is long enough to wrap in this window.
        - The last one is still open, because nobody has decided what an empty fence should show.

        ```swift
        let parts = MarkdownPart.split(text)
        let shown = parts.map { $0.isCode ? code($0) : prose($0) }
        ```

        The release still fits, as long as the review ends on Wednesday. I would move the *documentation* work to next week.
        """
    }
}
