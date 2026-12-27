// swift-tools-version: 6.0
import Foundation
import PackageDescription

// `make bench` measures an optimized BTKit. Its tests only drive it, and optimizing them too would double each build.
let testSettings: [SwiftSetting] = ProcessInfo.processInfo.environment["BT_BENCH"] == nil ? [] : [.unsafeFlags(["-Onone"])]

let package = Package(
    name: "BTKit",
    platforms: [.macOS(.v14), .iOS(.v17)],
    products: [.library(name: "BTKit", targets: ["BTKit"])],
    targets: [
        .target(name: "BTKit", resources: [.process("Resources")],
                swiftSettings: [.define("BT_DIAGNOSTICS", .when(configuration: .debug))]),
        .testTarget(name: "BTKitTests", dependencies: ["BTKit"],
                    swiftSettings: [.define("BT_DIAGNOSTICS", .when(configuration: .debug))] + testSettings),
    ]
)
