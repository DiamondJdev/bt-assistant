import AppKit

/// The message being written: its files, whether it can go, and the copy of it on disk.
extension ChatModel {
    /// Only turns that run on this Mac take files.
    var canAttach: Bool { files != nil && endpoints != nil }
    var isReadingFiles: Bool { readingFiles > 0 }

    var currentDraft: ChatDraft {
        get { ChatDraft(text: draft, files: draftFiles) }
        set { (draft, draftFiles) = (newValue.text, newValue.files) }
    }

    /// Chat's own draft, also while the box holds a queued message.
    var ownDraft: ChatDraft {
        get { draftBeforeFollowUp ?? currentDraft }
        set { if isEditingFollowUp { draftBeforeFollowUp = newValue } else { currentDraft = newValue } }
    }

    func attach(_ sources: [ComposerFiles.Source]) async {
        guard let files, canAttach else { return }
        let space = ChatFile.maxPerMessage - draftFiles.count
        let box = boxOwner
        readingFiles += 1
        defer { readingFiles -= 1 }
        var (added, problems) = await files.stage(Array(sources.prefix(max(0, space))))
        guard boxOwner == box else {
            added.forEach { files.forget($0, deletingCopy: true) }
            attachProblem = "BT was still reading your files when another message took the box. Attach them again."
            return
        }
        if sources.count > space { problems.append("A message can have up to \(ChatFile.maxPerMessage) files.") }
        // Two drops can be read at the same time.
        let extra = added.dropFirst(max(0, ChatFile.maxPerMessage - draftFiles.count))
        extra.forEach { files.forget($0, deletingCopy: true) }
        added.removeLast(extra.count)
        draftFiles += added
        files.upload(added)
        attachProblem = problems.isEmpty ? nil : problems.joined(separator: " ")
    }

    /// Whose draft is in the box: Chat's, an edit's, a queued message's or an Inbox reply's.
    private var boxOwner: [String?] { [editing?.id, isEditingFollowUp ? followUp?.id : nil, draftBeforeVisit == nil ? nil : "inbox"] }

    /// Takes a file off the draft. An upload still running then counts for nothing.
    func remove(_ file: ChatFile) {
        draftFiles.removeAll { $0.id == file.id }
        attachProblem = nil
        // A message being edited, sent or queued, still has its own files if the edit is cancelled.
        let isNeeded = editing?.files.contains(file) == true || followUp?.files.contains(file) == true
        guard !isNeeded else { return }
        files?.forget(file, deletingCopy: !turns.contains { $0.files.contains(file) })
    }

    func retry(_ file: ChatFile) { files?.upload([file]) }

    /// Why the draft can't go yet because of its files.
    var filesProblem: String? {
        if isReadingFiles { return "Wait until BT has read your files." }
        // A queued message keeps its model.
        return filesProblem(of: draftFiles, for: isEditingFollowUp ? followUp?.choice : choice)
    }

    func filesProblem(of wanted: [ChatFile], for choice: ModelChoice?) -> String? {
        guard let files, !wanted.isEmpty else { return nil }
        for file in wanted {
            switch files.uploads[file.id] {
            case .ready?: continue
            case .failed?: return "A file didn't upload. Try it again or remove it."
            case .waiting?, .sending?, nil: return "Wait until the files are uploaded."
            }
        }
        return imageProblem(wanted, for: choice)
    }

    /// Why a model can't take these images. Nil while its record isn't known: the runtime still refuses before anything is stored.
    func imageProblem(_ files: [ChatFile], for choice: ModelChoice?) -> String? {
        let images = files.filter(\.isImage)
        guard !images.isEmpty, let choice, let model = models(of: choice.provider).value?.first(where: { $0.id == choice.model }) else { return nil }
        guard model.inputTypes?.contains("image") == true, let limit = model.fileLimits?["image"] else {
            return "BT can't send images to \(model.name) yet. Pick another model or remove the image."
        }
        guard let large = images.first(where: { $0.size > limit }) else { return nil }
        return "“\(large.name)” is too large for \(model.name)."
    }

    /// Puts a message that didn't go out back in the composer, before anything typed since.
    func takeBack(_ text: String, _ files: [ChatFile], shownAs shown: SentTurn?) {
        let isShown = shown?.view == view
        if let shown, isShown, let index = turns.firstIndex(where: { $0.id == shown.turnID }) {
            turns.replaceSubrange(index...index, with: shown.replaced?.rest ?? [])
        }
        if let replaced = shown?.replaced {
            guard replaced.isEdit else { return }  // nobody typed it
            if isShown { return edit(replaced.turn, as: text, files: files) }
        }
        // Not into an edit made since: it goes under that, with the draft.
        let back = ChatDraft(text: text, files: files)
        if !isShown, let chats = draftBeforeVisit {
            // The box is Inbox's, and closing it puts this one back.
            draftBeforeVisit = back.joined(with: chats)
            return saveDraft()
        }
        if editing == nil { ownDraft = back.joined(with: ownDraft) } else { draftBeforeEdit = back.joined(with: draftBeforeEdit) }
    }

    /// Uploads a taken-back message's files again under new ids, wherever the message ended up.
    func renewFiles(_ missing: [ChatFile]) {
        guard let files else { return }
        let new = Dictionary(uniqueKeysWithValues: zip(missing.map(\.id), files.renew(missing)))
        draftFiles = draftFiles.map { new[$0.id] ?? $0 }
        draftBeforeEdit.files = draftBeforeEdit.files.map { new[$0.id] ?? $0 }
        if let own = draftBeforeFollowUp { draftBeforeFollowUp?.files = own.files.map { new[$0.id] ?? $0 } }
        if let chats = draftBeforeVisit { draftBeforeVisit?.files = chats.files.map { new[$0.id] ?? $0 } }
        uploadDraftFiles()
    }

    // MARK: On disk

    /// Brings back what was being written when BT closed, and deletes copies nothing needs.
    func restoreDraft(keeping pending: [ChatFile]?) {
        guard let files else { return }
        currentDraft = files.loadDraft()
        attachProblem = followUps?.problem
        // Nil means the unsent message can't be read, so its files can't be told apart.
        if let pending, let followUps, followUps.problem == nil { files.keepOnly(draftFiles + pending + followUps.files) }
    }

    func uploadDraftFiles() {
        files?.upload(draftFiles + draftBeforeEdit.files + (draftBeforeVisit?.files ?? []) + (draftBeforeFollowUp?.files ?? []) + (followUps?.files(on: direct?.server) ?? []))
    }

    /// Everything typed and not yet on its way, in one draft. An edit comes back as ordinary text.
    private var unsent: ChatDraft {
        (replies.map(\.outgoing) + [isEditUntouched ? nil : ownDraft, draftBeforeEdit, draftBeforeVisit])
            .compactMap(\.self).reduce(ChatDraft()) { $0.joined(with: $1) }
    }

    /// Saved a moment after the last keystroke.
    func draftChanged() {
        guard files != nil else { return }
        savingDraft?.cancel()
        savingDraft = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(400))
            if !Task.isCancelled { self?.saveDraft() }
        }
    }

    /// Quitting can come before that moment is over.
    func saveDraftOnQuit() {
        // Without a queue it runs before the notification returns, which is the last chance.
        NotificationCenter.default.addObserver(forName: NSApplication.willTerminateNotification, object: nil, queue: nil) { [weak self] _ in
            MainActor.assumeIsolated { self?.saveDraft() }
        }
    }

    func saveDraft() {
        savingDraft?.cancel()
        saveFollowUpEdit()
        do { try files?.save(unsent) } catch { attachProblem = "BT couldn't save your draft on this Mac: \(error.localizedDescription)" }
    }
}
