import EventKit
import Foundation
import Testing
@testable import BTKit

private let devID = "com.diamondjdev.bt.dev"
private let prodID = "com.diamondjdev.bt"

@Suite @MainActor struct RuntimeProfileTests {
    private let support = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)

    @Test func profilesAreDisjoint() throws {
        let dev = try RuntimeProfile.resolve(bundleID: devID, support: support)
        let prod = try RuntimeProfile.resolve(bundleID: prodID, support: support)
        #expect(dev.id != prod.id)
        #expect(dev.root != prod.root)
        #expect(!dev.root.path.hasPrefix(prod.root.path + "/") && !prod.root.path.hasPrefix(dev.root.path + "/"))
        #expect(dev.hub?.absoluteString == "http://127.0.0.1:8081")
        #expect(prod.hub == nil)
        #expect(throws: RuntimeProfile.UnknownBundle.self) {
            try RuntimeProfile.resolve(bundleID: "com.example.other", support: support)
        }
    }

    /// The installed app must keep opening the store and inbox it opens today.
    @Test func productionKeepsItsExistingData() throws {
        let prod = try RuntimeProfile.resolve(bundleID: prodID, support: support)
        #expect(prod.storeURL == nil)
        #expect(prod.inboxDirectory == nil)
        #expect(!prod.isDev)
    }

    @Test func devKeepsItsDataUnderItsRoot() throws {
        let dev = try RuntimeProfile.resolve(bundleID: devID, support: support)
        #expect(dev.isDev)
        #expect(dev.storeURL?.path.hasPrefix(dev.root.path + "/") == true)
        #expect(dev.inboxDirectory?.path.hasPrefix(dev.root.path + "/") == true)
    }

    /// `bt-verify` runs a renamed copy of BT Dev, which must never open the owner's data or BT Dev's.
    @Test func aVerificationCopyKeepsItsOwnData() throws {
        let dev = try RuntimeProfile.resolve(bundleID: devID, support: support)
        let copy = try RuntimeProfile.resolve(bundleID: devID + ".verify-1a2b", support: support)
        let other = try RuntimeProfile.resolve(bundleID: devID + ".verify-3c4d", support: support)
        #expect(copy.isDev)
        #expect(Set([dev.root, copy.root, other.root]).count == 3)
        // Temporary chats keep their folder under this name, and each launch clears it.
        #expect(Set([dev.id, copy.id, other.id]).count == 3)
        #expect(!copy.root.path.hasPrefix(dev.root.path + "/"))
        #expect(copy.storeURL?.path.hasPrefix(copy.root.path + "/") == true)
        #expect(throws: RuntimeProfile.WrongBuild.self) { try copy.checked(buildMode: "release") }
        #expect(RuntimeProfile.isDevBundle(devID) && RuntimeProfile.isDevBundle(devID + ".verify-1a2b"))
        #expect(!RuntimeProfile.isDevBundle(prodID))
        for id in [devID + ".verify-", devID + ".verify-../x", devID + ".other"] {
            #expect(throws: RuntimeProfile.UnknownBundle.self, "\(id)") {
                try RuntimeProfile.resolve(bundleID: id, support: support)
            }
        }
    }

    /// A diagnostic build under the production ID would open production data.
    @Test func buildModeMustMatchTheIdentity() throws {
        for mode in ["debug", "profile"] {
            #expect(throws: RuntimeProfile.WrongBuild.self) {
                try RuntimeProfile.resolve(bundleID: prodID, support: support).checked(buildMode: mode)
            }
            #expect(try RuntimeProfile.resolve(bundleID: devID, support: support).checked(buildMode: mode).isDev)
        }
        #expect(try !RuntimeProfile.resolve(bundleID: prodID, support: support).checked(buildMode: "release").isDev)
        #expect(throws: RuntimeProfile.WrongBuild.self) {
            try RuntimeProfile.resolve(bundleID: devID, support: support).checked(buildMode: "release")
        }
    }

    @Test func devNeedsAnOptInToLeaveThisMac() {
        for local in ["http://127.0.0.1:8081", "http://localhost:8081", "http://[::1]:8081"] {
            #expect(ChatEndpoints(serverAddress: local, loopbackOnly: true) != nil, "\(local)")
        }
        for remote in ["https://bt.example.ts.net", "http://127.0.0.1.example.com", "http://localhost.example.com"] {
            #expect(ChatEndpoints(serverAddress: remote, loopbackOnly: true) == nil, "\(remote)")
            #expect(ChatEndpoints(serverAddress: remote, loopbackOnly: false) != nil, "\(remote)")
        }
    }

    @Test func readOnlyCalendarRefusesWrites() {
        let calendar = CalendarStore(readOnly: true)
        let event = calendar.newEvent()
        #expect(throws: CalendarReadOnly.self) { try calendar.save(event, span: .thisEvent) }
        #expect(throws: CalendarReadOnly.self) { try calendar.delete(event, span: .thisEvent) }
        #expect(calendar.writableCalendars().isEmpty)
        let module = CalendarModule(store: calendar)
        #expect(module.tools.map(\.name) == ["calendar_list_events"])
        #expect(CalendarModule(store: CalendarStore()).tools.count == 4)
    }
}
