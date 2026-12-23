#if os(macOS)
import AppKit
import Carbon.HIToolbox
import ServiceManagement

public enum LoginState: Equatable {
    case notRegistered
    case enabled
    case requiresApproval
    case unavailable
}

@MainActor
protocol LoginItemService {
    var status: SMAppService.Status { get }
    func register() throws
    func unregister() throws
}

extension SMAppService: LoginItemService {}

@MainActor
public struct LoginLaunch {
    private let service: any LoginItemService

    public init() {
        self.init(service: SMAppService.mainApp)
    }

    init(service: any LoginItemService) {
        self.service = service
    }

    /// Pass true only in response to the owner's request to enable login.
    public func start(register: Bool) throws -> LoginState {
        if register && state == .notRegistered {
            try service.register()
        }
        return state
    }

    public func stop() throws -> LoginState {
        switch service.status {
        case .enabled, .requiresApproval: try service.unregister()
        default: break
        }
        return state
    }

    public static func openSystemSettings() {
        SMAppService.openSystemSettingsLoginItems()
    }

    private var state: LoginState {
        switch service.status {
        // An app that has never been registered is `.notFound`, and registering it works.
        case .notRegistered, .notFound: .notRegistered
        case .enabled: .enabled
        case .requiresApproval: .requiresApproval
        @unknown default: .unavailable
        }
    }
}

@MainActor
public final class LoginWindowLaunch {
    private var launchedAtLogin = false
    private var pendingOpen = false
    private var open: (() -> Void)?

    public init() {}

    public func observeLaunchEvent(_ event: NSAppleEventDescriptor?) {
        guard let event, event.eventClass == AEEventClass(kCoreEventClass),
              event.eventID == AEEventID(kAEOpenApplication) else { return }
        let loginItem = AEKeyword(keyAELaunchedAsLogInItem)
        launchedAtLogin = launchedAtLogin
            || event.paramDescriptor(forKeyword: AEKeyword(keyAEPropData))?.enumCodeValue == loginItem
            || event.paramDescriptor(forKeyword: loginItem) != nil
    }

    public func finishLaunching(event: NSAppleEventDescriptor?) {
        observeLaunchEvent(event)
        if !launchedAtLogin { openMainWindow() }
    }

    public func connect(open: @escaping () -> Void) {
        self.open = open
        if pendingOpen { openMainWindow() }
    }

    public func openMainWindow() {
        pendingOpen = open == nil
        open?()
    }
}
#endif
