import SwiftUI
import Testing
@testable import BTKit

@Suite struct ThreadWindowTests {
    private func turns(_ range: Range<Int>) -> [ChatTurn] {
        range.map { ChatTurn(id: "m-\($0)", ts: 1, role: "user", text: "", compute: nil) }
    }

    @Test func aChatOpensAtItsNewestMessages() {
        #expect(ThreadWindow().start(in: turns(0..<200)) == 200 - ThreadWindow.opening)
        #expect(ThreadWindow().start(in: turns(0..<3)) == 0)
        #expect(ThreadWindow().start(in: []) == 0)
    }

    @Test func newMessagesDontPushOldOnesOut() {
        let drawn = ThreadWindow().pinned(in: turns(0..<200))
        #expect(drawn.start(in: turns(0..<230)) == 200 - ThreadWindow.opening)
        // Another chat, or another version of this one, starts over.
        #expect(drawn.start(in: turns(500..<700)) == 200 - ThreadWindow.opening)
    }

    @Test func nothingEarlierIsDrawnUntilTheChatHasOpened() {
        let all = turns(0..<200)
        let opened = ThreadWindow().pinned(in: all).opened()
        #expect(!ThreadWindow().pinned(in: all).hasOpened && opened.hasOpened)
        #expect(opened.earlier(in: all).hasOpened && opened.pinned(in: turns(0..<202)).hasOpened)
        #expect(!opened.pinned(in: turns(500..<700)).hasOpened)
    }

    @Test func readingBackDrawsAFewMore() {
        let all = turns(0..<(ThreadWindow.opening + ThreadWindow.step + 4))
        let once = ThreadWindow().earlier(in: all)
        #expect(once.start(in: all) == 4 && once.reads == 1)
        let twice = once.earlier(in: all)
        #expect(twice.start(in: all) == 0 && twice.reads == 2)
        #expect(ThreadWindow().earlier(in: []) == ThreadWindow())
    }

    @MainActor @Test func aReaderAtTheEndIsFollowedUntilTheyScrollUp() {
        let reader = ReaderPlace()
        reader.moved(to: 1000, below: 24)
        // A long piece of the reply arrived; nobody scrolled.
        reader.moved(to: 1000, below: 300)
        #expect(reader.isAtEnd)
        reader.moved(to: 1276, below: 24)
        reader.moved(to: 1200, below: 100)
        #expect(!reader.isAtEnd)
        // More arrives below, and the reader goes down a little without reaching it.
        reader.moved(to: 1200, below: 400)
        reader.moved(to: 1300, below: 300)
        #expect(!reader.isAtEnd)
        reader.moved(to: 1580, below: 20)
        #expect(reader.isAtEnd)
        reader.moved(to: 200, below: 1400)
        reader.moved(to: 200, below: 1500)
        #expect(!reader.isAtEnd)
    }

    @MainActor @Test func aReplyDoesntPullBackAReaderWhoScrolledUp() async throws {
        let app = try await BenchmarkApp(turns: 40, session: "s-long")
        defer { app.close() }
        app.router.select(.chat)
        await app.chat.select("s-long")
        for _ in 0..<5 { try await app.settle() }
        #expect(try app.isAtBottom)

        let provider = app.setup.provider
        provider.scripts = [[]]
        provider.hold = true
        // Sending shows the message, even to a reader who was further up.
        try await app.scroll(by: -120, frames: 5)
        let sending = Task { await app.chat.send("And then?") }
        try await eventually { provider.starts == 1 }
        @MainActor func say(_ text: String) async throws {
            let said = (app.chat.streamingText?.count ?? 0) + text.count
            provider.say(text)
            try await eventually { app.chat.streamingText?.count == said }
            for _ in 0..<3 { try await app.settle() }
        }
        let paragraph = String(repeating: "A line of the reply that is long enough to wrap.\n\n", count: 8)
        try await say(paragraph)
        #expect(try app.isAtBottom)

        try await app.scroll(by: -60, frames: 5)
        let place = try app.offset
        try await say(paragraph)
        #expect(try abs(app.offset - place) < 2)

        // Back at the end, the reply is followed again.
        try await app.scrollToTheEnd()
        try await say(paragraph)
        #expect(try app.isAtBottom)
        provider.finish(FakeRuntime.ended(["text": .string("Done.")]))
        await sending.value
    }

    @MainActor @Test func aFinishedReplyDoesntMoveAReaderInAChatThatWasAlreadyOpen() async throws {
        let app = try await BenchmarkApp(turns: 40, session: "s-long")
        defer { app.close() }
        app.router.select(.chat)
        await app.chat.select("s-long")
        for _ in 0..<5 { try await app.settle() }
        // Coming back draws the chat with its messages already there.
        app.router.select(.home)
        for _ in 0..<5 { try await app.settle() }
        app.router.select(.chat)
        for _ in 0..<5 { try await app.settle() }

        let provider = app.setup.provider
        provider.scripts = [[]]
        provider.hold = true
        let sending = Task { await app.chat.send("And then?") }
        try await eventually { provider.starts == 1 }
        provider.say("One line.")
        try await eventually { app.chat.streamingText == "One line." }
        for _ in 0..<5 { try await app.settle() }
        try await app.scroll(by: -60, frames: 5)
        let place = try app.offset
        provider.finish(FakeRuntime.ended(["text": .string("One line.")]))
        await sending.value
        for _ in 0..<5 { try await app.settle() }
        #expect(try abs(app.offset - place) < 2)
    }

    @MainActor @Test func aSearchResultFromLongAgoIsScrolledTo() async throws {
        let app = try await BenchmarkApp(turns: 80, session: "s-long")
        defer { app.close() }
        app.router.select(.chat)
        await app.chat.select("s-long")
        for _ in 0..<5 { try await app.settle() }
        app.chat.target = app.chat.turns[10].id
        for _ in 0..<5 { try await app.settle() }
        #expect(app.chat.target == nil)
        let below = try app.height - app.offset
        _ = try await app.scrollToTheFirstMessage()
        #expect(try abs(below / app.height - 70 / 80) < 0.05)
    }

    @MainActor @Test func aSmallerWindowKeepsTheNewestMessageInView() async throws {
        let app = try await BenchmarkApp(turns: 40, session: "s-long")
        defer { app.close() }
        app.router.select(.chat)
        await app.chat.select("s-long")
        for _ in 0..<5 { try await app.settle() }
        #expect(try app.isAtBottom)

        app.window.setContentSize(NSSize(width: 1000, height: 600))
        for _ in 0..<5 { try await app.settle() }
        #expect(try app.isAtBottom)

        try await app.scroll(by: -120, frames: 5)
        app.window.setContentSize(NSSize(width: 1000, height: 560))
        for _ in 0..<5 { try await app.settle() }
        #expect(try !app.isAtBottom)
    }

    @Test func aMessageToShowIsDrawn() {
        let all = turns(0..<200)
        #expect(ThreadWindow().showing("m-7", in: all).start(in: all) == 7)
        #expect(ThreadWindow().showing("m-199", in: all) == ThreadWindow())
        #expect(ThreadWindow().showing("gone", in: all) == ThreadWindow())
    }
}
