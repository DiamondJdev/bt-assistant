#if os(macOS)
import AppKit
import Carbon.HIToolbox
import ServiceManagement
import Testing
@testable import BTKit

@MainActor
struct LoginLaunchTests {
    @Test func loginLeavesMainWindowClosed() {
        let launch = LoginWindowLaunch()
        var openCount = 0
        launch.connect { openCount += 1 }

        let event = openApplicationEvent()
        event.setParam(NSAppleEventDescriptor(enumCode: AEKeyword(keyAELaunchedAsLogInItem)),
                       forKeyword: AEKeyword(keyAEPropData))
        launch.finishLaunching(event: event)
        #expect(openCount == 0)

        launch.openMainWindow()
        #expect(openCount == 1)
    }

    @Test func normalLaunchOpensWhenMenuIsReady() {
        let launch = LoginWindowLaunch()
        var openCount = 0
        launch.finishLaunching(event: openApplicationEvent())
        launch.connect { openCount += 1 }
        launch.connect { openCount += 1 }
        #expect(openCount == 1)
    }

    @Test func revokedLoginDoesNotLoop() throws {
        let service = FakeLoginService()
        let login = LoginLaunch(service: service)
        #expect(try login.start(register: false) == .notRegistered)
        #expect(service.registerCount == 0)
        #expect(try login.start(register: true) == .enabled)

        service.status = .requiresApproval
        #expect(try login.start(register: false) == .requiresApproval)
        #expect(try login.start(register: true) == .requiresApproval)
        #expect(service.registerCount == 1)

        #expect(try login.stop() == .notRegistered)
        #expect(try login.start(register: false) == .notRegistered)
        #expect(service.unregisterCount == 1)
        #expect(service.registerCount == 1)
    }

    /// macOS answers `.notFound` for an app that has never been registered.
    @Test func aFreshInstallCanEnableLogin() throws {
        let service = FakeLoginService()
        service.status = .notFound
        let login = LoginLaunch(service: service)
        #expect(try login.start(register: false) == .notRegistered)
        #expect(service.registerCount == 0)
        #expect(try login.start(register: true) == .enabled)
        #expect(service.registerCount == 1)
    }

    private func openApplicationEvent() -> NSAppleEventDescriptor {
        NSAppleEventDescriptor(eventClass: AEEventClass(kCoreEventClass), eventID: AEEventID(kAEOpenApplication),
                               targetDescriptor: nil, returnID: Int16(kAutoGenerateReturnID),
                               transactionID: Int32(kAnyTransactionID))
    }
}

private final class FakeLoginService: LoginItemService {
    var status: SMAppService.Status = .notRegistered
    private(set) var registerCount = 0
    private(set) var unregisterCount = 0

    func register() throws {
        registerCount += 1
        status = .enabled
    }

    func unregister() throws {
        unregisterCount += 1
        status = .notRegistered
    }
}
#endif
