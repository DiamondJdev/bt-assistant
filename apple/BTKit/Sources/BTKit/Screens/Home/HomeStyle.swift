import SwiftUI

/// Drawn in the mockup but not in tokens.css.
enum HomeHue {
    static let field = Color(hex: 0x121211), track = Color(hex: 0x161614), block = Color(hex: 0x3A3833)
    static let hatch = Color(hex: 0x4A4843), hatchEdge = Color(hex: 0x6A675F)
}

/// Home's own type: the mockup's sizes and widths, which the shared roles don't have. Follows the system text size.
private struct HomeType: ViewModifier {
    @ScaledMetric private var size: CGFloat
    let weight: Double, width: Double, opticalSize: Double?, tracking: CGFloat, line: CGFloat?

    init(size: CGFloat, weight: Double, width: Double, opticalSize: Double?, tracking: CGFloat, line: CGFloat?) {
        _size = ScaledMetric(wrappedValue: size, relativeTo: size < 15 ? .callout : size < 20 ? .body : .largeTitle)
        (self.weight, self.width, self.opticalSize, self.tracking, self.line) = (weight, width, opticalSize, tracking, line)
    }

    func body(content: Content) -> some View {
        let text = content.font(Mac11.font(weight: weight, width: width, opticalSize: opticalSize, size: size))
            .tracking(tracking * size)
        if let line { text.lineLimit(1).fixedSize().frame(height: size * line) } else { text }
    }
}

extension View {
    /// `tracking` and `line` are parts of the size, as in CSS. `line` is for one line that is never cut.
    func home(
        _ size: CGFloat, _ weight: Double = 400, width: Double = 100, opticalSize: Double? = nil, tracking: CGFloat = 0, line: CGFloat? = nil
    ) -> some View {
        modifier(HomeType(size: size, weight: weight, width: width, opticalSize: opticalSize, tracking: tracking, line: line))
    }
}

/// A big condensed number. The tracking stays off its last character, which would be cut there.
struct HomeNumber: View {
    let text: String
    let size: CGFloat
    /// Parts of the size, as in CSS.
    let tracking: CGFloat, line: CGFloat
    var isKnown = true

    var body: some View {
        (Text(text.dropLast()).tracking(tracking * size) + Text(text.suffix(1)))
            .home(size, 700, width: 75, opticalSize: 96, line: line)
            .foregroundStyle(.mac11(isKnown ? .ink : .muted))
    }
}

struct HomeLine: View {
    var body: some View { Rectangle().fill(.mac11(.line)).frame(height: 1) }
}

/// Home's buttons are larger than the shared ones: 14 semibold with a 9 radius.
struct HomeButtonStyle: ButtonStyle {
    let isPrimary: Bool

    func makeBody(configuration: Configuration) -> some View { Face(isPrimary: isPrimary, configuration: configuration) }

    private struct Face: View {
        let isPrimary: Bool
        let configuration: Configuration
        @State private var hovering = false
        @Environment(\.accessibilityReduceMotion) private var reduceMotion

        var body: some View {
            let active = hovering || configuration.isPressed
            let shape = RoundedRectangle(cornerRadius: 9, style: .continuous)
            configuration.label
                .home(14, 600)
                .lineLimit(1)
                .foregroundStyle(isPrimary ? .white : .mac11(.ink))
                .padding(.horizontal, 17)
                .padding(.vertical, 10)
                .background(isPrimary ? .mac11(active ? .actHover : .actFill) : active ? .mac11(.raise) : .clear, in: shape)
                .overlay { if !isPrimary { shape.strokeBorder(.mac11(.line)) } }
                .contentShape(shape)
                .contentShape(.focusEffect, shape)
                .onHover { hovering = $0 }
                .animation(Mac11.animation(panel: false, reduceMotion: reduceMotion), value: active)
        }
    }
}

/// The mockup's own icons, as its SVG paths.
@MainActor enum HomeIcon {
    static let arrow = image("M5 11l6-6M6 5h5v5")
    static let priorities = image("M3 3.5h10M3 8h7M3 12.5h4")
    static let events = image("M2.5 4h11v9.5h-11zM2.5 7h11M5.5 2v3M10.5 2v3")
    static let mail = image("M2 4h12v8.5H2zM2 4.5l6 4.5 6-4.5")
    static let projects = image("M2 4.5h4.5l1.5 1.5H14v7H2z")
    static let weather = image("M5 12.5h6.5a2.5 2.5 0 00.3-5A3.8 3.8 0 004.6 8.5 2 2 0 005 12.5z")
    static let pitch = image("M3 4.5l1.2 1.2L6.5 3.4M8.5 4.5h5M3 10.5l1.2 1.2 2.3-2.3M8.5 10.5h5")
    static let timer = image("M2.5 9a5.5 5.5 0 1011 0 5.5 5.5 0 10-11 0M8 6.5V9l1.6 1.4M6.5 1.8h3")
    static let attach = image("M11 5l-5 5a1.4 1.4 0 002 2l5.5-5.5a3 3 0 00-4.2-4.2L3.8 7.8a4.5 4.5 0 006.4 6.4L14 10.4")

    /// A thing in Inbox by the icon its fact names: the mockup's own, or an SF Symbol where it has none.
    static func waiting(_ name: String) -> Image { name == "checklist" ? Image(nsImage: pitch) : Image(systemName: name) }

    private static func image(_ path: String) -> NSImage {
        let svg = """
        <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="#000" \
        stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="\(path)"/></svg>
        """
        let image = NSImage(data: Data(svg.utf8)) ?? NSImage()
        image.isTemplate = true
        return image
    }
}

extension Image {
    /// One of `HomeIcon`'s, for decoration.
    func homeIcon(_ size: CGFloat = 16) -> some View { resizable().frame(width: size, height: size).accessibilityHidden(true) }
}
