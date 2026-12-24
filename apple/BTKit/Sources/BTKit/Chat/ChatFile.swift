import CryptoKit
import Foundation
import ImageIO
import UniformTypeIdentifiers

/// A file on a message, as the server knows it.
public struct ChatFile: Codable, Equatable, Identifiable, Sendable {
    static let maxBytes = 10_000_000  // the same in bt/transcript/attachments.py
    static let maxPerMessage = 10
    /// The most Anthropic takes on a side.
    static let maxPixels = 8000

    public let id: String
    public let name: String
    /// Found in the bytes, never taken from the name.
    public let mediaType: String
    public let size: Int
    public let sha256: String

    var isImage: Bool { mediaType.hasPrefix("image/") }

    struct Unusable: LocalizedError, Equatable {
        let errorDescription: String?
    }

    /// A new file with these bytes. Throws when BT can't take it.
    init(name: String, data: Data) throws {
        guard !data.isEmpty else { throw Unusable(errorDescription: "“\(name)” is empty.") }
        guard data.count <= Self.maxBytes else { throw Self.tooLarge(name) }
        guard let type = Self.mediaType(of: data) else {
            throw Unusable(errorDescription: "BT can't read “\(name)”. It takes text files and PNG, JPEG, GIF and WebP images.")
        }
        if type.hasPrefix("image/") {
            let source = CGImageSourceCreateWithData(data as CFData, nil)
            let facts = source.flatMap { CGImageSourceCopyPropertiesAtIndex($0, 0, nil) } as? [CFString: Any]
            guard let width = facts?[kCGImagePropertyPixelWidth] as? Int, let height = facts?[kCGImagePropertyPixelHeight] as? Int else {
                throw Unusable(errorDescription: "“\(name)” is damaged, so BT can't use it.")
            }
            guard max(width, height) <= Self.maxPixels else {
                throw Unusable(errorDescription: "“\(name)” is larger than \(Self.maxPixels.formatted()) pixels on a side. Make it smaller first.")
            }
        }
        self.init(id: UUID().uuidString.lowercased(), name: name, mediaType: type, size: data.count, sha256: Self.hash(data))
    }

    init(id: String, name: String, mediaType: String, size: Int, sha256: String) {
        (self.id, self.name, self.mediaType, self.size, self.sha256) = (id, name, mediaType, size, sha256)
    }

    /// The same file as a new upload, for when the server can't use the old one here.
    var renewed: ChatFile { ChatFile(id: UUID().uuidString.lowercased(), name: name, mediaType: mediaType, size: size, sha256: sha256) }

    private var ending: String {
        switch mediaType {
        case "image/png": "png"
        case "image/jpeg": "jpg"
        case "image/gif": "gif"
        case "image/webp": "webp"
        default: "txt"
        }
    }

    /// What Quick Look calls it: the owner's name for it. The name may come from anywhere, so it stays inside its folder, and
    /// its ending never has text opened as more than text.
    var previewName: String {
        let plain = name.replacing(/[\/:\p{Cc}]/, with: "-").drop { $0 == "." }
        let safe = plain.isEmpty || plain.utf8.count > 240 ? "File" : String(plain)
        let type = UTType(filenameExtension: (safe as NSString).pathExtension)
        let fits = isImage ? type?.preferredMIMEType == mediaType
            : [UTType.plainText, .sourceCode, .json].contains { type?.conforms(to: $0) == true } && type?.conforms(to: .html) == false
        return fits ? safe : "\(safe).\(ending)"
    }

    /// This Mac's copy. Its name comes from the id and the type, so nothing from outside ends up in a path.
    func url(in root: URL) -> URL? {
        guard let id = UUID(uuidString: id) else { return nil }
        return Self.folder(root).appendingPathComponent("\(id.uuidString.lowercased()).\(ending)")
    }

    static func folder(_ root: URL) -> URL { root.appendingPathComponent("attachments", isDirectory: true) }
    static func tooLarge(_ name: String) -> Unusable {
        Unusable(errorDescription: "“\(name)” is too large. Files can be up to \(maxBytes / 1_000_000) MB.")
    }
    static func hash(_ data: Data) -> String { SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined() }

    /// The same rules as `media_type` on the server.
    static func mediaType(of data: Data) -> String? {
        if data.starts(with: [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) { return "image/png" }
        if data.starts(with: [0xFF, 0xD8, 0xFF]) { return "image/jpeg" }
        if data.starts(with: Data("GIF87a".utf8)) || data.starts(with: Data("GIF89a".utf8)) { return "image/gif" }
        if data.starts(with: Data("RIFF".utf8)), data.dropFirst(8).starts(with: Data("WEBP".utf8)) { return "image/webp" }
        let isText = String(data: data, encoding: .utf8) != nil && !data.contains { $0 < 0x20 && ![0x09, 0x0A, 0x0C, 0x0D].contains($0) }
        return isText ? "text/plain" : nil
    }
}

/// A message that hasn't been sent: the text and the files with it.
struct ChatDraft: Codable, Equatable {
    var text = ""
    var files: [ChatFile] = []

    var isEmpty: Bool { text.isEmpty && files.isEmpty }

    /// This one first, then `other`.
    func joined(with other: ChatDraft) -> ChatDraft {
        ChatDraft(
            text: [text, other.text].filter { !$0.isEmpty }.joined(separator: "\n"),
            files: files + other.files.filter { file in !files.contains { $0.id == file.id } }
        )
    }
}

/// How the app hands files to the server and gets them back.
protocol AttachmentAPI: Sendable {
    func upload(_ file: ChatFile, from url: URL, as profileID: String, progress: @escaping @Sendable (Double) -> Void) async throws
    func download(_ id: String, as profileID: String) async throws -> Data
}

struct URLSessionAttachmentAPI: AttachmentAPI {
    let endpoints: ChatEndpoints

    func upload(_ file: ChatFile, from url: URL, as profileID: String, progress: @escaping @Sendable (Double) -> Void) async throws {
        var request = request(file.id, "PUT", profileID)
        // Headers hold only ASCII, so the name is percent-encoded.
        request.setValue(file.name.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? "file", forHTTPHeaderField: "X-BT-Name")
        request.setValue(String(file.size), forHTTPHeaderField: "X-BT-Size")
        request.setValue(file.sha256, forHTTPHeaderField: "X-BT-SHA256")
        let (data, response) = try await URLSession.shared.upload(for: request, fromFile: url, delegate: UploadProgress(report: progress))
        try check(data, response)
    }

    func download(_ id: String, as profileID: String) async throws -> Data {
        let (data, response) = try await URLSession.shared.data(for: request(id, "GET", profileID))
        try check(data, response)
        return data
    }

    private func request(_ id: String, _ method: String, _ profileID: String) -> URLRequest {
        var request = URLRequest(url: endpoints.attachmentURL(id: id))
        request.httpMethod = method
        request.setValue(profileID, forHTTPHeaderField: "X-BT-Profile")
        return request
    }

    private func check(_ data: Data, _ response: URLResponse) throws {
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard status == 200 else { throw ChatServerError(status: status, body: data) }
    }
}

private final class UploadProgress: NSObject, URLSessionTaskDelegate {
    private let report: @Sendable (Double) -> Void
    init(report: @escaping @Sendable (Double) -> Void) { self.report = report }

    func urlSession(_: URLSession, task _: URLSessionTask, didSendBodyData _: Int64, totalBytesSent: Int64, totalBytesExpectedToSend: Int64) {
        if totalBytesExpectedToSend > 0 { report(Double(totalBytesSent) / Double(totalBytesExpectedToSend)) }
    }
}
