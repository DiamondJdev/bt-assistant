import SwiftUI

/// Mac 11 buttons: height 30, radius 8, 13 semibold. Use at most one primary per view.
public struct Mac11ButtonStyle: ButtonStyle {
    public enum Kind {
        case primary, secondary
        /// No fill until hover, for secondary actions inside cards.
        case flat
        /// A quiet text action such as Undo.
        case ghost
    }

    let kind: Kind

    public func makeBody(configuration: Configuration) -> some View {
        Face(kind: kind, configuration: configuration)
    }

    private struct Face: View {
        let kind: Kind
        let configuration: Configuration
        @State private var hovering = false
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.accessibilityReduceMotion) private var reduceMotion

        var body: some View {
            let active = isEnabled && (hovering || configuration.isPressed)
            let shape = RoundedRectangle(cornerRadius: Mac11.Radius.m, style: .continuous)
            configuration.label
                .mac11(.meta, semibold: true)
                .foregroundStyle(foreground(active))
                .padding(.horizontal, kind == .ghost ? 8 : 12)
                .frame(minHeight: 30)
                .background(fill(active), in: shape)
                .overlay { if kind == .secondary { shape.strokeBorder(.mac11(.edge)) } }
                .contentShape(shape)
                .contentShape(.focusEffect, shape)
                .opacity(isEnabled ? 1 : 0.4)
                .onHover { hovering = $0 }
                .animation(Mac11.animation(panel: false, reduceMotion: reduceMotion), value: active)
        }

        private func foreground(_ active: Bool) -> Color {
            switch kind {
            case .primary: .white
            case .secondary, .flat: .mac11(.ink)
            case .ghost: .mac11(active ? .ink : .muted)
            }
        }

        private func fill(_ active: Bool) -> Color {
            switch kind {
            case .primary: .mac11(active ? .actHover : .actFill)
            case .secondary: .mac11(active ? .bubble : .raise)
            case .flat, .ghost: active ? .mac11(.raise) : .clear
            }
        }
    }
}

public extension ButtonStyle where Self == Mac11ButtonStyle {
    static func mac11(_ kind: Mac11ButtonStyle.Kind = .secondary) -> Mac11ButtonStyle { Mac11ButtonStyle(kind: kind) }
}

/// A selectable pill, as in the title bar's tabs.
struct Mac11PillStyle: ButtonStyle {
    let selected: Bool

    func makeBody(configuration: Configuration) -> some View {
        Face(selected: selected, configuration: configuration)
    }

    private struct Face: View {
        let selected: Bool
        let configuration: Configuration
        @State private var hovering = false
        @Environment(\.accessibilityReduceMotion) private var reduceMotion

        var body: some View {
            let shape = RoundedRectangle(cornerRadius: Mac11.Radius.m, style: .continuous)
            configuration.label
                .mac11(.body, semibold: true)
                .foregroundStyle(.mac11(selected || hovering ? .ink : .muted))
                .padding(.horizontal, 13)
                .frame(minHeight: 31)
                .background(selected ? .mac11(.raise) : .clear, in: shape)
                .contentShape(shape)
                .contentShape(.focusEffect, shape)
                .onHover { hovering = $0 }
                .animation(Mac11.animation(panel: false, reduceMotion: reduceMotion), value: selected)
        }
    }
}

/// A dot and a label, such as "Ready" or "Not connected". Compact keeps the label for VoiceOver and the tooltip.
struct Mac11Status: View {
    let label: String
    let hue: Mac11.Hue
    var compact = false

    var body: some View {
        HStack(spacing: 8) {
            Circle().fill(.mac11(hue)).frame(width: 7, height: 7)
            if !compact { Text(label).lineLimit(1) }
        }
        .mac11(.meta)
        .foregroundStyle(.mac11(.muted))
        .frame(minWidth: 16, minHeight: 24)
        .help(label)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
    }
}

/// Something needs attention: a stale source or a missing connection.
struct Mac11Warning: View {
    let label: String
    var compact = false

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "exclamationmark.triangle")
            if !compact { Text(label).lineLimit(1) }
        }
        .mac11(.meta)
        .foregroundStyle(.mac11(.warn))
        .frame(minHeight: 24)
        .help(label)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
    }
}

/// Grouped list: one border, hairlines between rows, rows at least 44pt tall.
struct Mac11Group<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.l, style: .continuous)
        VStack(spacing: 0) { content }
            .background(.mac11(.panel), in: shape)
            .overlay(shape.strokeBorder(.mac11(.line)))
            .clipShape(shape)
    }
}

struct Mac11Row<Content: View>: View {
    var isFirst = false
    @ViewBuilder let content: Content

    var body: some View {
        HStack(spacing: 12) { content }
            .mac11(.body)
            .padding(.horizontal, 16)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .overlay(alignment: .top) {
                if !isFirst { Rectangle().fill(.mac11(.line)).frame(height: 1) }
            }
    }
}

extension View {
    /// Popover and sheet surface.
    func mac11Popover() -> some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.l, style: .continuous)
        return background(.mac11(.raise), in: shape)
            .overlay(shape.strokeBorder(.mac11(.edge)))
            .shadow(color: .black.opacity(0.5), radius: 40, y: 16)
    }
}
