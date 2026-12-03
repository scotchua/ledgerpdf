import CryptoKit
import Darwin
import Foundation

struct NotePublishedCopy: Sendable {
    let url: URL
    let cleanupWarning: Bool
}

enum NotePublishError: LocalizedError {
    case filename, sourceChanged, outputExists, folderUnavailable, cannotWrite
    case cleanupFailed(stage: String)
    case publishedUnverified(name: String, stage: String?)

    var errorDescription: String? {
        switch self {
        case .filename: return "Enter a PDF filename without a folder path."
        case .sourceChanged: return "The original PDF changed or is unavailable. Open it again before saving."
        case .outputExists: return "A file already has that name. Choose a new filename."
        case .folderUnavailable: return "Choose an available folder in Files."
        case .cannotWrite: return "The PDF could not be created in that folder. Choose another folder."
        case .cleanupFailed(let stage):
            return "The annotated copy was not saved, and temporary file \(stage) could not be removed. Inspect the chosen folder before sharing it."
        case .publishedUnverified(let name, let stage):
            let temporary = stage.map { " Temporary file \($0) may also remain." } ?? ""
            return "A file named \(name) may have been created, but its contents could not be verified. Do not share it; inspect the chosen folder.\(temporary)"
        }
    }
}

enum NoteFilePublisher {
    static func filename(_ input: String) throws -> String {
        let name = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard name.utf8.count <= 180, name.count > 4, name.lowercased().hasSuffix(".pdf"),
              !name.hasPrefix("."), !name.contains("/"), !name.contains("\\"),
              !name.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains)
        else { throw NotePublishError.filename }
        return name
    }

    static func publish(_ data: Data, source: URL, expectedSourceSHA256: String,
                        directory: URL, filename input: String) throws -> NotePublishedCopy {
        let name = try filename(input)
        guard directory.isFileURL, source.isFileURL, !data.isEmpty else { throw NotePublishError.folderUnavailable }
        let fileAccess = source.startAccessingSecurityScopedResource()
        let folderAccess = directory.startAccessingSecurityScopedResource()
        defer {
            if folderAccess { directory.stopAccessingSecurityScopedResource() }
            if fileAccess { source.stopAccessingSecurityScopedResource() }
        }
        var error: NSError?
        var result: Result<NotePublishedCopy, Error>?
        NSFileCoordinator(filePresenter: nil).coordinate(
            readingItemAt: source, options: .withoutChanges, writingItemAt: directory,
            options: .forMerging, error: &error
        ) { currentSource, currentFolder in
            result = Result {
                let folder = open(currentFolder.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
                guard folder >= 0 else { throw NotePublishError.folderUnavailable }
                defer { close(folder) }
                let checkSource = {
                    guard try currentHash(currentSource) == expectedSourceSHA256 else {
                        throw NotePublishError.sourceChanged
                    }
                }
                try checkSource()
                let warning = try publishExclusively(data, folder: folder, name: name) {
                    var pinned = stat(), resolved = stat()
                    guard fstat(folder, &pinned) == 0, lstat(currentFolder.path, &resolved) == 0,
                          pinned.st_dev == resolved.st_dev, pinned.st_ino == resolved.st_ino else {
                        throw NotePublishError.folderUnavailable
                    }
                    try checkSource()
                }
                return NotePublishedCopy(url: currentFolder.appendingPathComponent(name), cleanupWarning: warning)
            }
        }
        if let result { return try result.get() }
        if error != nil { throw NotePublishError.folderUnavailable }
        throw NotePublishError.cannotWrite
    }

    private static func currentHash(_ url: URL) throws -> String {
        let fd = open(url.path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)
        guard fd >= 0 else { throw NotePublishError.sourceChanged }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? handle.close() }
        var info = stat()
        guard fstat(fd, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG,
              info.st_size > 0, info.st_size <= 128 * 1024 * 1024 else { throw NotePublishError.sourceChanged }
        var length = 0
        var hasher = SHA256()
        while let block = try handle.read(upToCount: 64 * 1024), !block.isEmpty {
            length += block.count
            guard length <= info.st_size else { throw NotePublishError.sourceChanged }
            hasher.update(data: block)
        }
        var atPath = stat()
        guard length == info.st_size, lstat(url.path, &atPath) == 0,
              info.st_dev == atPath.st_dev, info.st_ino == atPath.st_ino else { throw NotePublishError.sourceChanged }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }

    private static func sameIdentity(_ lhs: stat, _ rhs: stat) -> Bool {
        lhs.st_dev == rhs.st_dev && lhs.st_ino == rhs.st_ino &&
            (lhs.st_mode & S_IFMT) == S_IFREG && (rhs.st_mode & S_IFMT) == S_IFREG
    }

    private static func verifiedName(_ name: String, folder: Int32,
                                     stageFD: Int32, expected: SHA256.Digest,
                                     expectedLength: Int) -> Bool {
        var staged = stat(), named = stat(), opened = stat()
        guard fstat(stageFD, &staged) == 0,
              fstatat(folder, name, &named, AT_SYMLINK_NOFOLLOW) == 0,
              sameIdentity(staged, named), named.st_size == expectedLength else { return false }
        let finalFD = openat(folder, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)
        guard finalFD >= 0 else { return false }
        defer { close(finalFD) }
        guard fstat(finalFD, &opened) == 0, sameIdentity(staged, opened) else { return false }
        var hasher = SHA256(), length = 0
        var buffer = [UInt8](repeating: 0, count: 64 * 1024)
        while true {
            let readCount = buffer.withUnsafeMutableBytes { bytes -> Int in
                Darwin.read(finalFD, bytes.baseAddress!, bytes.count)
            }
            if readCount < 0 && errno == EINTR { continue }
            guard readCount >= 0 else { return false }
            if readCount == 0 { break }
            length += readCount
            guard length <= expectedLength else { return false }
            hasher.update(data: Data(buffer.prefix(readCount)))
        }
        var finalNamed = stat(), finalOpened = stat()
        return length == expectedLength && hasher.finalize() == expected &&
            fstat(finalFD, &finalOpened) == 0 &&
            fstatat(folder, name, &finalNamed, AT_SYMLINK_NOFOLLOW) == 0 &&
            sameIdentity(staged, finalOpened) && sameIdentity(staged, finalNamed) &&
            finalOpened.st_size == expectedLength && finalNamed.st_size == expectedLength
    }

    // Both publication primitives create only an absent destination in the
    // pinned directory. The final name must still point to our verified inode
    // and exact bytes after publication; an external folder writer can rename
    // a stage or destination between two path-based POSIX calls.
    static func publishExclusively(_ data: Data, folder: Int32, name input: String,
                                   afterStageCheck: (() -> Void)? = nil,
                                   afterPublication: (() -> Void)? = nil,
                                   beforePublish: () throws -> Void) throws -> Bool {
        let name = try filename(input)
        let stage = ".ledgerpdf-note-" + UUID().uuidString
        let fd = openat(folder, stage, O_RDWR | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw NotePublishError.cannotWrite }
        func isPinnedStage() -> Bool {
            var original = stat(), named = stat()
            return fstat(fd, &original) == 0 && fstatat(folder, stage, &named, AT_SYMLINK_NOFOLLOW) == 0 &&
                original.st_dev == named.st_dev && original.st_ino == named.st_ino
        }
        let expected = SHA256.hash(data: data)
        var publicationAttempted = false
        var linked = false
        var failure: Error?
        do {
            try data.withUnsafeBytes { bytes in
                guard let start = bytes.baseAddress else { throw NotePublishError.cannotWrite }
                var offset = 0
                while offset < bytes.count {
                    let written = Darwin.write(fd, start.advanced(by: offset), bytes.count - offset)
                    if written < 0 && errno == EINTR { continue }
                    guard written > 0 else { throw NotePublishError.cannotWrite }
                    offset += written
                }
            }
            guard fsync(fd) == 0 else { throw NotePublishError.cannotWrite }
            let staged = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
            try staged.seek(toOffset: 0)
            var writtenHash = SHA256()
            while let chunk = try staged.read(upToCount: 64 * 1024), !chunk.isEmpty {
                writtenHash.update(data: chunk)
            }
            guard writtenHash.finalize() == expected else { throw NotePublishError.cannotWrite }
            try beforePublish()
            guard isPinnedStage() else { throw NotePublishError.cannotWrite }
            afterStageCheck?() // Synthetic test seam for a concurrent folder rename.
            if linkat(folder, stage, folder, name, 0) == 0 {
                publicationAttempted = true
                linked = true
            } else {
                let linkError = errno
                if linkError == EEXIST { throw NotePublishError.outputExists }
                guard [EPERM, EACCES, ENOTSUP, ENOSYS].contains(linkError) else {
                    throw NotePublishError.cannotWrite
                }
                guard renameatx_np(folder, stage, folder, name, UInt32(RENAME_EXCL)) == 0 else {
                    if errno == EEXIST { throw NotePublishError.outputExists }
                    throw NotePublishError.cannotWrite
                }
                publicationAttempted = true
            }
            afterPublication?() // Synthetic test seam for destination replacement.
            guard verifiedName(name, folder: folder, stageFD: fd,
                               expected: expected, expectedLength: data.count) else {
                throw NotePublishError.publishedUnverified(name: name, stage: nil)
            }
        } catch {
            failure = publicationAttempted
                ? NotePublishError.publishedUnverified(name: name, stage: nil) : error
        }

        // A replaced stage path belongs to someone else. Never unlink it.
        var stageWarning = false
        if linked || failure != nil {
            if isPinnedStage() {
                stageWarning = unlinkat(folder, stage, 0) != 0
            } else if linked || !publicationAttempted {
                stageWarning = true
            }
        }
        _ = fsync(folder)
        if publicationAttempted && !verifiedName(name, folder: folder, stageFD: fd,
                                                  expected: expected, expectedLength: data.count) {
            failure = NotePublishError.publishedUnverified(name: name,
                                                            stage: stageWarning ? stage : nil)
        } else if publicationAttempted && stageWarning && failure != nil {
            failure = NotePublishError.publishedUnverified(name: name, stage: stage)
        } else if failure != nil && stageWarning {
            failure = NotePublishError.cleanupFailed(stage: stage)
        }
        close(fd)
        if let failure { throw failure }
        return stageWarning
    }
}
