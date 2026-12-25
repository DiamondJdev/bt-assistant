import CoreGraphics
import Foundation
import Testing
@testable import BTKit

struct HomeClockTests {
    private let usual = HomeSchedule()

    private func point(_ hour: Double, _ radius: Double = HomeClock.rim) -> CGPoint {
        let angle = (hour - 12) * .pi / 12
        return CGPoint(x: radius * sin(angle), y: -radius * cos(angle))
    }

    /// Drags a hand through these hours, a quarter hour at a time as a pointer would.
    private func drag(_ period: HomePeriod, in schedule: HomeSchedule, through hours: [Double]) -> HomeClock.Drag {
        var drag = HomeClock.Drag(period, hour: schedule.hour(of: period), at: point(hours[0]))
        for (from, to) in zip(hours, hours.dropFirst()) {
            for step in stride(from: 0.0, through: 1, by: 0.25 / abs(to - from)) { drag = drag.moved(to: point(from + (to - from) * step)) }
            drag = drag.moved(to: point(to))
        }
        return drag
    }

    @Test func noonIsAtTheTop() {
        #expect(HomeClock.hour(at: CGPoint(x: 0, y: -100)) == 12)
        #expect(HomeClock.hour(at: CGPoint(x: 100, y: 0)) == 18)
        #expect(HomeClock.hour(at: CGPoint(x: -100, y: 0)) == 6)
        #expect((0..<24).allSatisfy { abs(HomeClock.hour(at: point(Double($0))).truncatingRemainder(dividingBy: 24) - Double($0)) < 0.001 })
    }

    @Test func theNearestHandIsPicked() {
        #expect(HomeClock.period(at: point(5), in: usual) == .morning)
        #expect(HomeClock.period(at: point(17, 60), in: usual) == .evening)
        #expect(HomeClock.period(at: point(8.5), in: usual) == nil && HomeClock.period(at: .zero, in: usual) == nil)
        let close = HomeSchedule(morning: 5, afternoon: 6, evening: 7)
        #expect(HomeClock.period(at: point(5.4), in: close) == .morning && HomeClock.period(at: point(5.6), in: close) == .afternoon)
    }

    @Test func aHandFollowsThePointerToTheNearestHour() {
        #expect(drag(.morning, in: usual, through: [5, 8.4]).hour(in: usual) == 8)
        // Pressing it off-center doesn't move it.
        #expect(HomeClock.Drag(.morning, hour: 5, at: point(5.4)).moved(to: point(5.4)).hour(in: usual) == 5)
    }

    /// Close to the center, a press beside the hand can be hours from it by angle.
    @Test func aHandPickedUpNearTheCenterStillEndsUpUnderThePointer() {
        let press = HomeClock.Drag(.morning, hour: 5, at: point(7.1, 28))
        #expect(press.moved(to: point(7.1, 28)).hour(in: usual) == 5)
        #expect(press.moved(to: point(7.5, 60)).moved(to: point(8)).hour(in: usual) == 8)
    }

    @Test(arguments: [4.8, 5.2]) func aHandDraggedAcrossTheCenterFollowsThePointer(out: Double) {
        let across = HomeClock.Drag(.evening, hour: 17, at: point(17)).moved(to: point(17, 60)).moved(to: .zero).moved(to: point(out, 60))
        #expect(across.hour(in: usual) == 13 && across.blockedLater(in: usual) == false)
        let round = [8, 11, 14.0].reduce(across) { $0.moved(to: point($1)) }
        #expect(round.hour(in: usual) == 14 && round.blockedLater(in: usual) == nil)
    }

    @Test func aHandStopsNextToItsNeighbor() {
        let past = drag(.afternoon, in: usual, through: [12, 20])
        #expect(past.hour(in: usual) == 16 && past.blockedLater(in: usual) == true)
        let before = drag(.afternoon, in: usual, through: [12, 3])
        #expect(before.hour(in: usual) == 6 && before.blockedLater(in: usual) == false)
        #expect(drag(.afternoon, in: usual, through: [12, 16]).blockedLater(in: usual) == nil)
    }

    @Test func noHandCrossesMidnight() {
        #expect(drag(.evening, in: usual, through: [17, 27]).hour(in: usual) == 23)
        #expect(drag(.morning, in: usual, through: [5, -4]).hour(in: usual) == 0)
        // Coming back the same way picks it up again.
        #expect(drag(.evening, in: usual, through: [17, 27, 21]).hour(in: usual) == 21)
    }

    @Test func theCenterMovesNothing() {
        let held = HomeClock.Drag(.morning, hour: 5, at: point(5, 40))
        #expect(held.moved(to: CGPoint(x: 5, y: 5)).hour(in: usual) == 5)
    }

    @Test func aStoppedHandSaysWhy() {
        func note(_ period: HomePeriod, later: Bool) -> String { usual.limitNote(for: period, later: later) { "\($0):00" } }
        #expect(note(.morning, later: true) == "At least an hour before Afternoon")
        #expect(note(.morning, later: false) == "0:00 is the earliest")
        #expect(note(.afternoon, later: false) == "At least an hour after Morning")
        #expect(note(.afternoon, later: true) == "At least an hour before Evening")
        #expect(note(.evening, later: false) == "At least an hour after Afternoon")
        #expect(note(.evening, later: true) == "23:00 is the latest")
    }
}
