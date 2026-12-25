import SwiftUI

/// The countdown, what it counts to, and the day or the work around it.
struct HomeLead: View {
    let state: HomeState
    let projects: [Project]
    let router: Mac11Router

    var body: some View {
        if let lead = state.lead {
            let (title, when) = (until(lead.event), HomeText.when(lead.event, state))
            let parts = HomePart.parts(of: lead.event, projects)
            Button { router.openFromHome(lead.event) } label: {
                VStack(alignment: .leading, spacing: 0) {
                    HomeCountdown(number: lead.number, unit: lead.unit)
                    HomeMeaning(title: title, detail: when)
                    if !parts.isEmpty { HomeParts(parts: parts) } else if let strip = state.strip { HomeStrip(strip: strip) }
                }
                .contentShape(Rectangle())
                .contentShape(.focusEffect, RoundedRectangle(cornerRadius: Mac11.Radius.m).inset(by: -8))
            }
            .buttonStyle(.plain)
            .help("\(title)\n\(when)")
            .accessibilityLabel("\(lead.number) \(lead.unit) \(title), \(when)")
            .accessibilityValue(parts.isEmpty ? "" : "\(parts.count { $0.state == .done }) of \(parts.count) parts done")
            .accessibilityHint("Opens Calendar")
        } else {
            VStack(alignment: .leading, spacing: 0) { nothing }
        }
    }

    private func until(_ event: CalendarEvent) -> String {
        "until \(HomeText.name(event))" + (event.kind == .deadline ? " is due" : "")
    }

    @ViewBuilder private var nothing: some View {
        switch state.events {
        case .available:
            HomeCountdown(number: "Clear")
            HomeMeaning(title: "nothing else on your calendar", detail: "today or tomorrow")
            if let strip = state.strip { HomeStrip(strip: strip) }
        case .loading: gap("Reading your calendar…")
        case .stale: gap("Your calendar may be out of date")
        case .unavailable(let why), .denied(let why): gap(why)
        }
    }

    /// An empty strip would look like a free day, so none is drawn.
    @ViewBuilder private func gap(_ why: String) -> some View {
        HomeCountdown(number: "–\u{2009}:\u{2009}–\u{2009}–", isKnown: false)
        HomeMeaning(title: why, detail: "BT can't tell when you're free or what's next.")
        // Calendar explains the problem and links to System Settings.
        Button("Open Calendar") { router.select(.calendar) }.buttonStyle(HomeButtonStyle(isPrimary: false)).padding(.top, 24)
    }
}

private struct HomeCountdown: View {
    let number: String
    var unit = ""
    var isKnown = true
    @Environment(\.homeScale) private var scale

    var body: some View {
        HStack(alignment: .bottom, spacing: 11 * scale.x) {
            HomeNumber(text: number, size: 172 * scale.x, tracking: -0.015, line: 0.78, isKnown: isKnown)
            Text(unit).home(44 * scale.x, 600, width: 80, line: 1).foregroundStyle(.mac11(.muted)).padding(.bottom, 4)
        }
        .accessibilityHidden(!isKnown)
    }
}

private struct HomeMeaning: View {
    let title: String, detail: String
    @Environment(\.homeScale) private var scale

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).lineLimit(3).help(title)
            Text(detail).lineLimit(2).foregroundStyle(.mac11(.muted)).help(detail)
        }
        .home(24 * scale.text, 500, tracking: -0.01)
        .multilineTextAlignment(.leading)
        .fixedSize(horizontal: false, vertical: true)
        .padding(.top, 21)
    }
}

/// The parts of the work behind a deadline: done, next (dashed) and still open.
private struct HomeParts: View {
    let parts: [HomePart]

    var body: some View {
        HStack(alignment: .top, spacing: 4) {
            ForEach(parts) { part in
                VStack(alignment: .leading, spacing: 8) {
                    bar(part.state).frame(height: 6)
                    Text(part.name).home(12).lineLimit(1).foregroundStyle(.mac11(part.state == .open ? .muted : .ink))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .help(part.name)
            }
        }
        .padding(.top, 23)
    }

    @ViewBuilder private func bar(_ state: HomePart.State) -> some View {
        let shape = RoundedRectangle(cornerRadius: 2)
        switch state {
        case .done: shape.fill(.mac11(.ink))
        case .open: shape.fill(.mac11(.line))
        case .next:
            GeometryReader { space in
                Path { $0.move(to: CGPoint(x: 0, y: 3)); $0.addLine(to: CGPoint(x: space.size.width, y: 3)) }
                    .stroke(.mac11(.ink), style: StrokeStyle(lineWidth: 6, dash: [3, 3]))
            }
            .clipShape(shape)
        }
    }
}

/// One day from 8 AM to midnight, with what's on it.
private struct HomeStrip: View {
    let strip: HomeState.Strip
    private static let hours = ["8 AM", "noon", "4 PM", "8 PM", "midnight"]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            day.frame(height: 30)
            GeometryReader { space in
                let width = space.size.width
                ForEach(Array(Self.hours.enumerated()), id: \.offset) { index, hour in
                    let place = CGFloat(index) / CGFloat(Self.hours.count - 1)
                    // The first starts at the edge, the last ends there and the others are centered.
                    let anchor: CGFloat = index == 0 ? 0 : index == Self.hours.count - 1 ? 1 : 0.5
                    Text(hour).fixedSize().alignmentGuide(.leading) { $0.width * anchor - width * place }
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .frame(height: 16)
            .padding(.top, 8)
            HStack(spacing: 18) {
                HStack(spacing: 6) { RoundedRectangle(cornerRadius: 2).fill(HomeHue.block).frame(width: 10, height: 10); Text("On your calendar") }
                HStack(spacing: 6) { HomeHatch(color: HomeHue.hatchEdge, period: 5).clipShape(RoundedRectangle(cornerRadius: 2)).frame(width: 10, height: 10); Text("Suggested by BT") }
            }
            .padding(.top, 10)
        }
        .home(12)
        .foregroundStyle(.mac11(.muted))
        .padding(.top, 25)
        .accessibilityHidden(true)
    }

    private var day: some View {
        GeometryReader { space in
            let width = space.size.width
            RoundedRectangle(cornerRadius: 4).fill(HomeHue.track)
            ForEach(strip.blocks) { block in
                Group {
                    let shape = RoundedRectangle(cornerRadius: 4)
                    if block.isSuggested {
                        HomeHatch(color: HomeHue.hatch, period: 6).clipShape(shape)
                            .overlay(shape.strokeBorder(HomeHue.hatchEdge, style: StrokeStyle(lineWidth: 1, dash: [3, 2])))
                    } else {
                        shape.fill(HomeHue.block)
                    }
                }
                .frame(width: max(3, (block.end - block.start) * width))
                .help(block.title)
                .offset(x: block.start * width)
            }
            if let now = strip.now {
                Capsule().fill(.mac11(.ink)).frame(width: 2, height: 40).offset(x: min(now * width, width - 2), y: -5)
            }
        }
    }
}

/// BT's own suggestions: stripes falling to the right, 2 wide, `period` apart.
private struct HomeHatch: View {
    let color: Color
    let period: CGFloat

    var body: some View {
        Canvas { context, size in
            var stripes = Path()
            for x in stride(from: -size.height, to: size.width, by: period * 2.0.squareRoot()) {
                stripes.move(to: CGPoint(x: x, y: 0))
                stripes.addLine(to: CGPoint(x: x + size.height, y: size.height))
            }
            context.stroke(stripes, with: .color(color), lineWidth: 2)
        }
    }
}
