import SwiftUI

/// A titled group of settings rows. Rows draw their own hairlines, and the first one's is clipped.
struct Mac11Section<Content: View, Accessory: View>: View {
    var title: String?
    var footer: String?
    @ViewBuilder let content: Content
    @ViewBuilder let accessory: Accessory

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let title { Mac11SectionTitle(title: title) { accessory } }
            Mac11Group { VStack(spacing: 0) { content }.padding(.top, -1) }
            if let footer {
                Text(footer).mac11(.small).foregroundStyle(.mac11(.muted))
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
            }
        }
    }
}

extension Mac11Section where Accessory == EmptyView {
    init(_ title: String? = nil, footer: String? = nil, @ViewBuilder content: () -> Content) {
        self.init(title: title, footer: footer, content: content) { EmptyView() }
    }
}

struct Mac11SectionTitle<Accessory: View>: View {
    let title: String
    @ViewBuilder let accessory: Accessory

    var body: some View {
        HStack(spacing: 12) {
            Text(title).mac11(.meta, semibold: true).foregroundStyle(.mac11(.muted)).accessibilityAddTraits(.isHeader)
            Spacer(minLength: 0)
            accessory
        }
        .padding(.horizontal, 4)
    }
}

/// A name and a note on the left, a value or control on the right.
struct Mac11SettingRow<Trailing: View>: View {
    let title: String
    var note: String?
    var noteHue: Mac11.Hue = .muted
    @ViewBuilder let trailing: Trailing

    var body: some View {
        Mac11Row {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                if let note { Text(note).mac11(.small).foregroundStyle(.mac11(noteHue)) }
            }
            .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            trailing
        }
        .accessibilityElement(children: .contain)
    }
}

extension Mac11SettingRow where Trailing == Text {
    init(_ title: String, note: String? = nil, value: String) {
        self.init(title: title, note: note) { Text(value).foregroundStyle(.mac11(.muted)) }
    }
}

/// A row that only says something.
struct Mac11NoteRow: View {
    let text: String
    var hue: Mac11.Hue = .muted

    var body: some View {
        Mac11Row { Text(text).foregroundStyle(.mac11(hue)).fixedSize(horizontal: false, vertical: true) }
    }
}

/// 36×21. Applies at once.
struct Mac11SwitchStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View {
        Face(configuration: configuration)
    }

    private struct Face: View {
        let configuration: Configuration
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.accessibilityReduceMotion) private var reduceMotion

        var body: some View {
            Button { configuration.isOn.toggle() } label: {
                Capsule().fill(.mac11(configuration.isOn ? .act : .strong))
                    .frame(width: 36, height: 21)
                    .overlay(alignment: configuration.isOn ? .trailing : .leading) {
                        Circle().fill(.mac11(.ink)).padding(2)
                    }
                    .contentShape(Capsule())
                    .contentShape(.focusEffect, Capsule())
            }
            .buttonStyle(.plain)
            .opacity(isEnabled ? 1 : 0.35)
            .animation(Mac11.animation(panel: false, reduceMotion: reduceMotion), value: configuration.isOn)
            .accessibilityRepresentation { Toggle(isOn: configuration.$isOn) { configuration.label } }
        }
    }
}

/// Picks one of a few values. Shows the current one.
struct Mac11Menu<Value: Hashable>: View {
    let label: String
    @Binding var selection: Value
    let options: [(value: Value, name: String)]

    var body: some View {
        let current = options.first { $0.value == selection }?.name ?? ""
        Menu {
            Picker(label, selection: $selection) {
                ForEach(options, id: \.value) { Text($0.name).tag($0.value) }
            }
            .pickerStyle(.inline)
            .labelsHidden()
            .toggleStyle(.automatic)  // the options are toggles, and `Mac11SwitchStyle` draws no label
        } label: {
            HStack(spacing: 8) {
                Text(current)
                Image(systemName: "chevron.up.chevron.down").mac11(.axis).foregroundStyle(.mac11(.muted))
            }
        }
        .menuStyle(.button)
        .menuIndicator(.hidden)
        .buttonStyle(.mac11(.secondary))
        .fixedSize()
        .accessibilityLabel("\(label), \(current)")
    }
}

private struct Mac11Field: ViewModifier {
    @FocusState private var isFocused: Bool

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: Mac11.Radius.m, style: .continuous)
        content
            .textFieldStyle(.plain)
            .focused($isFocused)
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .frame(minHeight: 32)
            .background(.mac11(.raise), in: shape)
            .overlay(shape.strokeBorder(.mac11(isFocused ? .act : .edge)))
    }
}

extension View {
    /// A text field's or editor's box.
    func mac11Field() -> some View { modifier(Mac11Field()) }
}
