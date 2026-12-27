import SwiftUI

/// Which messages of a chat are drawn. Laying out a few hundred takes half a second, so a chat opens with its
/// newest ones and draws the ones before them as the reader gets near. A lazy stack would do that by itself, but it
/// guesses the height of what it hasn't drawn, and then can't find the end of a long chat to scroll to.
struct ThreadWindow: Equatable {
    static let opening = 20
    static let step = 12

    /// The oldest message drawn, or nil for only the newest ones.
    private(set) var first: ChatTurn.ID?
    /// How often older messages were drawn because the reader got near them.
    private(set) var reads = 0
    /// Whether the chat has scrolled to where it opens. Before that it is laid out from its top, which isn't the reader getting near.
    private(set) var hasOpened = false

    func start(in turns: [ChatTurn]) -> Int {
        turns.firstIndex { $0.id == first } ?? max(0, turns.count - Self.opening)
    }

    /// Keeps its place while messages are added below.
    func pinned(in turns: [ChatTurn]) -> ThreadWindow {
        guard !turns.isEmpty else { return ThreadWindow() }
        return ThreadWindow(first: turns[start(in: turns)].id, reads: reads, hasOpened: hasOpened && turns.contains { $0.id == first })
    }

    func opened() -> ThreadWindow { ThreadWindow(first: first, reads: reads, hasOpened: true) }

    func earlier(in turns: [ChatTurn]) -> ThreadWindow {
        guard !turns.isEmpty else { return self }
        return ThreadWindow(first: turns[max(0, start(in: turns) - Self.step)].id, reads: reads + 1, hasOpened: hasOpened)
    }

    /// Reaches back to a message the reader asked for.
    func showing(_ id: ChatTurn.ID, in turns: [ChatTurn]) -> ThreadWindow {
        guard let index = turns.firstIndex(where: { $0.id == id }), index < start(in: turns) else { return self }
        return ThreadWindow(first: turns[index].id, reads: reads, hasOpened: hasOpened)
    }
}

/// Calls `draw` when the oldest message drawn comes within a screen of being read.
struct DrawsEarlier: ViewModifier {
    let isWatched: Bool
    let draw: () -> Void

    func body(content: Content) -> some View {
        content.onGeometryChange(for: Bool.self) { geometry in
            guard isWatched, let shown = geometry.bounds(of: .scrollView)?.height else { return false }
            return geometry.frame(in: .scrollView).minY > -shown
        } action: { isNear in
            // Not during layout, which can't change what is drawn.
            if isNear { DispatchQueue.main.async(execute: draw) }
        }
    }
}

/// Behind the thread. When older messages are drawn above the reader, it scrolls by the height they added, in the same
/// layout, so nothing on screen moves. Scrolling back to a message instead is a frame late while the reader scrolls.
struct KeepsPlace: NSViewRepresentable {
    let drawn: ThreadWindow

    func makeNSView(context: Context) -> Backing { Backing() }

    func updateNSView(_ view: Backing, context: Context) {
        if view.reads != drawn.reads { view.isWaiting = drawn.reads > 0 }
        view.reads = drawn.reads
    }

    final class Backing: NSView {
        var reads = 0
        var isWaiting = false

        override func setFrameSize(_ size: NSSize) {
            let added = size.height - frame.height
            super.setFrameSize(size)
            guard isWaiting, added > 0, let scroll = enclosingScrollView else { return }
            isWaiting = false
            let clip = scroll.contentView
            clip.scroll(to: NSPoint(x: clip.bounds.minX, y: clip.bounds.minY + added))
            scroll.reflectScrolledClipView(clip)
        }
    }
}

/// Whether the reader is at the end of a chat, where a reply that arrives is followed.
/// Not observed, because it changes with every frame of a scroll.
@MainActor final class ReaderPlace {
    /// Set when BT itself goes to the end or to another message.
    var isAtEnd = true
    private var offset: CGFloat = 0

    /// `distance` is how much of the chat is below what's shown.
    func moved(to offset: CGFloat, below distance: CGFloat) {
        // The thread's own padding stays below the end it scrolls to. A longer distance without a scroll up is a piece
        // of the reply that hasn't been scrolled to yet.
        if distance <= 40 { isAtEnd = true } else if offset < self.offset { isAtEnd = false }
        self.offset = offset
    }
}

extension View {
    /// On what a scroll view scrolls.
    func keeps(_ reader: ReaderPlace) -> some View {
        onGeometryChange(for: CGPoint?.self) { geometry in
            guard let shown = geometry.bounds(of: .scrollView)?.height else { return nil }
            let frame = geometry.frame(in: .scrollView)
            return CGPoint(x: -frame.minY, y: frame.maxY - shown)
        } action: { place in
            if let place { reader.moved(to: place.x, below: place.y) }
        }
    }
}
