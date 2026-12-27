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
        let all = turns(0..<30)
        let once = ThreadWindow().earlier(in: all)
        #expect(once.start(in: all) == 10 - ThreadWindow.step && once.reads == 1)
        let twice = once.earlier(in: all)
        #expect(twice.start(in: all) == 0 && twice.reads == 2)
        #expect(ThreadWindow().earlier(in: []) == ThreadWindow())
    }

    @Test func aMessageToShowIsDrawn() {
        let all = turns(0..<200)
        #expect(ThreadWindow().showing("m-7", in: all).start(in: all) == 7)
        #expect(ThreadWindow().showing("m-199", in: all) == ThreadWindow())
        #expect(ThreadWindow().showing("gone", in: all) == ThreadWindow())
    }
}
