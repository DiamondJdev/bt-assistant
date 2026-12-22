import CoreText
import Foundation
import SwiftUI
import Testing
@testable import BTKit

@Suite @MainActor struct Mac11TokensTests {
    /// `--name: value` pairs from the approved stylesheet, so a value can't drift from the design.
    private func approved() throws -> [String: String] {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("../../../..").standardized
        let css = try String(contentsOf: root.appendingPathComponent("design/mac-11/system/tokens.css"), encoding: .utf8)
        // The last block zeroes motion under Reduce Motion.
        let body = css.components(separatedBy: "@media")[0]
        return Dictionary(uniqueKeysWithValues: body.matches(of: /--([a-z0-9-]+):\s*([^;]+);/).map { (String($0.1), String($0.2)) })
    }

    @Test func approvedTokens() throws {
        let css = try approved()
        let hexes = css.filter { $0.value.hasPrefix("#") }
        #expect(Mac11.Hue.allCases.count == hexes.count)
        for hue in Mac11.Hue.allCases {
            #expect(hexes[hue.name] == String(format: "#%06X", hue.rawValue), "\(hue.name)")
        }
        #expect(Mac11.TypeRole.allCases.count == css.keys.filter { $0.hasPrefix("t-") }.count)
        for role in Mac11.TypeRole.allCases {
            #expect(css["t-\(role)"] == "\(Int(role.size))px", "\(role)")
        }
        for (key, value) in ["s": Mac11.Radius.s, "m": Mac11.Radius.m, "l": Mac11.Radius.l, "xl": Mac11.Radius.xl] {
            #expect(css["r-\(key)"] == "\(Int(value))px", "\(key)")
        }
        #expect(css["m-fast"] == "150ms" && css["m-panel"] == "200ms")
        #expect(Mac11.animation(panel: false, reduceMotion: false) == .easeOut(duration: 0.15))
        #expect(Mac11.animation(panel: true, reduceMotion: false) == .easeOut(duration: 0.2))
        #expect(Mac11.animation(panel: true, reduceMotion: true) == nil)
        #expect(Mac11.animation(panel: false, reduceMotion: true) == nil)
    }

    @Test func fontRegistersOffline() throws {
        BTFont.register()
        for role in Mac11.TypeRole.allCases {
            let font = Mac11.ctFont(role, weight: role.weight, size: role.size)
            #expect(CTFontCopyFamilyName(font) as String == "Bricolage Grotesque", "\(role)")
            let axes = try #require(CTFontCopyVariation(font) as? [Int: Double], "\(role)")
            // CoreText leaves out an axis that sits at the font's default: opsz 96, wght 800, wdth 100.
            #expect(axes[Mac11.Axis.width] ?? 100 == (role.isNumeral ? 75 : 100), "\(role)")
            let opticalSize: Double = role.isNumeral ? 96 : max(12, Double(role.size))
            #expect(axes[Mac11.Axis.opticalSize] ?? 96 == opticalSize, "\(role)")
            #expect(axes[Mac11.Axis.weight] ?? 800 == role.weight, "\(role)")
        }
        #expect(Bundle.module.url(forResource: "BricolageGrotesque-OFL", withExtension: "txt") != nil)
    }

    @Test func accessiblePairs() {
        let surfaces: [Mac11.Hue] = [.bar, .ground, .panel, .raise]
        var pairs: [(UInt32, UInt32, String)] = [
            (0xFFFFFF, Mac11.Hue.actFill.rawValue, "white on act-fill"),
            (0xFFFFFF, Mac11.Hue.actHover.rawValue, "white on act-hover"),
            (Mac11.Hue.ink.rawValue, Mac11.Hue.bubble.rawValue, "ink on bubble"),
            (Mac11.Hue.mutedOnBubble.rawValue, Mac11.Hue.bubble.rawValue, "muted-b on bubble"),
            (Mac11.Hue.ground.rawValue, Mac11.Hue.ink.rawValue, "ground on ink"),
        ]
        for text in [Mac11.Hue.ink, .muted, .warn, .ok] {
            pairs += surfaces.map { (text.rawValue, $0.rawValue, "\(text.name) on \($0.name)") }
        }
        for (text, background, name) in pairs {
            #expect(contrast(text, background) >= 4.5, "\(name): \(contrast(text, background))")
        }
    }

    /// WCAG 2 contrast ratio.
    private func contrast(_ a: UInt32, _ b: UInt32) -> Double {
        func luminance(_ hex: UInt32) -> Double {
            let c = [16, 8, 0].map { shift -> Double in
                let v = Double((hex >> UInt32(shift)) & 0xFF) / 255
                return v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4)
            }
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        }
        let (x, y) = (luminance(a), luminance(b))
        return (max(x, y) + 0.05) / (min(x, y) + 0.05)
    }
}
