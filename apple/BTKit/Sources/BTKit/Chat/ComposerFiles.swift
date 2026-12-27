import Foundation
import Observation

/// This Mac's copies of files on messages, and how far each has got to the server.
///
/// The draft itself lists its files (`ChatModel.draftFiles`). A copy stays here until the message is on the server,
/// and after that saves a download.
@MainActor
@Observable
final class ComposerFiles {
    enum Upload: Equatable {
        case waiting, sending(Double), ready
        case failed(String)
    }

    private(set) var uploads: [String: Upload] = [:]
    @ObservationIgnored let root: URL
    @ObservationIgnored var makeAPI: () -> (any AttachmentAPI)? = { nil }
    @ObservationIgnored private var tasks: [String: Task<Void, Never>] = [:]
    @ObservationIgnored private let profileID: () throws -> String
    private var draftURL: URL { PrivateFile.directFolder(root).appendingPathComponent("draft.json") }

    init(root: URL, profileID: @escaping () throws -> String) {
        self.root = root
        self.profileID = profileID
    }

    // MARK: Uploading

    /// Reads files off the main actor and copies the usable ones here. Each problem is a sentence for the owner.
    nonisolated func stage(_ sources: [Source]) async -> (files: [ChatFile], problems: [String]) {
        var files: [ChatFile] = [], problems: [String] = []
        for source in sources {
            do {
                let (name, data) = try source.read()
                let file = try ChatFile(name: name, data: data)
                guard let url = file.url(in: root) else { continue }
                try PrivateFile.write(data, to: url)
                files.append(file)
            } catch {
                problems.append(error.localizedDescription)
            }
        }
        return (files, problems)
    }

    enum Source: Sendable {
        case file(URL)
        case data(Data, name: String)

        func read() throws -> (String, Data) {
            switch self {
            case .data(let data, let name): return (name, data)
            case .file(let url):
                let facts = try url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
                let name = url.lastPathComponent
                guard facts.isRegularFile == true else { throw ChatFile.Unusable(errorDescription: "“\(name)” isn't a file BT can attach.") }
                // Checked before reading, so a huge file is never loaded.
                guard facts.fileSize ?? 0 <= ChatFile.maxBytes else { throw ChatFile.tooLarge(name) }
                return (name, try Data(contentsOf: url))
            }
        }
    }

    /// Uploads whatever isn't on its way or there already. The server answers a repeat as it did the first time.
    func upload(_ files: [ChatFile]) {
        for file in files {
            switch uploads[file.id] {
            case .ready, .sending: continue
            case .waiting, .failed, nil: start(file)
            }
        }
    }

    private func start(_ file: ChatFile) {
        guard let url = file.url(in: root) else { return uploads[file.id] = .failed(missing(file).localizedDescription) }
        guard let api = makeAPI() else { return uploads[file.id] = .waiting }
        let isHere = FileManager.default.fileExists(atPath: url.path)
        uploads[file.id] = .sending(0)
        tasks[file.id] = Task {
            let result: Upload
            do {
                if isHere {
                    try await api.upload(file, from: url, as: profileID()) { sent in
                        Task { @MainActor in
                            if case .sending(let shown)? = self.uploads[file.id], sent > shown { self.uploads[file.id] = .sending(sent) }
                        }
                    }
                } else {
                    // An edited message's file, whose copy went once the message was sent. The server has it.
                    _ = try await copy(of: file)
                }
                result = .ready
            } catch let error as ChatFile.Unusable {
                result = .failed(error.localizedDescription)
            } catch let error as ChatServerError {
                result = .failed(error.message)
            } catch {
                result = .failed("BT's server didn't take it. Try again when it's back.")
            }
            // Removed, or given to another server, since. Whoever cancelled this has said what it is now.
            guard !Task.isCancelled else { return }
            uploads[file.id] = result
            tasks[file.id] = nil
        }
    }

    /// The server already has these: they come from a message it stored.
    func markReady(_ files: [ChatFile]) {
        for file in files { uploads[file.id] = .ready }
    }

    /// Forgets an upload, so its answer changes nothing when it comes.
    func forget(_ file: ChatFile, deletingCopy: Bool = false) {
        tasks.removeValue(forKey: file.id)?.cancel()
        uploads[file.id] = nil
        guard deletingCopy, let url = file.url(in: root) else { return }
        try? FileManager.default.removeItem(at: url)
        try? FileManager.default.removeItem(at: previews(of: url))
    }

    /// Another server knows none of these.
    func forgetServer() {
        tasks.values.forEach { $0.cancel() }
        tasks = [:]
        uploads = [:]
    }

    /// The same files under new ids, for when the server no longer has the old ones or another conversation took them.
    func renew(_ files: [ChatFile]) -> [ChatFile] {
        files.map { old in
            let new = old.renewed
            guard let from = old.url(in: root), let to = new.url(in: root),
                  (try? FileManager.default.copyItem(at: from, to: to)) != nil else { return old }
            forget(old)
            return new
        }
    }

    // MARK: Copies

    /// This Mac's copy, fetched from the server if it isn't here.
    func copy(of file: ChatFile) async throws -> URL {
        guard let url = file.url(in: root) else { throw missing(file) }
        if FileManager.default.fileExists(atPath: url.path) { return url }
        guard let data = try? await makeAPI()?.download(file.id, as: profileID()), try await keep(data, of: file, at: url) else { throw missing(file) }
        return url
    }

    /// False when these aren't the file's bytes. Off the main actor, like `stage`: they can be 10 MB.
    private nonisolated func keep(_ data: Data, of file: ChatFile, at url: URL) async throws -> Bool {
        guard ChatFile.hash(data) == file.sha256 else { return false }
        try PrivateFile.write(data, to: url)
        return true
    }

    /// Another copy under its own name, for Quick Look, which shows the file's name. `keepOnly` removes it at the next launch.
    func preview(of file: ChatFile) async throws -> URL {
        let copy = try await copy(of: file)
        let url = previews(of: copy).appendingPathComponent(file.previewName)
        if !FileManager.default.fileExists(atPath: url.path) { try await duplicate(copy, at: url) }
        return url
    }

    private nonisolated func duplicate(_ copy: URL, at url: URL) async throws { try PrivateFile.write(Data(contentsOf: copy), to: url) }

    private func previews(of copy: URL) -> URL {
        ChatFile.folder(root).appendingPathComponent("shown/\(copy.deletingPathExtension().lastPathComponent)", isDirectory: true)
    }

    private func missing(_ file: ChatFile) -> ChatFile.Unusable {
        ChatFile.Unusable(errorDescription: "BT couldn't get “\(file.name)” from the server. Try again, or remove it and attach it again.")
    }

    /// Deletes every copy but these. Run at launch, before anything else can want one.
    func keepOnly(_ files: [ChatFile]) {
        let kept = Set(files.compactMap { $0.url(in: root)?.lastPathComponent })
        let folder = ChatFile.folder(root)
        for name in (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? [] where !kept.contains(name) {
            try? FileManager.default.removeItem(at: folder.appendingPathComponent(name))
        }
    }

    // MARK: The draft

    func loadDraft() -> ChatDraft {
        (try? Data(contentsOf: draftURL)).flatMap { try? JSONDecoder().decode(ChatDraft.self, from: $0) } ?? ChatDraft()
    }

    func save(_ draft: ChatDraft) throws {
        if draft.isEmpty {
            if FileManager.default.fileExists(atPath: draftURL.path) { try FileManager.default.removeItem(at: draftURL) }
        } else {
            try PrivateFile.write(JSONEncoder().encode(draft), to: draftURL)
        }
    }
}
