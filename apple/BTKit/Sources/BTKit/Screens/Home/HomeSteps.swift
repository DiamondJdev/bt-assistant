import SwiftUI

/// What the day asks for, in a sentence and up to three rows.
struct HomeSteps: View {
    let state: HomeState
    let steps: [HomeStep]
    let store: AppStore
    let router: Mac11Router
    @ScaledMetric(relativeTo: .largeTitle) private var drawnSize: CGFloat = 30
    @Environment(\.homeScale) private var scale

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            headline
            VStack(spacing: 0) {
                HomeLine()
                if steps.isEmpty {
                    HomeStepRow(title: "Nothing to suggest yet", detail: "Give a project a roadmap and its next task shows up here.") {
                        Button("Open Projects") { router.open(.projects()) }.buttonStyle(HomeButtonStyle(isPrimary: true))
                    }
                }
                let primary = steps.first { $0.action != .inProgress }?.id
                ForEach(steps) { step in
                    HomeStepRow(title: step.title, detail: step.detail, mark: step.mark) { control(step, isPrimary: step.id == primary) }
                }
            }
            .padding(.top, 22)
        }
    }

    private var headline: some View {
        let text = HomeHeadline(state, hasSteps: !steps.isEmpty)
        let size = drawnSize * scale.text
        let font = { Mac11.font(weight: $0, width: 100, opticalSize: nil, size: size) }
        return (Text(text.strong).font(font(600)) + Text(" " + text.rest).font(font(500)).foregroundStyle(.mac11(.muted)))
            .tracking(-0.02 * size)
            .lineLimit(4)
            .fixedSize(horizontal: false, vertical: true)
            .help("\(text.strong) \(text.rest)")
            .accessibilityAddTraits(.isHeader)
            // The mockup sets its lines a little closer.
            .padding(.top, -1)
            .padding(.bottom, -2)
    }

    @ViewBuilder private func control(_ step: HomeStep, isPrimary: Bool) -> some View {
        switch step.action {
        case .inProgress:
            Text("In progress").home(14).foregroundStyle(.mac11(.muted))
        case let .startFocus(title, projectID):
            Button("Start focus") { store.startFocus(on: title, projectID: projectID) }
                .buttonStyle(HomeButtonStyle(isPrimary: isPrimary))
                .accessibilityLabel("Start focus on \(title)")
        case let .open(label, target):
            Button(label) { router.open(target) }
                .buttonStyle(HomeButtonStyle(isPrimary: isPrimary))
                .accessibilityLabel("\(label) \(step.title)")
        }
    }
}

private struct HomeStepRow<Control: View>: View {
    let title: String, detail: String
    var mark = HomeStep.Mark.open
    @ViewBuilder let control: Control
    @Environment(\.homeScale) private var scale

    var body: some View {
        HStack(spacing: 18) {
            HomeStepMark(mark: mark)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).home(18, 600).lineLimit(1)
                Text(detail).home(14).lineLimit(1).foregroundStyle(.mac11(.muted))
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .help(detail.isEmpty ? title : "\(title)\n\(detail)")
            .accessibilityElement(children: .combine)
            control.fixedSize()
        }
        .padding(.vertical, 16 * min(1, max(0.75, scale.y)))
        .overlay(alignment: .bottom) { HomeLine() }
    }
}

/// Decoration only: these aren't check boxes.
private struct HomeStepMark: View {
    let mark: HomeStep.Mark

    var body: some View {
        ZStack {
            switch mark {
            case .open: Circle().strokeBorder(.mac11(.strong), lineWidth: 1.5)
            case .progress(let done):
                Path { path in
                    path.move(to: CGPoint(x: 10, y: 10))
                    path.addArc(center: CGPoint(x: 10, y: 10), radius: 10, startAngle: .degrees(-90), endAngle: .degrees(360 * done - 90), clockwise: false)
                }
                .fill(.mac11(.ink))
                Circle().strokeBorder(.mac11(.ink), lineWidth: 1.5)
            }
        }
        .frame(width: 20, height: 20)
        .accessibilityHidden(true)
    }
}
