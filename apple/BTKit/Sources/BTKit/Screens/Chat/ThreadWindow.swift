import SwiftUI

/// Which messages of a chat are drawn. Laying out a few hundred takes half a second, so a chat opens with its
/// newest ones and draws the ones before them as the reader gets near. A lazy stack would do that by itself, but it
/// guesses the height of what it hasn't drawn, and then can't find the end of a long chat to scroll to.
struct ThreadWindow: Equatable {
    static let opening = 20
    static let step = 6

    /// The oldest message drawn, or nil for only the newest ones.
    private(set) var first: ChatTurn.ID?
    /// Where the message that was the oldest one drawn has to stay, now that others are above it.
    private(set) var kept: Kept?

    struct Kept: Equatable {
        let id: ChatTurn.ID
        let place: UnitPoint
    }

    func start(in turns: [ChatTurn]) -> Int {
        turns.firstIndex { $0.id == first } ?? max(0, turns.count - Self.opening)
    }

    /// Keeps its place while messages are added below.
    func pinned(in turns: [ChatTurn]) -> ThreadWindow { ThreadWindow(first: turns.isEmpty ? nil : turns[start(in: turns)].id) }

    func earlier(in turns: [ChatTurn], keeping place: UnitPoint) -> ThreadWindow {
        guard !turns.isEmpty else { return self }
        let start = start(in: turns)
        return ThreadWindow(first: turns[max(0, start - Self.step)].id, kept: Kept(id: turns[start].id, place: place))
    }

    /// Reaches back to a message the reader asked for.
    func showing(_ id: ChatTurn.ID, in turns: [ChatTurn]) -> ThreadWindow {
        guard let index = turns.firstIndex(where: { $0.id == id }), index < start(in: turns) else { return self }
        return ThreadWindow(first: turns[index].id)
    }
}

/// Calls `draw` when the oldest message drawn comes within a screen of being read. `draw` gets the anchor that scrolls
/// that message back to where it is, once older ones are above it.
struct DrawsEarlier: ViewModifier {
    let isWatched: Bool
    let draw: (UnitPoint) -> Void
    @State private var place = Place()

    /// Not observed, because it changes with every frame of a scroll.
    @MainActor private final class Place { var anchor: UnitPoint? }

    func body(content: Content) -> some View {
        content.onGeometryChange(for: UnitPoint?.self) { geometry in
            guard isWatched, let shown = geometry.bounds(of: .scrollView)?.height else { return nil }
            let top = geometry.frame(in: .scrollView).minY
            guard top > -shown else { return nil }
            let room = shown - geometry.size.height
            return UnitPoint(x: 0, y: top / (abs(room) < 1 ? 1 : room))
        } action: { anchor in
            let isWaiting = place.anchor != nil
            place.anchor = anchor
            guard anchor != nil, !isWaiting else { return }
            // A chat that opens is laid out from its top before it scrolls to its end.
            DispatchQueue.main.async {
                guard let anchor = place.anchor else { return }
                place.anchor = nil
                draw(anchor)
            }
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
