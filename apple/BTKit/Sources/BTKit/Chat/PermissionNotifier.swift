import AppKit
import UserNotifications

/// What macOS shows for a waiting question.
struct PermissionNotice: Equatable {
    static let prefix = "bt.permission."
    static let (allow, deny) = ("bt.permission.allow", "bt.permission.deny")
    /// About what a banner shows without cutting it off.
    static let longest = 100

    let id: String
    let title: String
    let body: String
    /// Only for a command that is all there to read. Anything else is allowed in BT.
    let canAllow: Bool

    init(id: String, title: String, body: String, canAllow: Bool) {
        (self.id, self.title, self.body, self.canAllow) = (id, title, body, canAllow)
    }

    init(_ ask: PermissionAsk) {
        let what = switch ask.kind {
        case "command": "run a command"
        case "edit": "change a file"
        case "read": "read a file"
        default: "do something"
        }
        let place = URL(fileURLWithPath: ask.project).lastPathComponent
        self.init(
            id: ask.id, title: "\(BTLive.providerName(ask.provider) ?? ask.provider) wants to \(what) in \(place)", body: ask.title,
            canAllow: ask.kind == "command" && ask.text.isEmpty && ask.folder == ask.project
                && ask.title.count <= Self.longest && !ask.title.contains(where: \.isNewline)
        )
    }

    /// Which question one of its buttons answers. Nil for a click on the notification itself, which opens the chat.
    static func answer(requestID: String, actionID: String) -> (askID: String, allow: Bool)? {
        guard requestID.hasPrefix(prefix), [allow, deny].contains(actionID) else { return nil }
        return (String(requestID.dropFirst(prefix.count)), actionID == allow)
    }
}

/// Tells the owner about a waiting question while they're in another app, and takes the notice back once it's answered.
@MainActor
final class PermissionNotifier {
    /// `isWaiting` is false once the question has its answer, which can be before macOS shows anything.
    typealias Post = (_ notice: PermissionNotice, _ sessionID: String, _ isWaiting: @escaping @MainActor () -> Bool) -> Void

    private let isInFront: () -> Bool
    private let post: Post
    private let remove: ([String]) -> Void
    /// By chat.
    private var waiting: [String: [PermissionAsk]] = [:]
    private var posted: Set<String> = []

    init(isInFront: @escaping () -> Bool, post: @escaping Post, remove: @escaping ([String]) -> Void) {
        (self.isInFront, self.post, self.remove) = (isInFront, post, remove)
    }

    /// All that a chat waits for now.
    func update(_ asks: [PermissionAsk], in sessionID: String) {
        waiting[sessionID] = asks.isEmpty ? nil : asks
        let answered = posted.subtracting(waiting.values.joined().map(\.id))
        if !answered.isEmpty { remove(answered.sorted()) }
        posted.subtract(answered)
        if !isInFront() { notify() }
    }

    /// The owner went to another app, perhaps without seeing the card.
    func leftBT() { notify() }

    private func notify() {
        for (sessionID, asks) in waiting {
            for ask in asks where posted.insert(ask.id).inserted {
                post(PermissionNotice(ask), sessionID) { [weak self] in self?.posted.contains(ask.id) == true }
            }
        }
    }
}

extension PermissionNotifier {
    /// Uses macOS's notifications, which only an app bundle has.
    static func system() -> PermissionNotifier {
        let center = UNUserNotificationCenter.current()
        let deny = UNNotificationAction(identifier: PermissionNotice.deny, title: "Deny")
        // Not from a locked Mac.
        let allow = UNNotificationAction(identifier: PermissionNotice.allow, title: "Allow once", options: .authenticationRequired)
        center.setNotificationCategories([
            UNNotificationCategory(identifier: PermissionNotice.allow, actions: [allow, deny], intentIdentifiers: []),
            UNNotificationCategory(identifier: PermissionNotice.deny, actions: [deny], intentIdentifiers: []),
        ])
        // Nothing waits when BT starts, so what an earlier run left behind can't be answered.
        center.getDeliveredNotifications { left in
            let old = left.map(\.request.identifier).filter { $0.hasPrefix(PermissionNotice.prefix) }
            UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: old)
        }
        let notifier = PermissionNotifier(isInFront: { NSApplication.shared.isActive }) { notice, sessionID, isWaiting in
            Task { await show(notice, in: sessionID, while: isWaiting) }
        } remove: { ids in
            center.removeDeliveredNotifications(withIdentifiers: ids.map { PermissionNotice.prefix + $0 })
        }
        Task { [weak notifier] in
            for await _ in NotificationCenter.default.notifications(named: NSApplication.didResignActiveNotification).map({ _ in () }) {
                notifier?.leftBT()
            }
        }
        return notifier
    }

    private static func show(_ notice: PermissionNotice, in sessionID: String, while isWaiting: @MainActor () -> Bool) async {
        let center = UNUserNotificationCenter.current()
        // The card is in BT either way.
        guard (try? await center.requestAuthorization(options: [.alert, .sound])) == true, isWaiting() else { return }
        let content = UNMutableNotificationContent()
        (content.title, content.body, content.sound) = (notice.title, notice.body, .default)
        content.categoryIdentifier = notice.canAllow ? PermissionNotice.allow : PermissionNotice.deny
        content.threadIdentifier = "approvals"
        content.userInfo = Mac11NotificationSubject.chat(id: sessionID).userInfo
        let id = PermissionNotice.prefix + notice.id
        try? await center.add(UNNotificationRequest(identifier: id, content: content, trigger: nil))
        if !isWaiting() { center.removeDeliveredNotifications(withIdentifiers: [id]) }
    }
}

extension ChatModel {
    /// Notifies the owner about waiting questions. The app calls it once.
    public func notifyAboutPermissions() { permissions.notifier = .system() }

    /// A button on one of those notifications. False when it's about something else.
    public func answerNotification(requestID: String, actionID: String) async -> Bool {
        guard let (askID, allow) = PermissionNotice.answer(requestID: requestID, actionID: actionID) else { return false }
        if let ask = permissions.asks.first(where: { $0.id == askID }) { await answer(ask, allow: allow) }
        return true
    }
}
