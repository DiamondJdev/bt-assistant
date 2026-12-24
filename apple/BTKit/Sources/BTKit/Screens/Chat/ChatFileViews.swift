import QuickLook
import SwiftUI
import UniformTypeIdentifiers

/// The draft's files, above the text in the box.
struct ComposerFileRow: View {
    let chat: ChatModel
    @State private var shown: URL?

    var body: some View {
        if !chat.draftFiles.isEmpty {
            FlowRow {
                ForEach(chat.draftFiles) { file in
                    let upload = chat.files?.uploads[file.id] ?? .waiting
                    FileChip(file: file, status: status(upload), isProblem: isFailed(upload), files: chat.files) { open(file) } actions: {
                        if isFailed(upload) {
                            Button { chat.retry(file) } label: { Image(systemName: "arrow.clockwise") }
                                .help("Upload again").accessibilityLabel("Upload \(file.name) again")
                        }
                        Button { chat.remove(file) } label: { Image(systemName: "xmark") }
                            .help("Remove").accessibilityLabel("Remove \(file.name)")
                    }
                }
            }
            .quickLookPreview($shown)
        }
    }

    private func status(_ upload: ComposerFiles.Upload) -> String {
        switch upload {
        case .waiting: "Waiting for BT's server"
        case .sending(let sent): "Uploading, \(Int(sent * 100))%"
        case .ready: "Ready"
        case .failed(let why): why
        }
    }

    private func isFailed(_ upload: ComposerFiles.Upload) -> Bool { if case .failed = upload { true } else { false } }

    private func open(_ file: ChatFile) {
        Task {
            do { shown = try await chat.files?.preview(of: file) } catch { chat.attachProblem = error.localizedDescription }
        }
    }
}

/// Why a file couldn't be attached, or why the draft has to wait for one.
struct FilesProblem: View {
    let chat: ChatModel

    var body: some View {
        if let problem = chat.attachProblem ?? chat.filesProblem {
            Text(problem).mac11(.small).foregroundStyle(.mac11(chat.attachProblem == nil ? .muted : .warn)).fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// The files on a message that was sent. They come from the server when this Mac has no copy.
struct SentFileRow: View {
    let files: [ChatFile]
    let chat: ChatModel
    @State private var shown: URL?
    @State private var problem: String?

    var body: some View {
        VStack(alignment: .trailing, spacing: 4) {
            FlowRow(alignment: .trailing) {
                ForEach(files) { file in
                    FileChip(file: file, status: nil, isProblem: false, files: chat.files) { open(file) } actions: {}
                }
            }
            if let problem { Text(problem).mac11(.small).foregroundStyle(.mac11(.warn)) }
        }
        .frame(maxWidth: 620, alignment: .trailing)
        .frame(maxWidth: .infinity, alignment: .trailing)
        .quickLookPreview($shown)
    }

    private func open(_ file: ChatFile) {
        Task {
            do { (shown, problem) = (try await chat.files?.preview(of: file), nil) } catch { problem = error.localizedDescription }
        }
    }
}

/// One file: what it is, how far it has got, and what can be done with it. Clicking it shows it.
struct FileChip<Actions: View>: View {
    let file: ChatFile
    /// Nil once it's on a sent message.
    let status: String?
    let isProblem: Bool
    /// Finds the picture, on this Mac or the server.
    let files: ComposerFiles?
    let open: () -> Void
    @ViewBuilder let actions: Actions

    var body: some View {
        HStack(spacing: 4) {
            Button(action: open) {
                HStack(spacing: 8) {
                    FileIcon(file: file, files: files)
                    VStack(alignment: .leading, spacing: 0) {
                        Text(file.name).mac11(.meta).lineLimit(1).truncationMode(.middle)
                        Text(status ?? file.size.formatted(.byteCount(style: .file)))
                            .mac11(.small).foregroundStyle(.mac11(isProblem ? .warn : .muted)).lineLimit(3)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("Show \(file.name)")
            .accessibilityLabel("\(file.name), \(status ?? "attached")")
            .accessibilityHint("Shows the file")
            actions.buttonStyle(.mac11(.ghost))
        }
        .padding(4)
        .padding(.trailing, 4)
        .background(.mac11(.raise), in: RoundedRectangle(cornerRadius: Mac11.Radius.m))
    }
}

private struct FileIcon: View {
    let file: ChatFile
    let files: ComposerFiles?
    @State private var picture: CGImage?

    var body: some View {
        ZStack {
            if let picture {
                Image(decorative: picture, scale: 2).resizable().scaledToFill()
            } else {
                Image(systemName: file.isImage ? "photo" : "doc.text").foregroundStyle(.mac11(.muted))
            }
        }
        .frame(width: 32, height: 32)
        .clipShape(RoundedRectangle(cornerRadius: 4))
        .task(id: file.id) {
            guard file.isImage, let url = try? await files?.copy(of: file) else { return }
            picture = await Self.thumbnail(url)
        }
    }

    /// Off the main actor and never at full size, because these can be large.
    private nonisolated static func thumbnail(_ url: URL) async -> CGImage? {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
        return CGImageSourceCreateThumbnailAtIndex(source, 0, [
            kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true, kCGImageSourceThumbnailMaxPixelSize: 64,
        ] as CFDictionary)
    }
}

/// Lines of chips that wrap.
private struct FlowRow: Layout {
    var alignment = HorizontalAlignment.leading
    private let gap: CGFloat = 8

    private func lines(_ subviews: Subviews, width: CGFloat) -> [(items: [(Int, CGSize)], size: CGSize)] {
        var lines: [(items: [(Int, CGSize)], size: CGSize)] = []
        for (index, view) in subviews.enumerated() {
            // Its natural width, up to a limit; what no longer fits there wraps.
            let ideal = min(view.sizeThatFits(.unspecified).width, 280, width)
            let size = CGSize(width: ideal, height: view.sizeThatFits(ProposedViewSize(width: ideal, height: nil)).height)
            if let last = lines.last, last.size.width + gap + size.width <= width {
                lines[lines.count - 1] = (last.items + [(index, size)], CGSize(width: last.size.width + gap + size.width, height: max(last.size.height, size.height)))
            } else {
                lines.append(([(index, size)], size))
            }
        }
        return lines
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache _: inout ()) -> CGSize {
        let lines = lines(subviews, width: proposal.width ?? .infinity)
        return CGSize(width: lines.map(\.size.width).max() ?? 0, height: lines.map(\.size.height).reduce(0, +) + gap * CGFloat(max(0, lines.count - 1)))
    }

    func placeSubviews(in bounds: CGRect, proposal _: ProposedViewSize, subviews: Subviews, cache _: inout ()) {
        var y = bounds.minY
        for line in lines(subviews, width: bounds.width) {
            var x = alignment == .trailing ? bounds.maxX - line.size.width : bounds.minX
            for (index, size) in line.items {
                subviews[index].place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
                x += size.width + gap
            }
            y += line.size.height + gap
        }
    }
}

/// The paperclip, with the system's file picker.
struct AttachButton: View {
    /// Nil where files can't be attached at all.
    let chat: ChatModel?
    @State private var isPicking = false

    var body: some View {
        let isOn = chat?.canAttach == true
        Button { isPicking = true } label: { Image(systemName: "paperclip") }
            .buttonStyle(.mac11(.ghost))
            .disabled(!isOn)
            .help(isOn ? "Attach text files or images" : chat == nil ? "Attach files in Chat" : "Attaching files isn't available here")
            .accessibilityLabel(isOn ? "Attach files" : "Attach, not available here")
            .fileImporter(isPresented: $isPicking, allowedContentTypes: [.item], allowsMultipleSelection: true) { result in
                guard let chat else { return }
                switch result {
                case .success(let urls): Task { await chat.attach(urls.map(ComposerFiles.Source.file)) }
                case .failure(let error): chat.attachProblem = error.localizedDescription
                }
            }
    }
}

#if os(macOS)
extension ComposerFiles.Source {
    /// Files or a picture on the clipboard. Empty when there's text, which the box pastes itself.
    static func pasted(from board: NSPasteboard) -> [Self] {
        if let urls = board.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL], !urls.isEmpty {
            return urls.map(Self.file)
        }
        guard board.string(forType: .string) == nil else { return [] }
        if let png = board.data(forType: .png) { return [.data(png, name: "Pasted image.png")] }
        // Screenshots and many apps put only a TIFF there.
        guard let tiff = board.data(forType: .tiff), let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) else { return [] }
        return [.data(png, name: "Pasted image.png")]
    }
}

/// Attaches files dropped on the box, and files or pictures pasted while it has the keyboard.
struct TakesFiles: ViewModifier {
    let chat: ChatModel?
    let isFocused: Bool
    @State private var monitor: Any?
    @State private var home = HomeWindow()
    @State private var isTargeted = false

    func body(content: Content) -> some View {
        content
            .overlay {
                if isTargeted { RoundedRectangle(cornerRadius: 14, style: .continuous).strokeBorder(.mac11(.act), lineWidth: 2) }
            }
            .dropDestination(for: URL.self) { urls, _ in
                let files = urls.filter(\.isFileURL)
                guard let chat, chat.canAttach, !files.isEmpty else { return false }
                Task { await chat.attach(files.map(ComposerFiles.Source.file)) }
                return true
            } isTargeted: { isTargeted = $0 && chat?.canAttach == true }
            .background(WindowFinder(home: home))
            .onChange(of: isFocused, initial: true) { isFocused ? listen() : stop() }
            .onDisappear(perform: stop)
    }

    /// The text field takes ⌘V before SwiftUI can, and pastes only text.
    private func listen() {
        guard monitor == nil, let chat else { return }
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [home] event in
            guard event.modifierFlags.intersection([.command, .shift, .option, .control]) == .command,
                  event.charactersIgnoringModifiers == "v" else { return event }
            let isTaken = MainActor.assumeIsolated {
                // The box keeps SwiftUI's focus while another window has the keyboard.
                guard chat.canAttach, let window = home.window, event.window === window else { return false }
                let sources = ComposerFiles.Source.pasted(from: .general)
                if !sources.isEmpty { Task { await chat.attach(sources) } }
                return !sources.isEmpty
            }
            return isTaken ? nil : event
        }
    }

    private func stop() {
        if let monitor { NSEvent.removeMonitor(monitor) }
        monitor = nil
    }
}

/// The window a view is in.
@MainActor
private final class HomeWindow { weak var window: NSWindow? }

private struct WindowFinder: NSViewRepresentable {
    let home: HomeWindow

    final class Finder: NSView {
        var home: HomeWindow?
        override func viewDidMoveToWindow() { home?.window = window }
    }

    func makeNSView(context: Context) -> Finder {
        let view = Finder()
        view.home = home
        return view
    }

    func updateNSView(_ view: Finder, context: Context) {}
}
#endif
