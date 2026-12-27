import CoreText
import SwiftUI

/// Mac 11 tokens. The values are design/mac-11/system/tokens.css; `Mac11TokensTests` compares them.
/// Everything sits under `Mac11` because Sand Grid already owns names like `Color.btGround`.
public enum Mac11 {
    public enum Hue: UInt32, CaseIterable, Sendable {
        // Surfaces, back to front.
        case bar = 0x0B0B0A, ground = 0x0F0F0E, panel = 0x141413, raise = 0x1A1917, bubble = 0x262522
        case line = 0x252420, edge = 0x33312C, strong = 0x57554F
        case ink = 0xF2EFE8, muted = 0x8C897F
        /// Gray text inside a BT bubble, where plain muted is too faint.
        case mutedOnBubble = 0x95928A
        /// Pressable things only, and never small text: 4.3:1 on dark.
        case act = 0x3D6BFF
        case actFill = 0x3866F7, actHover = 0x2E5AE8
        case warn = 0xE9A53B, ok = 0x5FBF7F, danger = 0xF0625A, suggest = 0x7D7A73

        /// The name in tokens.css.
        var name: String {
            switch self {
            case .mutedOnBubble: "muted-b"
            case .actFill: "act-fill"
            case .actHover: "act-hover"
            default: "\(self)"
            }
        }
    }

    public enum TypeRole: CaseIterable, Sendable {
        case hero, display, stat, large, title, head, read, body, meta, small
        /// Chart and calendar axis labels only.
        case axis

        var size: CGFloat {
            switch self {
            case .hero: 96
            case .display: 56
            case .stat: 34
            case .large: 26
            case .title: 22
            case .head: 17
            case .read: 15
            case .body: 14
            case .meta: 13
            case .small: 12
            case .axis: 11
            }
        }

        var weight: Double {
            switch self {
            case .hero, .display, .stat, .large, .title, .head: 700
            case .read, .body: 400
            case .meta, .small, .axis: 500
            }
        }

        /// Big numbers are drawn condensed.
        var isNumeral: Bool { self == .hero || self == .display || self == .stat }

        /// The system text style whose size setting this role follows.
        var textStyle: Font.TextStyle {
            switch self {
            case .hero, .display, .stat, .large: .largeTitle
            case .title: .title
            case .head: .title3
            case .read, .body: .body
            case .meta: .callout
            case .small: .footnote
            case .axis: .caption
            }
        }
    }

    public enum Radius {
        public static let s: CGFloat = 6, m: CGFloat = 8, l: CGFloat = 12, xl: CGFloat = 20
        public static let decisionCard: CGFloat = 14
    }

    /// OpenType axis tags as numbers, the way CoreText keys them.
    enum Axis {
        static let weight = 0x7767_6874  // wght
        static let width = 0x7764_7468  // wdth
        static let opticalSize = 0x6F70_737A  // opsz
    }

    static func ctFont(_ role: TypeRole, weight: Double, size: CGFloat) -> CTFont {
        ctFont(weight: weight, width: role.isNumeral ? 75 : 100, opticalSize: role.isNumeral ? 96 : nil, size: size)
    }

    /// The bundled variable font with every axis set. Its default instance is 96pt ExtraBold, so
    /// a plain lookup by name can't be trusted to give body text, and `Font.custom` can't set axes.
    /// Without an optical size it follows `size`, as in a browser.
    static func ctFont(weight: Double, width: Double, opticalSize: Double?, size: CGFloat) -> CTFont {
        let axes: [Int: Double] = [Axis.weight: weight, Axis.width: width, Axis.opticalSize: opticalSize ?? min(96, max(12, size))]
        let descriptor = CTFontDescriptorCreateWithAttributes([
            kCTFontFamilyNameAttribute: BTFont.bricolage, kCTFontVariationAttribute: axes,
        ] as CFDictionary)
        return CTFontCreateWithFontDescriptor(descriptor, size, nil)
    }

    /// The role at its design size. In views use `.mac11(_:)`, which also follows the system text size.
    @MainActor public static func font(_ role: TypeRole) -> Font {
        font(role, weight: role.weight, size: role.size)
    }

    @MainActor static func font(_ role: TypeRole, weight: Double, size: CGFloat) -> Font {
        font(weight: weight, width: role.isNumeral ? 75 : 100, opticalSize: role.isNumeral ? 96 : nil, size: size)
    }

    @MainActor static func font(weight: Double, width: Double, opticalSize: Double?, size: CGFloat) -> Font {
        let key = FontKey(weight: weight, width: width, opticalSize: opticalSize, size: size)
        if let made = fonts[key] { return made }
        BTFont.register()
        let font = Font(ctFont(weight: weight, width: width, opticalSize: opticalSize, size: size)).monospacedDigit()
        fonts[key] = font
        return font
    }

    private struct FontKey: Hashable { let weight, width: Double, opticalSize: Double?, size: CGFloat }
    /// Finding a font by its axes is slow, and every text on screen asks for one of the same few.
    @MainActor private static var fonts: [FontKey: Font] = [:]

    /// Controls take 150ms, popovers and sheets 200ms, and nothing moves under Reduce Motion.
    public static func animation(panel: Bool, reduceMotion: Bool) -> Animation? {
        reduceMotion ? nil : .easeOut(duration: panel ? 0.2 : 0.15)
    }
}

public extension ShapeStyle where Self == Color {
    static func mac11(_ hue: Mac11.Hue) -> Color { Color(hex: hue.rawValue) }
}

private struct Mac11Type: ViewModifier {
    private let role: Mac11.TypeRole
    private let weight: Double
    @ScaledMetric private var size: CGFloat

    init(_ role: Mac11.TypeRole, weight: Double) {
        self.role = role
        self.weight = weight
        _size = ScaledMetric(wrappedValue: role.size, relativeTo: role.textStyle)
    }

    func body(content: Content) -> some View {
        content.font(Mac11.font(role, weight: weight, size: size))
    }
}

public extension View {
    /// Mac 11 type that follows the system text size.
    func mac11(_ role: Mac11.TypeRole, semibold: Bool = false) -> some View {
        modifier(Mac11Type(role, weight: semibold ? 600 : role.weight))
    }

    func mac11(_ role: Mac11.TypeRole, weight: Double) -> some View {
        modifier(Mac11Type(role, weight: weight))
    }
}
