import SwiftUI

/// One send starts a new conversation. While it can't, the text stays and the reason shows.
struct HomeComposer: View {
    @Bindable var state: TodayState
    let router: Mac11Router
    @FocusState private var isFocused: Bool

    var body: some View {
        let problem = router.homeSendProblem
        let shape = RoundedRectangle(cornerRadius: 14, style: .continuous)
        HStack(spacing: 14) {
            Button {} label: { Image(nsImage: HomeIcon.attach).homeIcon() }
                .buttonStyle(HomeQuietStyle())
                .disabled(true)
                .help("Attach files in Chat")
                .accessibilityLabel("Attach, not available here")
            TextField("", text: $state.draft, prompt: Text("Ask BT, or tell it what you're starting…").foregroundStyle(.mac11(.muted)))
                .textFieldStyle(.plain)
                .home(16)
                .foregroundStyle(.mac11(.ink))
                .focused($isFocused)
                .onSubmit(router.sendFromHome)
                .accessibilityLabel("Message BT")
            if let chat = router.store.chat {
                ModelChip(chat: chat, picks: HomePicks(chat: chat), router: router, isOnHome: true)
                    .fixedSize()
                    // Until then the chip can't name the model.
                    .task { if chat.runtimes.isEmpty { await chat.loadLocalProviders() } }
            }
            if !state.draft.allSatisfy(\.isWhitespace) { send(problem) }
        }
        .foregroundStyle(.mac11(.muted))
        .padding(.horizontal, 17)
        .frame(height: 56)
        .background(HomeHue.field, in: shape)
        .overlay(shape.strokeBorder(.mac11(isFocused ? .strong : .line)))
        .contentShape(shape)
        .onTapGesture { isFocused = true }
        .padding(.top, 8)
        .padding(.bottom, 24)
        .overlay(alignment: .bottomLeading) {
            if let problem {
                Text(problem).home(13).foregroundStyle(.mac11(.muted)).lineLimit(1).help(problem)
                    .padding(.horizontal, 17).frame(height: 24)
            }
        }
    }

    private func send(_ problem: String?) -> some View {
        Button(action: router.sendFromHome) { Image(systemName: "arrow.up") }
            .buttonStyle(.mac11(.primary))
            .disabled(problem != nil)
            .help(problem ?? "Send")
            .accessibilityLabel("Send")
    }
}

/// Leaves a disabled icon as light as the mockup draws it.
private struct HomeQuietStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { configuration.label }
}

/// The model beside Home's message: bordered, 28 high.
struct HomeChipStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { Face(configuration: configuration) }

    private struct Face: View {
        let configuration: Configuration
        @State private var hovering = false

        var body: some View {
            let shape = RoundedRectangle(cornerRadius: Mac11.Radius.m, style: .continuous)
            configuration.label
                .home(13)
                .padding(.horizontal, 11)
                .frame(minHeight: 28)
                .background(hovering || configuration.isPressed ? .mac11(.raise) : .clear, in: shape)
                .overlay(shape.strokeBorder(.mac11(.line)))
                .contentShape(shape)
                .contentShape(.focusEffect, shape)
                .onHover { hovering = $0 }
        }
    }
}
