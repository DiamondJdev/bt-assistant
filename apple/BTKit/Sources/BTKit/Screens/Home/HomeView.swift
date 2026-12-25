import SwiftUI

/// Home: the next thing on the calendar with what to do about it, three boxes that lead somewhere, and a message box.
/// Drawn after design/mac-11/home at 1440 × 900; `HomeScale` fits it to other windows.
struct HomeView: View {
    let store: AppStore
    let router: Mac11Router

    var body: some View {
        GeometryReader { window in
            let scale = HomeScale(window.size)
            VStack(spacing: 0) {
                ScrollView {
                    VStack(spacing: 0) {
                        lead(scale)
                        HomeBand(store: store, router: router)
                            .padding(.horizontal, -28 * scale.x)
                            .padding(.top, 28 * scale.y)
                    }
                    .modifier(HomeColumn(scale: scale))
                }
                .scrollBounceBehavior(.basedOnSize)
                HomeComposer(state: store.today, router: router).modifier(HomeColumn(scale: scale))
            }
            .environment(\.homeScale, scale)
        }
    }

    private func lead(_ scale: HomeScale) -> some View {
        let state = store.home
        return HStack(alignment: .top, spacing: 72 * scale.x) {
            HomeLead(state: state, projects: store.projects, router: router)
                .frame(width: 480 * scale.x, alignment: .leading)
            HomeSteps(state: state, steps: store.homeSteps, store: store, router: router)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        // As tall as drawn, so the boxes don't move with the length of the sentence.
        .frame(minHeight: 314 * scale.y, alignment: .top)
        .padding(.top, 72 * scale.y)
        .padding(.bottom, 56 * scale.y + 1)
        .overlay(alignment: .bottom) { HomeLine() }
    }
}

/// How far to stretch the mockup: margins, columns and numbers by `x`, the space between rows by `y`. Rows keep their size.
struct HomeScale: Equatable {
    /// The mockup's window without its title bar.
    static let drawn = CGSize(width: 1440, height: 844)
    static let widest: CGFloat = 1.3

    let x: CGFloat, y: CGFloat
    /// For the sentences beside the numbers, which only shrink, and not as far.
    var text: CGFloat { min(1, max(0.8, x)) }
    /// For the space inside boxes, which needs some even in a short window.
    var inset: CGFloat { min(1, max(0.6, y)) }

    init(_ window: CGSize) {
        let (width, height) = (window.width / Self.drawn.width, window.height / Self.drawn.height)
        x = width < 1 ? max(0.69, width) : min(width, max(1, height), 1.25)
        // Text doesn't shrink, so in a short window the space around it has to go faster.
        y = height < 1 ? max(0.4, 1 - (1 - height) * 2.3) : min(height, 1.25)
    }
}

extension EnvironmentValues {
    @Entry var homeScale = HomeScale(HomeScale.drawn)
}

private struct HomeColumn: ViewModifier {
    let scale: HomeScale

    func body(content: Content) -> some View {
        content
            .padding(.horizontal, 72 * scale.x)
            .frame(maxWidth: HomeScale.drawn.width * scale.x * HomeScale.widest)
            .frame(maxWidth: .infinity)
    }
}
