import Foundation

/// A stretch of a reply that is all prose or all fenced code. Foundation's inline Markdown parser
/// reads a fence as a code span, which loses the line breaks and shows the language tag.
struct MarkdownPart {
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
                let line = open.unquote(line)
                if open.isClosed(by: line) {
                    // Code written on the fence line itself, not a language.
                    if lines.isEmpty, !open.info.isEmpty { lines = [open.info] }
                    endPart()
                    fence = nil
                } else {
                    lines.append(open.unindent(line))
                }
            } else if let open = Fence(opening: line) {
                if let marker = open.listMarker { lines.append(marker) }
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

    /// The same, with prose also cut before each run of empty lines, which starts the next piece. One line break
    /// belongs between two pieces. While a reply arrives, only its last piece changes.
    static func paragraphs(_ text: String) -> [MarkdownPart] {
        split(text).flatMap { part in
            guard !part.isCode else { return [part] }
            var pieces: [[Substring]] = [[]]
            for line in part.text.split(separator: "\n", omittingEmptySubsequences: false) {
                if line.isEmpty, pieces.last?.last?.isEmpty == false { pieces.append([]) }
                pieces[pieces.count - 1].append(line)
            }
            return pieces.map { MarkdownPart(text: $0.joined(separator: "\n"), isCode: false) }
        }
    }
}

/// The line that opens a code block: three or more backticks or tildes, then an optional language.
/// It may follow quote and list markers, at any indent.
private struct Fence {
    /// What comes before the marks, when that includes a list marker.
    let listMarker: Substring?
    let info: Substring
    private let marks: Substring
    /// Kept, because making one takes far longer than matching a line. Nothing changes it, so any thread may read it.
    private nonisolated(unsafe) static let opening = /((?:[\s>]|[-*+]\s|\d{1,9}[.)]\s)*)(`{3,}|~{3,})(.*)/
    private let quotes: Int
    private let indent: Int

    init?(opening line: Substring) {
        // Cheap check first: a streaming reply is read again with every delta.
        guard line.utf8.contains(where: { $0 == UInt8(ascii: "`") || $0 == UInt8(ascii: "~") }), line.contains("```") || line.contains("~~~"),
              let match = line.wholeMatch(of: Self.opening) else { return nil }
        let (_, lead, marks, info) = match.output
        // "```x``` text" is inline code.
        guard marks.first == "~" || !info.contains("`") else { return nil }
        self.marks = marks
        self.info = info
        listMarker = lead.contains { !$0.isWhitespace && $0 != ">" } ? lead : nil
        quotes = lead.count { $0 == ">" }
        indent = lead.reversed().prefix { $0 != ">" }.count
    }

    func unquote(_ line: Substring) -> Substring {
        (0..<quotes).reduce(line) { rest, _ in
            let body = rest.drop(while: \.isWhitespace)
            return body.first == ">" ? body.dropFirst() : rest
        }
    }

    /// A fence indented four or more spaces past the opening one belongs to the code.
    func isClosed(by line: Substring) -> Bool {
        let body = line.drop(while: \.isWhitespace)
        return line.count - body.count <= indent + 3 && body.hasPrefix(marks)
            && body.drop { $0 == marks.first }.allSatisfy(\.isWhitespace)
    }

    /// Removes the fence's own indent, never more.
    func unindent(_ line: Substring) -> Substring {
        line.dropFirst(line.prefix(indent).prefix(while: \.isWhitespace).count)
    }
}
