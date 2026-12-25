import SwiftUI

extension HomePeriod {
    var name: String {
        switch self {
        case .morning: "Morning"
        case .afternoon: "Afternoon"
        case .evening: "Evening"
        }
    }

    fileprivate var note: String {
        switch self {
        case .morning: "The whole day, and your projects"
        case .afternoon: "The rest of today"
        case .evening: "Your projects, and what's due"
        }
    }

    fileprivate var icon: String {
        switch self {
        case .morning: "sunrise.fill"
        case .afternoon: "sun.max.fill"
        case .evening: "moon.fill"
        }
    }
}

extension HomeSchedule {
    func hour(of period: HomePeriod) -> Int {
        switch period {
        case .morning: morning
        case .afternoon: afternoon
        case .evening: evening
        }
    }

    /// Where a hand can go without reaching its neighbors.
    func hours(for period: HomePeriod) -> ClosedRange<Int> {
        switch period {
        case .morning: 0...(afternoon - 1)
        case .afternoon: (morning + 1)...(evening - 1)
        case .evening: (afternoon + 1)...23
        }
    }

    /// Why a hand can't go any later, or any earlier.
    func limitNote(for period: HomePeriod, later: Bool, time: (Int) -> String) -> String {
        switch (period, later) {
        case (.morning, false): "\(time(0)) is the earliest"
        case (.evening, true): "\(time(23)) is the latest"
        case (.morning, true): "At least an hour before \(HomePeriod.afternoon.name)"
        case (.afternoon, true): "At least an hour before \(HomePeriod.evening.name)"
        case (.afternoon, false): "At least an hour after \(HomePeriod.morning.name)"
        case (.evening, false): "At least an hour after \(HomePeriod.afternoon.name)"
        }
    }
}

/// The dial's measurements. Noon is at the top and a full turn is 24 hours, so 5 AM and 5 PM don't meet.
/// Points are from the center, y down.
enum HomeClock {
    static let rim = 124.0
    /// How far from a hand still counts as on it.
    static let reach = 16.0

    static func angle(_ hour: Int) -> Angle { .degrees(Double(hour - 12) * 15) }

    static func hour(at point: CGPoint) -> Double { 12 + atan2(point.x, -point.y) * 12 / .pi }

    /// The hand nearest to the pointer, if one is in reach. The hub belongs to none of them.
    static func period(at point: CGPoint, in schedule: HomeSchedule) -> HomePeriod? {
        let near = HomePeriod.allCases.map { period in (period, distance(from: point, to: angle(schedule.hour(of: period)).radians)) }
            .min { $0.1 < $1.1 }
        return near.flatMap { $0.1 <= reach ? $0.0 : nil }
    }

    private static func distance(from point: CGPoint, to angle: Double) -> Double {
        let hand = (x: sin(angle), y: -cos(angle))
        let along = min(max(point.x * hand.x + point.y * hand.y, 24), rim)
        return hypot(point.x - along * hand.x, point.y - along * hand.y)
    }

    /// One drag. It counts how far the pointer went round, so a hand stops at midnight instead of jumping across.
    struct Drag: Equatable {
        /// How far the pointer goes before a press becomes a drag, so a click beside the hand's middle doesn't move it.
        private static let slop = 3.0

        let period: HomePeriod
        private let start: CGPoint
        /// Where the pointer is, in hours. Below 0 or past 24 once it has gone over midnight.
        private let raw: Double
        private let hasMoved: Bool
        private let isInHub: Bool

        private init(period: HomePeriod, start: CGPoint, raw: Double, hasMoved: Bool, isInHub: Bool) {
            (self.period, self.start, self.raw, self.hasMoved, self.isInHub) = (period, start, raw, hasMoved, isInHub)
        }

        init(_ period: HomePeriod, hour: Int, at point: CGPoint) {
            self.init(period: period, start: point, raw: Double(hour), hasMoved: false, isInHub: false)
        }

        func moved(to point: CGPoint) -> Drag {
            guard hasMoved || hypot(point.x - start.x, point.y - start.y) >= Self.slop else { return self }
            // This close to the center, a small move is a big turn. Coming out, only where the pointer is counts.
            guard hypot(point.x, point.y) >= reach else { return Drag(period: period, start: start, raw: raw, hasMoved: true, isInHub: true) }
            let now = HomeClock.hour(at: point)
            return Drag(period: period, start: start, raw: isInHub ? now : raw + remainder(now - raw, 24), hasMoved: true, isInHub: false)
        }

        func hour(in schedule: HomeSchedule) -> Int {
            let hours = schedule.hours(for: period)
            return min(max(Int(raw.rounded()), hours.lowerBound), hours.upperBound)
        }

        /// Whether the pointer is past the latest hour (true) or the earliest (false). Nil when the hand is under it.
        func blockedLater(in schedule: HomeSchedule) -> Bool? {
            let wanted = Int(raw.rounded()), hour = hour(in: schedule)
            return wanted == hour ? nil : wanted > hour
        }
    }
}

/// Settings › Home schedule: a 24-hour clock with a hand for each time Home changes.
struct HomeClockCard: View {
    let schedule: HomeSchedule
    let setHour: (Int, HomePeriod) -> Void

    @State private var drag: HomeClock.Drag?
    /// Goes back to false however the drag ends. `onEnded` isn't called when macOS cancels one.
    @GestureState private var isPressed = false
    @State private var pointer = CGPoint.zero
    @State private var hovered: HomePeriod?
    /// The hand that can't go further, and why.
    @State private var limit: (period: HomePeriod, note: String)?
    @FocusState private var focused: HomePeriod?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let size = CGSize(width: 352, height: 320)

    var body: some View {
        HStack(spacing: 24) {
            VStack(spacing: 0) { ForEach(HomePeriod.allCases, id: \.self, content: row) }
                .accessibilityHidden(true)  // the hands say the same
            dial
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 20)
        .onChange(of: focused) { limit = nil }
    }

    private func row(_ period: HomePeriod) -> some View {
        HStack(spacing: 12) {
            disc(period)
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline) {
                    Text(period.name).mac11(.body, semibold: true)
                    Spacer(minLength: 0)
                    Text(Self.time(schedule.hour(of: period))).mac11(.title)
                }
                let stopped = limit?.period == period ? limit?.note : nil
                Text(stopped ?? period.note).mac11(.small).foregroundStyle(.mac11(stopped == nil ? .muted : .ink))
            }
            .lineLimit(1)
        }
        .frame(height: 72)
        .overlay(alignment: .top) { if period != .morning { Rectangle().fill(.mac11(.line)).frame(height: 1) } }
    }

    private func disc(_ period: HomePeriod) -> some View {
        let isDragged = drag?.period == period
        return Circle().fill(.mac11(isDragged ? .act : .ink))
            .frame(width: 28, height: 28)
            .overlay { Image(systemName: period.icon).font(.system(size: 14)).foregroundStyle(.mac11(isDragged ? .ink : .ground)) }
    }

    // MARK: The dial

    private var dial: some View {
        ZStack {
            face
            ForEach(HomePeriod.allCases, id: \.self) { period in
                Capsule().fill(.mac11(drag?.period == period ? .act : .ink))
                    .frame(width: 4, height: HomeClock.rim)  // ends under its disc
                    .offset(y: -HomeClock.rim / 2)
                    .rotationEffect(HomeClock.angle(schedule.hour(of: period)))
            }
            Circle().fill(.mac11(.ink)).frame(width: 12, height: 12)
            ForEach(HomePeriod.allCases, id: \.self, content: hand)
        }
        .frame(width: Self.size.width, height: Self.size.height)
        .animation(Mac11.animation(panel: false, reduceMotion: reduceMotion), value: schedule)
        .contentShape(Rectangle())
        .gesture(DragGesture(minimumDistance: 0).updating($isPressed) { _, isPressed, _ in isPressed = true }.onChanged(dragged))
        .onChange(of: isPressed) { if !isPressed { released() } }
        .onContinuousHover { phase in
            guard drag == nil else { return }
            if case .active(let place) = phase { hover(at: Self.fromCenter(place)) } else { hover(at: nil) }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("When Home changes")
    }

    private var face: some View {
        ZStack {
            Circle().fill(.mac11(.ground)).frame(width: HomeClock.rim * 2, height: HomeClock.rim * 2)
            ForEach(0..<24, id: \.self) { hour in
                let isNamed = hour.isMultiple(of: 3)
                Rectangle().fill(.mac11(isNamed ? .muted : .strong))
                    .frame(width: isNamed ? 2 : 1.5, height: isNamed ? 10 : 6)
                    .offset(y: isNamed ? -105 : -107)
                    .rotationEffect(HomeClock.angle(hour))
                if isNamed {
                    let angle = HomeClock.angle(hour).radians
                    Text(Self.date(hour).formatted(.dateTime.hour())).mac11(.axis).foregroundStyle(.mac11(.muted))
                        .fixedSize()
                        .offset(x: 161 * sin(angle), y: -153 * cos(angle))
                }
            }
            arc(from: .morning, to: .afternoon, .muted)
            arc(from: .afternoon, to: .evening, .ink)
            arc(from: .evening, to: .morning, .strong)
        }
        .accessibilityHidden(true)
    }

    private func arc(from start: HomePeriod, to end: HomePeriod, _ hue: Mac11.Hue) -> some View {
        let length = (schedule.hour(of: end) - schedule.hour(of: start) + 24) % 24
        return Circle().trim(from: 0, to: Double(length) / 24)
            .stroke(.mac11(hue), lineWidth: 4)
            .frame(width: HomeClock.rim * 2, height: HomeClock.rim * 2)
            .rotationEffect(HomeClock.angle(schedule.hour(of: start)) - .degrees(90))
    }

    private func hand(_ period: HomePeriod) -> some View {
        let angle = HomeClock.angle(schedule.hour(of: period))
        return disc(period)
            .overlay {
                if focused == period || hovered == period {
                    Circle().stroke(.mac11(focused == period ? .act : .strong), lineWidth: 2).frame(width: 34, height: 34)
                }
            }
            .focusable(interactions: .edit)
            .focused($focused, equals: period)
            .focusEffectDisabled()
            .onMoveCommand { step(period, later: $0 == .right || $0 == .up) }
            .accessibilityElement()
            .accessibilityLabel(period.name)
            .accessibilityValue(Self.time(schedule.hour(of: period)))
            .accessibilityHint(period.note)
            .accessibilityAdjustableAction { direction in
                step(period, later: direction == .increment)
                if let limit { AccessibilityNotification.Announcement(limit.note).post() }
            }
            .rotationEffect(-angle)  // the icon stays upright
            .offset(y: -HomeClock.rim)
            .rotationEffect(angle)
    }

    // MARK: Moving a hand

    private func hover(at point: CGPoint?) {
        hovered = point.flatMap { HomeClock.period(at: $0, in: schedule) }
        (hovered == nil ? NSCursor.arrow : .openHand).set()
    }

    private func dragged(_ value: DragGesture.Value) {
        let start = Self.fromCenter(value.startLocation)
        pointer = Self.fromCenter(value.location)
        guard let held = drag ?? HomeClock.period(at: start, in: schedule).map({ HomeClock.Drag($0, hour: schedule.hour(of: $0), at: start) })
        else { return }
        let now = held.moved(to: pointer)
        drag = now
        hovered = nil
        focused = now.period
        NSCursor.closedHand.set()
        move(now.period, to: now.hour(in: schedule), blockedLater: now.blockedLater(in: schedule))
    }

    private func released() {
        guard drag != nil else { return }
        drag = nil
        limit = nil
        hover(at: pointer)
    }

    private func step(_ period: HomePeriod, later: Bool) {
        guard drag == nil else { return }
        let hour = schedule.hour(of: period) + (later ? 1 : -1)
        let isAllowed = schedule.hours(for: period).contains(hour)
        move(period, to: isAllowed ? hour : schedule.hour(of: period), blockedLater: isAllowed ? nil : later)
    }

    private func move(_ period: HomePeriod, to hour: Int, blockedLater: Bool?) {
        limit = blockedLater.map { (period, schedule.limitNote(for: period, later: $0, time: Self.time)) }
        if hour != schedule.hour(of: period) { setHour(hour, period) }
    }

    private static func fromCenter(_ place: CGPoint) -> CGPoint { CGPoint(x: place.x - size.width / 2, y: place.y - size.height / 2) }

    private static func date(_ hour: Int) -> Date { Calendar.current.date(from: DateComponents(hour: hour, minute: 0)) ?? .now }

    private static func time(_ hour: Int) -> String { date(hour).formatted(.dateTime.hour().minute()) }
}
