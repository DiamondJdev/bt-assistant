import Foundation

/// A stretch of a reply that is all prose or all fenced code. Foundation's inline Markdown parser
/// reads a fence as a code span, which loses the line breaks and shows the language tag.
struct MarkdownPart: Equatable {
    let text: String
    let isCode: Bool

    /// Drops the fence lines. A fence with no end yet, as in a streaming reply, runs to the end of the text.
    static func split(_ text: String) -> [MarkdownPart] {
        var parts: [MarkdownPart] = []
        var lines: [Substring] = []
        var fence: Fence?

        func endPart() {
            if !lines.isEmpty { parts.append(MarkdownPart(text: lines.joined(separator: "\n"), isCode: fence != nil)) }
            lines = []
        }

        // Swift reads CRLF as one character.
        for line in text.split(omittingEmptySubsequences: false, whereSeparator: { $0 == "\n" || $0 == "\r\n" }) {
            if let open = fence {
                if open.isClosed(by: line) {
                    endPart()
                    fence = nil
                } else {
                    lines.append(open.unindent(line))
                }
            } else if let open = Fence(opening: line) {
                endPart()
                fence = open
            } else {
                lines.append(line)
            }
        }
        // The break after an opening fence isn't a line of code yet.
        if fence != nil, lines == [""] { lines = [] }
        endPart()
        return parts
    }
}

/// The line that opens a code block: three or more backticks or tildes, then an optional language.
private struct Fence {
    let mark: Character
    let length: Int
    let indent: Int

    /// Any indent counts, because fences inside lists are indented.
    init?(opening line: Substring) {
        let body = line.drop(while: \.isWhitespace)
        guard let mark = body.first, mark == "`" || mark == "~" else { return nil }
        let length = body.prefix { $0 == mark }.count
        // "```x``` text" is inline code.
        guard length >= 3, mark == "~" || !body.dropFirst(length).contains("`") else { return nil }
        self.mark = mark
        self.length = length
        indent = line.count - body.count
    }

    func isClosed(by line: Substring) -> Bool {
        let body = line.drop(while: \.isWhitespace)
        let marks = body.prefix { $0 == mark }.count
        return marks >= length && body.dropFirst(marks).allSatisfy(\.isWhitespace)
    }

    /// Removes the fence's own indent, never more.
    func unindent(_ line: Substring) -> Substring {
        line.dropFirst(line.prefix(indent).prefix(while: \.isWhitespace).count)
    }
}
