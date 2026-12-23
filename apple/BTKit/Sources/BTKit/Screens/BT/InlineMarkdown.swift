import Foundation

/// Inline Markdown (bold, code, links) that keeps names such as `__init__` as written.
/// `__` is bold only around two or more words on one line; `**` works as usual.
/// Unfenced code with `__a … b__` on one line still reads as bold, and Foundation
/// leaves underscores at the very end of a bare address out of its link.
enum InlineMarkdown {
    private static let options = AttributedString.MarkdownParsingOptions(
        interpretedSyntax: .inlineOnlyPreservingWhitespace, appliesSourcePositionAttributes: true)

    /// Bold text, which other styles can split into several runs.
    private struct Bold {
        var text: String
        var range: Range<Int>
        var startsWithCode: Bool
        var endsWithCode: Bool

        func adding(_ next: Bold) -> Bold {
            Bold(text: text + next.text, range: range.lowerBound..<next.range.upperBound,
                 startsWithCode: startsWithCode, endsWithCode: next.endsWithCode)
        }
    }

    /// Plain text when it doesn't parse.
    static func parse(_ text: String) -> AttributedString {
        // The parser makes these changes itself, and its positions count bytes after them.
        let normalized = text.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\0", with: "\u{FFFD}")
        var source = Array(normalized.utf8)
        // Escaping one name can change how the marks around it pair up, so look again until none is left.
        while var parsed = read(source) {
            let marks = nameMarks(in: parsed, source: source)
            if marks.isEmpty {
                parsed.markdownSourcePosition = nil
                return parsed
            }
            source = source.enumerated().flatMap { marks.contains($0.offset) ? [UInt8(ascii: "\\"), $0.element] : [$0.element] }
        }
        return AttributedString(text)
    }

    private static func read(_ source: [UInt8]) -> AttributedString? {
        try? AttributedString(markdown: String(decoding: source, as: UTF8.self), options: options)
    }

    /// Where the underscores are that the parser took as bold around one word, or across lines.
    private static func nameMarks(in parsed: AttributedString, source: [UInt8]) -> Set<Int> {
        var marks: Set<Int> = []
        var bold: Bold?
        for run in parsed.runs {
            // Everything is on line 1 here, and columns are bytes counted from 1.
            guard let position = run.markdownSourcePosition, 0 < position.startColumn,
                  position.startColumn <= position.endColumn, position.endColumn <= source.count else { bold = nil; continue }
            let range = position.startColumn - 1..<position.endColumn
            if run.link != nil || run.imageURL != nil {
                bold = nil
                marks.formUnion(labelMarks(range, in: source))
            } else if let intent = run.inlinePresentationIntent, intent.contains(.stronglyEmphasized) {
                let isCode = intent.contains(.code)
                let part = Bold(text: String(parsed[run.range].characters), range: range, startsWithCode: isCode, endsWithCode: isCode)
                let whole = bold?.adding(part) ?? part
                marks.formUnion(marksAround(part, in: source))
                marks.formUnion(marksAround(whole, in: source))
                bold = whole
            } else {
                bold = nil
            }
        }
        return marks
    }

    /// The underscores on both sides of a bold name; none for a phrase or for `**`.
    private static func marksAround(_ bold: Bold, in source: [UInt8]) -> Set<Int> {
        let underscore = UInt8(ascii: "_"), star = UInt8(ascii: "*"), tick = UInt8(ascii: "`")
        let range = bold.range, text = bold.text
        let start = range.lowerBound - source[..<range.lowerBound].reversed()
            .prefix { $0 == star || bold.startsWithCode && $0 == tick }.count
        let end = range.upperBound + source[range.upperBound...]
            .prefix { $0 == star || bold.endsWithCode && $0 == tick }.count
        let before = start - source[..<start].reversed().prefix { $0 == underscore }.count
        let after = end + source[end...].prefix { $0 == underscore }.count
        let isMember = before > 0 && source[before - 1] == UInt8(ascii: ".")
        let isName = isMember || text.contains(where: \.isNewline) || !text.contains(where: \.isWhitespace)
        return isName && start - before >= 2 && after - end >= 2 ? Set(before..<start).union(end..<after) : []
    }

    /// The parser gives a link's text as one run without styles, so its names are found by parsing it alone.
    private static func labelMarks(_ range: Range<Int>, in source: [UInt8]) -> Set<Int> {
        // The range leaves out the backticks of code at either end.
        let edge: Set = [UInt8(ascii: "`"), UInt8(ascii: " ")]
        let start = range.lowerBound - source[..<range.lowerBound].reversed().prefix(while: edge.contains).count
        let end = range.upperBound + source[range.upperBound...].prefix(while: edge.contains).count
        let label = Array(source[start..<end])
        guard label.count < source.count, let parsed = read(label) else { return [] }
        return Set(nameMarks(in: parsed, source: label).map { $0 + start })
    }
}
