import Foundation

/// Which BT this process is. Resolved from the bundle ID before anything opens a store, so BT Dev
/// can never touch the installed app's data.
public struct RuntimeProfile: Equatable, Sendable {
    public struct UnknownBundle: Error, Equatable { public let bundleID: String }
    /// A debug or profile build carrying the production ID, or the reverse.
    public struct WrongBuild: Error, Equatable { public let profile: String, buildMode: String }

    static let devBundleID = "com.diamondjdev.bt.dev"
    /// What `bt-verify` renames its copy of BT Dev to, plus an ID for the checkout.
    static let verifyBundlePrefix = devBundleID + ".verify-"
    static let productionBundleID = "com.diamondjdev.bt"
    /// `UserDefaults` key: the owner let BT Dev use a server that isn't on this Mac.
    public static let remoteHubKey = "allowRemoteHub"

    public let id: String
    /// Where this profile's new files go.
    public let root: URL
    /// The server address used until one is saved in Settings.
    public let hub: URL?
    /// The SwiftData file. Nil keeps SwiftData's default location, where the installed app's data already is.
    public let storeURL: URL?
    /// Heartbeats are deleted once read, so BT Dev must not share the editor's inbox. Nil is `~/.bt/inbox`.
    public let inboxDirectory: URL?

    public var isDev: Bool { id.hasPrefix("mac-dev") }

    public static func resolve(bundleID: String, support: URL) throws -> RuntimeProfile {
        switch bundleID {
        case _ where isDevBundle(bundleID):
            let checkout = bundleID == devBundleID ? nil : String(bundleID.dropFirst(verifyBundlePrefix.count))
            let folder = checkout.map { "BT Verify \($0)" } ?? "BT Dev"
            let root = support.appendingPathComponent(folder, isDirectory: true)
            return RuntimeProfile(
                id: checkout.map { "mac-dev-\($0)" } ?? "mac-dev", root: root, hub: URL(string: "http://127.0.0.1:8081"),
                storeURL: root.appendingPathComponent("BT.store"),
                inboxDirectory: root.appendingPathComponent("inbox", isDirectory: true)
            )
        case productionBundleID:
            return RuntimeProfile(
                id: "mac", root: support.appendingPathComponent("BT", isDirectory: true), hub: nil,
                storeURL: nil, inboxDirectory: nil
            )
        default:
            throw UnknownBundle(bundleID: bundleID)
        }
    }

    /// BT Dev itself, or a verification copy of it with its own data and preferences.
    static func isDevBundle(_ bundleID: String) -> Bool {
        guard bundleID != devBundleID else { return true }
        guard bundleID.hasPrefix(verifyBundlePrefix) else { return false }
        let checkout = bundleID.dropFirst(verifyBundlePrefix.count)
        return !checkout.isEmpty && checkout.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber) }
    }

    /// Returns self when the build mode stamped in Info.plist fits the identity.
    public func checked(buildMode: String) throws -> RuntimeProfile {
        guard isDev == (buildMode != "release") else { throw WrongBuild(profile: id, buildMode: buildMode) }
        return self
    }

    /// True in BT Dev until the owner opts in to a server elsewhere.
    static var loopbackOnly: Bool {
        isDevBundle(Bundle.main.bundleIdentifier ?? "") && !UserDefaults.standard.bool(forKey: remoteHubKey)
    }
}
