/// Characters of module context sent with each message.
let contextSnapshotBudget = 2000

/// Joins module snapshot fragments, in priority order, into one message context.
/// A fragment that would push the total past `budget` characters is skipped whole;
/// later, shorter fragments can still fit. Nil when nothing fits. Counts Unicode scalars,
/// as the server does.
func contextSnapshot(_ fragments: [String?], budget: Int = contextSnapshotBudget) -> String? {
    let kept = fittingFragments(fragments, budget: budget).kept
    return kept.isEmpty ? nil : kept.joined(separator: "\n")
}

/// How many non-empty fragments `contextSnapshot` leaves out for lack of room.
func omittedSnapshotCount(_ fragments: [String?], budget: Int = contextSnapshotBudget) -> Int {
    fittingFragments(fragments, budget: budget).omitted
}

private func fittingFragments(_ fragments: [String?], budget: Int) -> (kept: [String], omitted: Int) {
    var (kept, omitted, length) = ([String](), 0, 0)
    for case let fragment? in fragments where !fragment.isEmpty {
        let added = fragment.unicodeScalars.count + (kept.isEmpty ? 0 : 1)
        guard length + added <= budget else { omitted += 1; continue }
        kept.append(fragment)
        length += added
    }
    return (kept, omitted)
}
