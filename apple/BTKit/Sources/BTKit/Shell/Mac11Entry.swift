import Foundation
import UserNotifications

public enum Mac11NotificationSubject: Equatable, Sendable {
    case inbox(id: String)
    case chat(id: String)
    case event(id: String, date: Date)
    case focus
    case integrations

    private static let kindKey = "btSubject"
    private static let idKey = "btSubjectID"
    private static let dateKey = "btSubjectDate"

    public var userInfo: [String: Any] {
        switch self {
        case let .inbox(id): [Self.kindKey: "inbox", Self.idKey: id]
        case let .chat(id): [Self.kindKey: "chat", Self.idKey: id]
        case let .event(id, date): [Self.kindKey: "event", Self.idKey: id, Self.dateKey: date]
        case .focus: [Self.kindKey: "focus"]
        case .integrations: [Self.kindKey: "integrations"]
        }
    }

    public init?(requestID: String, actionID: String, userInfo: [AnyHashable: Any]) {
        guard actionID == UNNotificationDefaultActionIdentifier else { return nil }
        let id = (userInfo[Self.idKey] as? String).flatMap { $0.isEmpty ? nil : $0 }
        switch (userInfo[Self.kindKey] as? String, id) {
        case ("inbox", let id?): self = .inbox(id: id)
        case ("chat", let id?): self = .chat(id: id)
        case ("event", let id?):
            guard let date = userInfo[Self.dateKey] as? Date,
                  date.timeIntervalSinceReferenceDate.isFinite else { return nil }
            self = .event(id: id, date: date)
        case ("focus", _): self = .focus
        case ("integrations", _): self = .integrations
        case (nil, _) where userInfo[Self.kindKey] == nil && requestID == SystemPhaseNotifier.requestID:
            self = .focus
        default: return nil
        }
    }

    var target: Mac11Target {
        switch self {
        case let .inbox(id): .inbox(itemID: id)
        case let .chat(id): .chat(sessionID: id)
        case let .event(id, date): .calendar(.day, date: date, eventID: id)
        case .focus: .focus
        case .integrations: .settings(.integrations)
        }
    }
}

/// Holds an entry request until the app's native window actions are ready.
@MainActor
public final class Mac11Entry {
    private let router: Mac11Router
    private var showMain: (() -> Void)?
    private var pending: Mac11Target?

    public init(router: Mac11Router) {
        self.router = router
    }

    public func connect(showMain: @escaping () -> Void, showSettings: @escaping () -> Void) {
        self.showMain = showMain
        router.showSettings = showSettings
        if let pending {
            self.pending = nil
            open(pending)
        }
    }

    public func open(_ target: Mac11Target) {
        guard let showMain else {
            pending = target
            return
        }
        router.openFromEntry(target)
        if case .settings = target { return }
        showMain()
    }

    @discardableResult
    public func openNotification(requestID: String, actionID: String, userInfo: [AnyHashable: Any]) -> Bool {
        guard let subject = Mac11NotificationSubject(requestID: requestID, actionID: actionID, userInfo: userInfo) else { return false }
        openNotification(subject)
        return true
    }

    public func openNotification(_ subject: Mac11NotificationSubject) {
        open(subject.target)
    }
}
