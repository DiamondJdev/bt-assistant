// Drives bt-verify's copy of BT Dev through macOS Accessibility. `bt-verify ui …` compiles and runs it.
// It addresses the app by PID and never moves the owner's pointer.
import AppKit
import ApplicationServices
import ScreenCaptureKit

struct Failure: Error, CustomStringConvertible { let description: String }

func attribute<T>(_ element: AXUIElement, _ name: String) -> T? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
    return value as? T
}

struct Node {
    let element: AXUIElement
    let depth: Int
    let role: String
    let label: String
    let value: String
    let enabled: Bool
    let selected: Bool
    let frame: CGRect

    init(_ element: AXUIElement, depth: Int) {
        self.element = element
        self.depth = depth
        role = (attribute(element, kAXRoleAttribute) ?? "?").replacingOccurrences(of: "AX", with: "")
        let names: [String?] = [
            attribute(element, kAXDescriptionAttribute), attribute(element, kAXTitleAttribute),
            attribute(element, kAXPlaceholderValueAttribute),
        ]
        label = names.compactMap { $0 }.first { !$0.isEmpty } ?? ""
        let raw: CFTypeRef? = attribute(element, kAXValueAttribute)
        value = (raw as? String) ?? (raw as? NSNumber)?.stringValue ?? ""
        enabled = attribute(element, kAXEnabledAttribute) ?? true
        selected = attribute(element, kAXSelectedAttribute) ?? false
        var rect = CGRect.zero
        if let box: AXValue = attribute(element, "AXFrame") { AXValueGetValue(box, .cgRect, &rect) }
        frame = rect
    }

    /// SwiftUI puts a Text's words in its value and a button's in its label.
    var name: String { label.isEmpty ? value : label }

    var line: String {
        var text = String(repeating: "  ", count: depth) + role
        if !label.isEmpty { text += " \"\(label)\"" }
        if !value.isEmpty { text += " value=\"\(value)\"" }
        if !enabled { text += " disabled" }
        if selected { text += " selected" }
        return text + " @\(Int(frame.minX)),\(Int(frame.minY)) \(Int(frame.width))x\(Int(frame.height))"
    }
}

func walk(_ element: AXUIElement, depth: Int = 0, into nodes: inout [Node]) {
    guard depth < 60 else { return }
    nodes.append(Node(element, depth: depth))
    for child in attribute(element, kAXChildrenAttribute) ?? [AXUIElement]() { walk(child, depth: depth + 1, into: &nodes) }
}

struct Options {
    var words: [String] = []
    var values: [String: String] = [:]

    init(_ arguments: [String]) throws {
        var rest = arguments[...]
        while let next = rest.popFirst() {
            guard next.hasPrefix("--") else { words.append(next); continue }
            guard let value = rest.popFirst() else { throw Failure(description: "\(next) needs a value") }
            values[String(next.dropFirst(2))] = value
        }
    }

    func word(_ index: Int, _ what: String) throws -> String {
        guard words.indices.contains(index) else { throw Failure(description: "missing \(what)") }
        return words[index]
    }
}

@MainActor
struct Driver {
    let pid: pid_t
    let app: AXUIElement

    static func checkAccess() throws {
        for (granted, pane) in [(AXIsProcessTrusted(), "Accessibility"), (CGPreflightScreenCaptureAccess(), "Screen & System Audio Recording")] where !granted {
            throw Failure(description: "no access: allow the app running this agent in System Settings › Privacy & Security › \(pane)")
        }
    }

    init(pid: pid_t) throws {
        // macOS now and then has no answer for a moment.
        var bundleID: String?
        for _ in 0..<10 {
            bundleID = NSRunningApplication(processIdentifier: pid)?.bundleIdentifier
            if bundleID != nil { break }
            usleep(100_000)
        }
        guard bundleID?.hasPrefix("com.diamondjdev.bt.dev.verify-") == true else {
            throw Failure(description: "PID \(pid) is not a bt-verify copy; refusing to drive it")
        }
        self.pid = pid
        app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 5)
    }

    /// macOS lists only the windows on the Space in front, so add the two it always gives.
    func windows() -> [AXUIElement] {
        let listed: [AXUIElement] = attribute(app, kAXWindowsAttribute) ?? []
        let always: [AXUIElement?] = [attribute(app, kAXFocusedWindowAttribute), attribute(app, kAXMainWindowAttribute)]
        return always.compactMap { $0 }.reduce(listed) { found, window in found.contains { CFEqual($0, window) } ? found : found + [window] }
    }

    func title(_ window: AXUIElement) -> String { attribute(window, kAXTitleAttribute) ?? "" }

    func window(_ options: Options) throws -> AXUIElement {
        let all = windows()
        guard let wanted = options.values["window"] else {
            // The app's focused window is right even in the background.
            if let focused: AXUIElement = attribute(app, kAXFocusedWindowAttribute) { return focused }
            guard let first = all.first else { throw Failure(description: "the app has no window open") }
            return first
        }
        if let match = all.first(where: { title($0) == wanted }) { return match }
        // On another Space. The Window menu focuses it without bringing the app forward.
        AXUIElementPerformAction(try menuItem(["Window", wanted]), kAXPressAction as CFString)
        for _ in 0..<20 {
            if let match = windows().first(where: { title($0) == wanted }) { return match }
            usleep(100_000)
        }
        throw Failure(description: "window \(wanted) did not come up; open: \(windows().map(title))")
    }

    func nodes(_ options: Options) throws -> [Node] {
        var found: [Node] = []
        walk(try window(options), into: &found)
        return found
    }

    /// The one element with this name, or failing that starting with or containing it. Otherwise an error listing the candidates, so a click never lands on a guess.
    func find(_ options: Options, _ name: String, roles: Set<String>? = nil) throws -> Node {
        let all = try nodes(options).filter { node in
            if let role = options.values["role"] { return node.role == role }
            return roles?.contains(node.role) ?? true
        }
        let exact = all.filter { $0.name == name || $0.value == name }
        let starts = exact.isEmpty ? all.filter { $0.name.hasPrefix(name) } : exact
        let matches = starts.isEmpty ? all.filter { $0.name.localizedCaseInsensitiveContains(name) } : starts
        if let text = options.values["index"] {
            guard let index = Int(text), matches.indices.contains(index) else {
                throw Failure(description: "--index \(text) is out of range; \(matches.count) matches")
            }
            return matches[index]
        }
        guard matches.count == 1 else {
            let list = matches.isEmpty ? "" : "; pick one with --role or --index:\n" + matches.enumerated().map { "[\($0)] \($1.line.trimmingCharacters(in: .whitespaces))" }.joined(separator: "\n")
            throw Failure(description: "\(matches.count) elements match \"\(name)\"\(list)")
        }
        return matches[0]
    }

    func perform(_ action: String, on node: Node) throws {
        guard node.enabled else { throw Failure(description: "disabled: \(node.line)") }
        let result = AXUIElementPerformAction(node.element, action as CFString)
        guard result == .success else {
            var actions: CFArray?
            AXUIElementCopyActionNames(node.element, &actions)
            throw Failure(description: "\(action) failed (\(result.rawValue)); has \(actions as? [String] ?? []): \(node.line)")
        }
        print("\(action) \(node.line.trimmingCharacters(in: .whitespaces))")
    }

    func menuItem(_ path: [String]) throws -> AXUIElement {
        guard var current: AXUIElement = attribute(app, kAXMenuBarAttribute) else { throw Failure(description: "no menu bar") }
        for part in path {
            var items: [AXUIElement] = attribute(current, kAXChildrenAttribute) ?? []
            if items.count == 1, let only = items.first, attribute(only, kAXRoleAttribute) == kAXMenuRole {
                items = attribute(only, kAXChildrenAttribute) ?? []
            }
            guard let next = items.first(where: { title($0) == part }) else {
                throw Failure(description: "no menu item \(part); have \(items.map(title).filter { !$0.isEmpty })")
            }
            current = next
        }
        return current
    }

    func key(_ combo: String) throws {
        guard NSRunningApplication(processIdentifier: pid)?.isActive == true else {
            throw Failure(description: "keys only work in the app in front, and BT isn't; use `ui menu`, or `ui front` first")
        }
        let codes: [String: CGKeyCode] = [
            "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53, "left": 123, "right": 124, "down": 125, "up": 126,
            "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
            "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29, "o": 31, "u": 32,
            "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "comma": 43, "n": 45, "m": 46,
        ]
        let modifiers: [String: CGEventFlags] = ["cmd": .maskCommand, "shift": .maskShift, "opt": .maskAlternate, "ctrl": .maskControl]
        let parts = combo.lowercased().split(separator: "+").map(String.init)
        guard let last = parts.last, let code = codes[last] else { throw Failure(description: "unknown key in \(combo)") }
        var flags: CGEventFlags = []
        for part in parts.dropLast() {
            guard let flag = modifiers[part] else { throw Failure(description: "unknown modifier \(part)") }
            flags.insert(flag)
        }
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down) else { throw Failure(description: "no event") }
            event.flags = flags
            event.post(tap: .cghidEventTap)  // a file panel is another process, which postToPid can't reach
            usleep(50_000)  // or this process can end before the event is delivered
        }
        print("sent \(combo)")
    }

    func shot(_ path: String, _ options: Options) async throws {
        let target = Node(try window(options), depth: 0).frame
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        let mine = content.windows.filter { $0.owningApplication?.processID == pid }
        guard let window = mine.first(where: { $0.frame.integral == target.integral }) else {
            throw Failure(description: "no capturable window at \(target); have \(mine.map(\.frame))")
        }
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let configuration = SCStreamConfiguration()
        configuration.width = Int(filter.contentRect.width * CGFloat(filter.pointPixelScale))
        configuration.height = Int(filter.contentRect.height * CGFloat(filter.pointPixelScale))
        configuration.showsCursor = false
        configuration.ignoreShadowsSingleWindow = true
        let image: CGImage
        do {
            image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
        } catch {
            throw Failure(description: "macOS can't capture this window now. An open popover on a Space that isn't showing causes it: close the popover, or `ui front` first. \(error.localizedDescription)")
        }
        guard let data = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else {
            throw Failure(description: "could not encode the screenshot")
        }
        try data.write(to: URL(fileURLWithPath: path))
        print("\(path) \(image.width)x\(image.height)")
    }

    func run(_ command: String, _ options: Options) async throws {
        switch command {
        case "windows":
            for window in windows() { print(Node(window, depth: 0).line) }
        case "tree":
            let filter = options.words.first
            for node in try nodes(options) where filter == nil || node.line.localizedCaseInsensitiveContains(filter!) {
                // Unnamed groups are most of SwiftUI's tree and say nothing.
                if filter != nil || !(node.role == "Group" && node.name.isEmpty) { print(node.line) }
            }
        case "press":
            try perform(options.values["action"] ?? kAXPressAction, on: find(options, options.word(0, "element name")))
        case "set":
            let node = try find(options, options.word(0, "field name"), roles: ["TextField", "TextArea", "ComboBox"])
            let text = try options.word(1, "text")
            AXUIElementSetAttributeValue(node.element, kAXFocusedAttribute as CFString, kCFBooleanTrue)
            let result = AXUIElementSetAttributeValue(node.element, kAXValueAttribute as CFString, text as CFString)
            guard result == .success else { throw Failure(description: "set failed (\(result.rawValue)): \(node.line)") }
            print("set \(node.role) \"\(node.label)\"")
        case "wait":
            let name = try options.word(0, "text")
            let gone = options.words.dropFirst().first == "gone"
            let limit = Double(options.values["timeout"] ?? "10") ?? 10
            let deadline = Date().addingTimeInterval(limit)
            repeat {
                let hit = try nodes(options).first { $0.line.localizedCaseInsensitiveContains(name) }
                if (hit == nil) == gone { print(hit?.line.trimmingCharacters(in: .whitespaces) ?? "gone: \(name)"); return }
                try await Task.sleep(for: .milliseconds(200))
            } while Date() < deadline
            throw Failure(description: "timed out after \(limit) s waiting for \"\(name)\"\(gone ? " to go" : "")")
        case "menu":
            let item = try menuItem(options.words)
            guard attribute(item, kAXEnabledAttribute) ?? false else { throw Failure(description: "menu item is disabled: \(options.words)") }
            let result = AXUIElementPerformAction(item, kAXPressAction as CFString)
            guard result == .success else { throw Failure(description: "menu press failed (\(result.rawValue))") }
            print("chose \(options.words.joined(separator: " › "))")
        case "key":
            try key(options.word(0, "key"))
        case "front":
            let running = NSRunningApplication(processIdentifier: pid)
            running?.activate()
            for _ in 0..<20 where running?.isActive != true { try await Task.sleep(for: .milliseconds(100)) }
            guard running?.isActive == true else { throw Failure(description: "macOS kept another app in front") }
        case "quit":
            NSRunningApplication(processIdentifier: pid)?.terminate()
        case "resize":
            guard var size = Optional(CGSize(width: Double(try options.word(0, "width")) ?? 0, height: Double(try options.word(1, "height")) ?? 0)),
                  size.width > 0, size.height > 0, let value = AXValueCreate(.cgSize, &size) else { throw Failure(description: "bad size") }
            let window = try window(options)
            AXUIElementSetAttributeValue(window, kAXSizeAttribute as CFString, value)
            print(Node(window, depth: 0).line)
        case "shot":
            try await shot(options.word(0, "output path"), options)
        default:
            throw Failure(description: "unknown command \(command)")
        }
    }
}

let arguments = Array(CommandLine.arguments.dropFirst())
do {
    guard arguments.count >= 2, let pid = pid_t(arguments[0]) else {
        throw Failure(description: "usage: btui PID windows|tree|press|set|wait|menu|key|resize|shot|front|quit …")
    }
    _ = NSApplication.shared  // ScreenCaptureKit needs a window server connection
    try Driver.checkAccess()
    if arguments[1] == "access" { exit(0) }
    try await Driver(pid: pid).run(arguments[1], Options(Array(arguments.dropFirst(2))))
} catch {
    FileHandle.standardError.write(Data("btui: \(error)\n".utf8))
    exit(1)
}
