import SwiftUI

/// Small square showing a block kind's fill and border.
struct CalSwatch: View {
    let kind: EventKind
    var size: CGFloat = 7

    var body: some View {
        Rectangle()
            .fill(kind == .studyPlanned || kind == .btDraft ? Color.clear : EventBlockView.fill(kind))
            .overlay(border)
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }

    @ViewBuilder private var border: some View {
        switch kind {
        case .classSession, .work:
            Rectangle().strokeBorder(Color.btSubtle, lineWidth: 1)
        case .studyPlanned:
            Rectangle().strokeBorder(Color.btInk, style: StrokeStyle(lineWidth: 1.5, dash: [2, 1]))
        case .btDraft:
            Rectangle().strokeBorder(Color.btAccent, style: StrokeStyle(lineWidth: 1.5, dash: [2, 1]))
        case .focusLogged, .deadline:
            EmptyView()
        }
    }
}
