import SwiftUI

/// Three boxes that lead somewhere. The first two change with the time of day.
struct HomeBand: View {
    let store: AppStore
    let router: Mac11Router
    @State private var hovered: Int?

    var body: some View {
        let isMorning = store.home.period == .morning
        HStack(spacing: 0) {
            Group {
                if isMorning { HomeBriefing(store: store) } else { HomeFocused(focus: store.homeFocus) { router.open(.focus) } }
            }
            .modifier(HomeDivided(index: 0, hovered: $hovered))
            Group {
                if isMorning {
                    HomeUpdates(title: "Done overnight", none: "Nothing finished overnight.", updates: store.homeUpdates, gap: store.homeUpdatesGap, router: router)
                } else {
                    HomeLatestBox(store: store, router: router)
                }
            }
            .modifier(HomeDivided(index: 1, hovered: $hovered))
            HomeInbox(waiting: InboxText.home(store.inboxWaiting), rows: store.homeWaiting) { router.open(.inbox()) }
                .modifier(HomeDivided(index: 2, hovered: $hovered))
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

/// The hairline before a box. It gives way to the fill of a box beside it.
private struct HomeDivided: ViewModifier {
    let index: Int
    @Binding var hovered: Int?
    @Environment(\.homeScale) private var scale

    func body(content: Content) -> some View {
        content
            .overlay(alignment: .leading) {
                if index > 0, hovered != index, hovered != index - 1 {
                    Rectangle().fill(.mac11(.line)).frame(width: 1).padding(.top, 22 * scale.inset).padding(.bottom, 24 * scale.inset)
                }
            }
            .onHover { inside in if inside { hovered = index } else if hovered == index { hovered = nil } }
    }
}

/// One box: a number, what it counts, and more about it at the bottom.
struct HomeBox<Detail: View>: View {
    /// Nil when BT doesn't know it.
    let number: String?
    var unit = ""
    let title: String
    var titleLines = 1
    /// Beside the number, not under it.
    var isBeside = false
    /// What VoiceOver says after the title.
    var spoken = ""
    /// Nil when there is nothing to open yet.
    var action: (() -> Void)?
    /// For a title the owner can change with a double-click.
    var rename: ((String) -> Void)?
    @ViewBuilder let detail: Detail
    @State private var isRenaming = false
    @State private var hovering = false
    @Environment(\.homeScale) private var scale
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        if isRenaming {
            face
        } else if let action {
            Button(action: action) { face }
                .buttonStyle(.plain)
                .onHover { hovering = $0 }
                .animation(Mac11.animation(panel: false, reduceMotion: reduceMotion), value: hovering)
                .accessibilityLabel(label)
        } else {
            face.accessibilityElement(children: .ignore).accessibilityLabel(label)
        }
    }

    private var label: String {
        [title, "\(number ?? "Not known") \(unit)".trimmingCharacters(in: .whitespaces), spoken].filter { !$0.isEmpty }.joined(separator: ", ")
    }

    private var face: some View {
        let shape = RoundedRectangle(cornerRadius: 14, style: .continuous)
        return content
            .padding(.horizontal, 28 * scale.x)
            .padding(.top, 22 * scale.inset)
            .padding(.bottom, 24 * scale.inset)
            .frame(maxWidth: .infinity, minHeight: 268 * scale.y, maxHeight: .infinity, alignment: .topLeading)
            .background(hovering ? .mac11(.raise) : .clear, in: shape)
            .overlay(alignment: .topTrailing) { if action != nil { arrow } }
            .contentShape(shape)
            .contentShape(.focusEffect, shape.inset(by: 2))
    }

    @ViewBuilder private var content: some View {
        if isBeside {
            HStack(spacing: 8) {
                heading.frame(maxHeight: .infinity, alignment: .top).layoutPriority(1)
                Spacer(minLength: 0)
                detail
            }
        } else {
            VStack(alignment: .leading, spacing: 0) {
                heading
                Spacer(minLength: scale.y < 1 ? 10 : 0)  // the mockup's three rows need all of its height
                detail
            }
        }
    }

    private var heading: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                HomeNumber(text: number ?? "–", size: 96 * scale.x, tracking: -0.02, line: 0.82, isKnown: number != nil)
                Text(unit).home(24 * scale.x, 600, width: 85).foregroundStyle(.mac11(.muted))
            }
            .fixedSize()
            if isRenaming {
                TitleField(title: title) { name in
                    isRenaming = false
                    if let name { rename?(name) }
                }
                .home(19, 600)
            } else if rename != nil {
                // The words hold a single click back until it can't become a double one. The rest of the box doesn't.
                words.onTapGesture(count: 2) { (hovering, isRenaming) = (false, true) }.onTapGesture { action?() }
            } else {
                words
            }
        }
    }

    private var words: some View {
        Text(title).home(19, 600).lineLimit(titleLines).multilineTextAlignment(.leading).help(title)
            .fixedSize(horizontal: false, vertical: true)
    }

    private var arrow: some View {
        Image(nsImage: HomeIcon.arrow).homeIcon()
            .foregroundStyle(.mac11(hovering ? .ink : .strong))
            .offset(x: hovering && !reduceMotion ? 2 : 0, y: hovering && !reduceMotion ? -2 : 0)
            .padding(.top, 24)
            .padding(.trailing, 28 * scale.x - 4)
    }
}

/// Lines between hairlines, at the bottom of a box.
struct HomeRows: View {
    struct Row: Identifiable {
        let id: String, text: String
        var detail = ""
        /// As in `HomeWaiting`.
        var icon: String?
        /// Something BT says about itself.
        var isNote = false
    }

    let rows: [Row]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HomeLine()
            ForEach(rows) { row in
                HStack(spacing: 12) {
                    if let icon = row.icon {
                        HomeIcon.waiting(icon).home(14).foregroundStyle(.mac11(.muted)).frame(width: 16, height: 16)
                    }
                    Text(row.text).home(15).lineLimit(row.isNote ? 2 : 1).multilineTextAlignment(.leading)
                        .foregroundStyle(.mac11(row.isNote ? .muted : .ink))
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.vertical, 10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .help(row.detail.isEmpty ? row.text : "\(row.text)\n\(row.detail)")
                HomeLine()
            }
        }
    }
}

struct HomeInbox: View {
    let waiting: (number: String?, detail: String?)
    let rows: [HomeWaiting]
    let action: () -> Void

    var body: some View {
        let note = waiting.detail.map { HomeRows.Row(id: "note", text: $0, isNote: true) }
        let shown = rows.prefix(note == nil ? 3 : 2).map { HomeRows.Row(id: $0.id, text: $0.title, detail: $0.detail, icon: $0.icon) }
        let all = shown + [note].compactMap { $0 }
        HomeBox(number: waiting.number, title: "Waiting in Inbox", spoken: all.map(\.text).joined(separator: ", "), action: action) {
            HomeRows(rows: all)
        }
    }
}

struct HomeUpdates: View {
    let title: String, none: String
    let updates: [HomeUpdate]
    /// Why there may be others.
    let gap: String?
    let router: Mac11Router

    var body: some View {
        let note = (gap ?? (updates.isEmpty ? none : nil)).map { HomeRows.Row(id: "note", text: $0, isNote: true) }
        let rows = updates.prefix(note == nil ? 3 : 2).map { HomeRows.Row(id: $0.id, text: $0.title) } + [note].compactMap { $0 }
        HomeBox(
            number: updates.isEmpty && gap != nil ? nil : "\(updates.count)", unit: updates.count == 1 ? "update" : "updates", title: title,
            spoken: rows.map(\.text).joined(separator: ", "), action: open
        ) {
            HomeRows(rows: rows)
        }
    }

    /// Inbox lists them all; a single one opens where it happened.
    private func open() { router.open(updates.count == 1 ? updates[0].target : .inbox()) }
}
