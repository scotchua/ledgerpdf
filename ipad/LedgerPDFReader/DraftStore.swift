import CryptoKit
import Darwin
import Foundation

struct DraftTicket: Equatable, Identifiable, Sendable {
    let id: UUID
    let revision: UUID
    let created: Date
    let expires: Date
}

final class DraftStore: @unchecked Sendable {
    enum StoreError: LocalizedError {
        case unavailable, invalidDraft, stale, expired, clockChanged, saveUnconfirmed

        var errorDescription: String? {
            switch self {
            case .unavailable: return "Protected drafts are unavailable. Try again when the device is unlocked."
            case .invalidDraft: return "This draft could not be verified."
            case .stale: return "This draft has changed or is no longer available. Reopen Drafts to refresh the list."
            case .expired: return "This draft expired."
            case .clockChanged: return "The device clock is earlier than this draft. Check the date and time."
            case .saveUnconfirmed: return "The draft may have been saved. Reopen Drafts to check before saving again."
            }
        }
    }

    enum Boundary: String, CaseIterable {
        case beforeDirectoryPreparation, afterDirectoryCreate, afterDirectoryPreparation
        case beforeStageCreate, afterStageCreate, afterStageProtection
        case beforePayloadWrite, afterHeaderWrite, afterPayloadWrite
        case beforeStageSync, afterStageSync, beforeRename, afterRename
        case beforeDirectorySync, afterDirectorySync
    }

    static let shared = DraftStore(
        directory: FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("LedgerPDFDrafts", isDirectory: true),
        now: Date.init, fault: { _ in }, createSupportDirectory: true
    )
    private static let lock = NSLock()
    private static let lifetime: TimeInterval = 86_400
    private static let maximumPayload = 4 * 1024 * 1024
    private static let maximumHeader = 2_048
    private static let magic = Data("LPDFDRFT".utf8)
    private static let checksumLength = 32

    private let directory: URL
    private let now: () -> Date
    private let fault: (Boundary) throws -> Void
    private let createSupportDirectory: Bool

    convenience init(directory: URL, now: @escaping () -> Date, fault: @escaping (Boundary) throws -> Void) {
        self.init(directory: directory, now: now, fault: fault, createSupportDirectory: false)
    }

    private init(directory: URL, now: @escaping () -> Date, fault: @escaping (Boundary) throws -> Void,
                 createSupportDirectory: Bool) {
        // Apple spells the sandbox path through the system /var alias on some devices.
        let path = directory.path
        if createSupportDirectory && path.hasPrefix("/var/") {
            self.directory = URL(fileURLWithPath: "/private" + path, isDirectory: true)
        } else {
            self.directory = directory
        }
        self.now = now
        self.fault = fault
        self.createSupportDirectory = createSupportDirectory
    }

    func list(digest: String) throws -> [DraftTicket] {
        try serialized {
            try Self.validateDigest(digest)
            return try scan(digest: digest).tickets.sorted {
                if $0.created != $1.created { return $0.created > $1.created }
                return $0.id.uuidString < $1.id.uuidString
            }
        }
    }

    func save(_ data: Data, digest: String, replacing: DraftTicket?) throws -> DraftTicket {
        let ticket = try serialized {
            try Self.validateDigest(digest)
            guard Self.validPayloadLength(data.count) else { throw StoreError.invalidDraft }
            var prior: Candidate?
            if let replacing {
                guard let folder = try openStore(create: false) else { throw StoreError.stale }
                defer { close(folder.fd) }
                let candidate = try matching(replacing, digest: digest, folder: folder)
                _ = try payload(candidate, folder: folder)
                prior = candidate
            }
            let created = replacing?.created ?? now()
            try checkTime(created: created)
            let ticket = DraftTicket(id: replacing?.id ?? UUID(), revision: UUID(), created: created,
                                     expires: created.addingTimeInterval(Self.lifetime))
            let header = Header(version: 2, id: ticket.id, revision: ticket.revision, digest: digest,
                                created: created.timeIntervalSinceReferenceDate,
                                payloadLength: data.count, payloadChecksum: Self.checksum(data))
            try publish(data, header: header, prior: prior)
            return ticket
        }
        Self.notifyDeadlineChange()
        return ticket
    }

    func load(_ ticket: DraftTicket, digest: String) throws -> Data {
        try serialized {
            try Self.validateDigest(digest)
            guard let folder = try openStore(create: false) else { throw StoreError.stale }
            defer { close(folder.fd) }
            let candidate = try matching(ticket, digest: digest, folder: folder)
            let data = try payload(candidate, folder: folder)
            try checkTime(created: ticket.created)
            if candidate.header.version == 1 {
                let migrated = Header(version: 2, id: ticket.id, revision: ticket.revision, digest: digest,
                                      created: candidate.header.created, payloadLength: data.count,
                                      payloadChecksum: candidate.header.payloadChecksum)
                try publish(data, header: migrated, prior: candidate)
            }
            // A read or a migration can run across the deadline.
            try checkTime(created: ticket.created)
            return data
        }
    }

    func discard(_ ticket: DraftTicket, digest: String) throws {
        try serialized {
            try Self.validateDigest(digest)
            guard let folder = try openStore(create: false) else { throw StoreError.stale }
            defer { close(folder.fd) }
            let candidate = try matching(ticket, digest: digest, folder: folder)
            try remove(candidate.name, identity: candidate.identity, folder: folder)
            try syncFolder(folder)
        }
    }

    func purgeExpired() throws {
        try serialized { _ = try scan(digest: nil) }
    }

    func nextExpiration() throws -> Date? {
        try serialized { try scan(digest: nil).nextExpiration }
    }

    private struct Header: Codable {
        let version: Int
        let id: UUID
        let revision: UUID?
        let digest: String
        let created: TimeInterval
        let payloadLength: Int
        let payloadChecksum: Data

        var ticket: DraftTicket {
            let date = Date(timeIntervalSinceReferenceDate: created)
            return DraftTicket(id: id, revision: revision ?? id, created: date,
                               expires: date.addingTimeInterval(DraftStore.lifetime))
        }
    }

    private struct Folder {
        let fd: Int32
        let url: URL
    }

    private struct Candidate {
        let name: String
        let identity: stat
        let header: Header
        let payloadOffset: Int
    }

    private struct Scan {
        var tickets: [DraftTicket] = []
        var nextExpiration: Date?

        mutating func consider(_ deadline: Date) {
            nextExpiration = min(nextExpiration ?? deadline, deadline)
        }
    }

    private enum RecordError: Error { case missing, damaged, unsupported }

    private static func notifyDeadlineChange() {
        DispatchQueue.main.async {
            NotificationCenter.default.post(name: .init("LedgerPDFDraftDeadlinesChanged"), object: nil)
        }
    }

    private func serialized<T>(_ action: () throws -> T) throws -> T {
        Self.lock.lock()
        defer { Self.lock.unlock() }
        do {
            return try action()
        } catch let error as StoreError {
            throw error
        } catch is RecordError {
            throw StoreError.invalidDraft
        } catch {
            // Platform errors can contain absolute paths and must not leave the store.
            throw StoreError.unavailable
        }
    }

    private static func validateDigest(_ digest: String) throws {
        guard digest.utf8.count == 64,
              digest.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }) else {
            throw StoreError.invalidDraft
        }
    }

    private static func validPayloadLength(_ count: Int) -> Bool {
        (1...maximumPayload).contains(count)
    }

    private static func checksum(_ bytes: Data) -> Data {
        Data(SHA256.hash(data: bytes))
    }

    private func checkTime(created: Date) throws {
        let current = now()
        guard abs(created.timeIntervalSinceReferenceDate) < 300_000_000_000, current.timeIntervalSinceReferenceDate.isFinite,
              created.addingTimeInterval(Self.lifetime) > created, current >= created else {
            throw StoreError.clockChanged
        }
        guard current < created.addingTimeInterval(Self.lifetime) else { throw StoreError.expired }
    }

    private static func draftName(_ id: UUID) -> String { id.uuidString + ".draft" }

    private static func ownedID(_ name: String, prefix: String = "", suffix: String = "") -> UUID? {
        guard name.hasPrefix(prefix), name.hasSuffix(suffix),
              name.utf8.count == prefix.utf8.count + 36 + suffix.utf8.count else { return nil }
        let text = String(name.dropFirst(prefix.count).dropLast(suffix.count))
        guard let id = UUID(uuidString: text), id.uuidString == text else { return nil }
        return id
    }

    private func matching(_ ticket: DraftTicket, digest: String, folder: Folder) throws -> Candidate {
        let entry: Candidate
        do {
            entry = try candidate(Self.draftName(ticket.id), id: ticket.id, folder: folder)
        } catch RecordError.missing {
            throw StoreError.stale
        }
        guard entry.header.ticket == ticket, entry.header.digest == digest else { throw StoreError.stale }
        do {
            try checkTime(created: ticket.created)
        } catch StoreError.expired {
            try remove(entry.name, identity: entry.identity, folder: folder)
            try syncFolder(folder)
            throw StoreError.expired
        }
        return entry
    }

    private func scan(digest: String?) throws -> Scan {
        var scan = Scan()
        guard let folder = try openStore(create: false) else { return scan }
        defer { close(folder.fd) }
        let current = now()
        guard current.timeIntervalSinceReferenceDate.isFinite else { throw StoreError.clockChanged }
        var removed = false
        var failed = false
        for name in try names(in: folder) {
            do {
                if Self.ownedID(name, prefix: ".stage-") != nil {
                    // The process-wide lock means no live transaction owns a staging name here.
                    do {
                        let info = try fileInfo(name, folder: folder)
                        try remove(name, identity: info, folder: folder)
                        removed = true
                    } catch RecordError.missing, RecordError.damaged {
                        continue
                    }
                    continue
                }
                guard let id = Self.ownedID(name, suffix: ".draft") else { continue }
                do {
                    let entry = try candidate(name, id: id, folder: folder)
                    let ticket = entry.header.ticket
                    if current >= ticket.expires {
                        try remove(name, identity: entry.identity, folder: folder)
                        removed = true
                    } else {
                        scan.consider(ticket.expires)
                        if current >= ticket.created && entry.header.digest == digest { scan.tickets.append(ticket) }
                    }
                } catch RecordError.damaged, RecordError.unsupported {
                    // A successfully committed inode carries the original creation as its mtime,
                    // even after replacement. Use the earlier inode date when the header is lost.
                    let info: stat
                    do {
                        info = try fileInfo(name, folder: folder)
                    } catch RecordError.missing, RecordError.damaged {
                        continue
                    }
                    let deadline = fallbackExpiry(info)
                    if current >= deadline {
                        try remove(name, identity: info, folder: folder)
                        removed = true
                    } else {
                        scan.consider(deadline)
                    }
                } catch RecordError.missing {
                    continue
                }
            } catch {
                failed = true
            }
        }
        if removed { try syncFolder(folder) }
        if failed { throw StoreError.unavailable }
        return scan
    }

    private func fallbackExpiry(_ info: stat) -> Date {
        let modified = Double(info.st_mtimespec.tv_sec) + Double(info.st_mtimespec.tv_nsec) / 1_000_000_000
        let born = Double(info.st_birthtimespec.tv_sec) + Double(info.st_birthtimespec.tv_nsec) / 1_000_000_000
        let earliest = born > 0 ? min(born, modified) : modified
        return Date(timeIntervalSince1970: earliest).addingTimeInterval(Self.lifetime)
    }

    private func candidate(_ name: String, id: UUID, folder: Folder) throws -> Candidate {
        let info = try fileInfo(name, folder: folder)
        let fd = try openRecord(name, info: info, folder: folder)
        defer { close(fd) }
        let prefix = try readExactly(Self.magic.count + 4, from: fd)
        guard prefix.starts(with: Self.magic) else { throw RecordError.damaged }
        let length = prefix.dropFirst(Self.magic.count).reduce(0) { ($0 << 8) | Int($1) }
        guard (1...Self.maximumHeader).contains(length) else { throw RecordError.damaged }
        let metadata = try readExactly(length, from: fd)
        let verified = try readExactly(Self.checksumLength, from: fd)
        guard Self.checksum(metadata) == verified,
              let header = try? PropertyListDecoder().decode(Header.self, from: metadata) else {
            throw RecordError.damaged
        }
        guard header.version == 1 || header.version == 2 else { throw RecordError.unsupported }
        guard header.id == id, (header.version == 1) == (header.revision == nil),
              header.created.isFinite, abs(header.created) < 300_000_000_000,
              Self.validPayloadLength(header.payloadLength), header.payloadChecksum.count == Self.checksumLength,
              (try? Self.validateDigest(header.digest)) != nil else { throw RecordError.damaged }
        return Candidate(name: name, identity: info, header: header,
                         payloadOffset: prefix.count + length + Self.checksumLength)
    }

    private func payload(_ candidate: Candidate, folder: Folder) throws -> Data {
        let size = candidate.payloadOffset + candidate.header.payloadLength
        guard candidate.identity.st_size == size else { throw RecordError.damaged }
        let fd = try openRecord(candidate.name, info: candidate.identity, folder: folder)
        defer { close(fd) }
        guard lseek(fd, off_t(candidate.payloadOffset), SEEK_SET) == candidate.payloadOffset else {
            throw StoreError.unavailable
        }
        let data = try readExactly(candidate.header.payloadLength, from: fd)
        guard Self.checksum(data) == candidate.header.payloadChecksum else { throw RecordError.damaged }
        try checkName(candidate.name, matches: candidate.identity, folder: folder)
        return data
    }

    private func publish(_ data: Data, header: Header, prior: Candidate?) throws {
        let encoder = PropertyListEncoder()
        encoder.outputFormat = .binary
        let metadata = try encoder.encode(header)
        guard metadata.count <= Self.maximumHeader else { throw StoreError.invalidDraft }
        var metadataLength = UInt32(metadata.count).bigEndian
        var envelope = Self.magic
        withUnsafeBytes(of: &metadataLength) { envelope.append(contentsOf: $0) }
        envelope.append(metadata)
        envelope.append(Self.checksum(metadata))

        try fault(.beforeDirectoryPreparation)
        guard let folder = try openStore(create: true) else { throw StoreError.unavailable }
        defer { close(folder.fd) }
        try fault(.afterDirectoryPreparation)
        let name = Self.draftName(header.id)
        let stage = ".stage-" + UUID().uuidString
        let stageURL = folder.url.appendingPathComponent(stage)
        try fault(.beforeStageCreate)
        let fd = openat(folder.fd, stage, O_RDWR | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw StoreError.unavailable }
        defer { close(fd) }
        var staged = stat()
        guard fstat(fd, &staged) == 0, Self.privateFile(staged) else { throw StoreError.unavailable }
        var published = false
        do {
            try fault(.afterStageCreate)
            try installFlags(stageURL, fd: fd, namedIn: folder, name: stage)
            try fault(.afterStageProtection)
            try fault(.beforePayloadWrite)
            try verifyFlags(folder.url, fd: folder.fd)
            try verifyFlags(stageURL, fd: fd, namedIn: folder, name: stage)
            try writeExactly(envelope, to: fd)
            try fault(.afterHeaderWrite)
            try verifyFlags(folder.url, fd: folder.fd)
            try verifyFlags(stageURL, fd: fd, namedIn: folder, name: stage)
            try writeExactly(data, to: fd)
            try fault(.afterPayloadWrite)
            try setOriginalModificationTime(header.ticket.created, fd: fd)
            try fault(.beforeStageSync)
            try syncStrongly(fd)
            try fault(.afterStageSync)
            guard lseek(fd, 0, SEEK_SET) == 0,
                  try readExactly(envelope.count, from: fd) == envelope,
                  try Self.checksum(readExactly(data.count, from: fd)) == header.payloadChecksum else {
                throw StoreError.unavailable
            }
            try fault(.beforeRename)
            try checkTime(created: header.ticket.created)
            guard fstat(fd, &staged) == 0, Self.privateFile(staged), staged.st_size == envelope.count + data.count else {
                throw StoreError.unavailable
            }
            try checkName(stage, matches: staged, folder: folder)
            try verifyFlags(stageURL, fd: fd, namedIn: folder, name: stage)
            if let prior {
                try checkName(name, matches: prior.identity, folder: folder)
                guard renameat(folder.fd, stage, folder.fd, name) == 0 else { throw StoreError.unavailable }
            } else {
                guard renameatx_np(folder.fd, stage, folder.fd, name, UInt32(RENAME_EXCL)) == 0 else {
                    throw StoreError.unavailable
                }
            }
            published = true
            try fault(.afterRename)
            try fault(.beforeDirectorySync)
            try syncFolder(folder)
            try fault(.afterDirectorySync)
            try verifyFlags(folder.url, fd: folder.fd)
            try verifyFlags(folder.url.appendingPathComponent(name), fd: fd, namedIn: folder, name: name)
            try checkName(name, matches: staged, folder: folder, includingChangeTime: false)
        } catch {
            if published {
                Self.notifyDeadlineChange()
                throw StoreError.saveUnconfirmed
            }
            // Only remove the stage if the name still identifies our own inode.
            if let named = try? fileInfo(stage, folder: folder), Self.sameInode(staged, named) {
                try remove(stage, identity: named, folder: folder)
                try syncFolder(folder)
            }
            throw error
        }
    }

    // The v1 envelope had a stable UUID but no revision. This writes a synthetic fixture
    // through the same safe transaction used by the live store, without exposing a live v1 writer.
    #if os(macOS)
    func writeLegacyFixture(_ data: Data, digest: String) throws -> DraftTicket {
        try serialized {
            try Self.validateDigest(digest)
            guard Self.validPayloadLength(data.count) else { throw StoreError.invalidDraft }
            let header = Header(version: 1, id: UUID(), revision: nil, digest: digest,
                                created: now().timeIntervalSinceReferenceDate, payloadLength: data.count,
                                payloadChecksum: Self.checksum(data))
            try publish(data, header: header, prior: nil)
            return header.ticket
        }
    }
    #endif
    private func openStore(create: Bool) throws -> Folder? {
        let parts = directory.pathComponents
        guard directory.isFileURL, parts.first == "/", parts.count >= 2,
              !parts.contains(".."), !parts.contains(".") else { throw StoreError.unavailable }
        let anchor = createSupportDirectory
            ? directory.deletingLastPathComponent().deletingLastPathComponent().path : "/"
        let components = createSupportDirectory ? Array(parts.suffix(2)) : Array(parts.dropFirst())
        var fd = open(anchor, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else { throw StoreError.unavailable }
        defer { close(fd) }
        for (index, name) in components.enumerated() {
            let leaf = index == components.count - 1
            var next = openat(fd, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
            if next < 0 && errno == ENOENT {
                guard create else { return nil }
                guard leaf || (createSupportDirectory && index == 0 && name == "Application Support") else {
                    throw StoreError.unavailable
                }
                guard mkdirat(fd, name, 0o700) == 0 else { throw StoreError.unavailable }
                try syncStrongly(fd)
                next = openat(fd, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
            }
            guard next >= 0 else { throw StoreError.unavailable }
            close(fd)
            fd = next
        }
        let folder = Folder(fd: fd, url: directory)
        var info = stat()
        guard fstat(fd, &info) == 0, (info.st_mode & S_IFMT) == S_IFDIR,
              (info.st_mode & 0o7777) == 0o700, info.st_uid == geteuid() else {
            throw StoreError.unavailable
        }
        if create { try fault(.afterDirectoryCreate) }
        do {
            try verifyFlags(directory, fd: fd)
        } catch {
            // A process may have stopped after mkdir and before installing the flags.
            // Repair only an empty store, and only on an explicit write.
            guard try names(in: folder).isEmpty else { throw error }
            guard create else { return nil }
            try installFlags(directory, fd: fd)
            try syncFolder(folder)
        }
        let retained = dup(fd)
        guard retained >= 0 else { throw StoreError.unavailable }
        return Folder(fd: retained, url: directory)
    }

    private func names(in folder: Folder) throws -> [String] {
        let fd = openat(folder.fd, ".", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else { throw StoreError.unavailable }
        guard let stream = fdopendir(fd) else {
            close(fd)
            throw StoreError.unavailable
        }
        defer { closedir(stream) }
        var names: [String] = []
        while true {
            errno = 0
            guard let entry = readdir(stream) else {
                guard errno == 0 else { throw StoreError.unavailable }
                return names
            }
            let name = withUnsafePointer(to: &entry.pointee.d_name) {
                $0.withMemoryRebound(to: CChar.self, capacity: Int(entry.pointee.d_namlen) + 1) {
                    String(validatingUTF8: $0)
                }
            }
            if let name, name != ".", name != ".." { names.append(name) }
        }
    }

    private static func sameInode(_ lhs: stat, _ rhs: stat) -> Bool {
        lhs.st_dev == rhs.st_dev && lhs.st_ino == rhs.st_ino && (lhs.st_mode & S_IFMT) == (rhs.st_mode & S_IFMT)
    }

    private static func privateFile(_ info: stat) -> Bool {
        (info.st_mode & S_IFMT) == S_IFREG && (info.st_mode & 0o7777) == 0o600 &&
            info.st_nlink == 1 && info.st_uid == geteuid()
    }

    private func fileInfo(_ name: String, folder: Folder) throws -> stat {
        var info = stat()
        let result = fstatat(folder.fd, name, &info, AT_SYMLINK_NOFOLLOW)
        if result != 0 && errno == ENOENT { throw RecordError.missing }
        guard result == 0 else { throw StoreError.unavailable }
        guard Self.privateFile(info) else { throw RecordError.damaged }
        return info
    }

    private func checkName(_ name: String, matches info: stat, folder: Folder, includingChangeTime: Bool = true) throws {
        let named = try fileInfo(name, folder: folder)
        guard Self.sameInode(info, named), named.st_size == info.st_size,
              named.st_mtimespec.tv_sec == info.st_mtimespec.tv_sec,
              named.st_mtimespec.tv_nsec == info.st_mtimespec.tv_nsec else { throw StoreError.stale }
        if includingChangeTime {
            guard named.st_ctimespec.tv_sec == info.st_ctimespec.tv_sec,
                  named.st_ctimespec.tv_nsec == info.st_ctimespec.tv_nsec else { throw StoreError.stale }
        }
    }

    private func openRecord(_ name: String, info: stat, folder: Folder) throws -> Int32 {
        let fd = openat(folder.fd, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)
        if fd < 0 && errno == ENOENT { throw RecordError.missing }
        guard fd >= 0 else { throw StoreError.unavailable }
        do {
            try verifyFlags(folder.url.appendingPathComponent(name), fd: fd, namedIn: folder, name: name)
            try checkName(name, matches: info, folder: folder)
            return fd
        } catch {
            close(fd)
            throw error
        }
    }

    private func checkPinned(_ url: URL, fd: Int32, namedIn folder: Folder?, name: String?) throws {
        var pinned = stat()
        var atPath = stat()
        guard fstat(fd, &pinned) == 0, lstat(url.path, &atPath) == 0, Self.sameInode(pinned, atPath) else {
            throw StoreError.unavailable
        }
        if let folder, let name {
            let named = try fileInfo(name, folder: folder)
            guard Self.privateFile(pinned), Self.sameInode(pinned, named) else { throw RecordError.damaged }
        }
    }

    private func installFlags(_ url: URL, fd: Int32, namedIn folder: Folder? = nil, name: String? = nil) throws {
        try checkPinned(url, fd: fd, namedIn: folder, name: name)
        #if os(iOS)
        try FileManager.default.setAttributes([.protectionKey: FileProtectionType.complete], ofItemAtPath: url.path)
        #endif
        var resource = URL(fileURLWithPath: url.path, isDirectory: name == nil)
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try resource.setResourceValues(values)
        try verifyFlags(url, fd: fd, namedIn: folder, name: name)
    }

    private func verifyFlags(_ url: URL, fd: Int32, namedIn folder: Folder? = nil, name: String? = nil) throws {
        try checkPinned(url, fd: fd, namedIn: folder, name: name)
        #if os(iOS)
        let attribute = try FileManager.default.attributesOfItem(atPath: url.path)[.protectionKey]
        let protection = (attribute as? FileProtectionType) ?? (attribute as? String).map(FileProtectionType.init(rawValue:))
        guard protection == .complete || (protection == nil && Self.syntheticSimulator) else {
            throw RecordError.damaged
        }
        #endif
        #if os(macOS)
        // An effective exclusion from the parent isn't proof that this file
        // still has its own marker. Always inspect the pinned inode on macOS.
        guard Self.hasHostBackupExclusion(fd) else { throw RecordError.damaged }
        #else
        let resource = URL(fileURLWithPath: url.path, isDirectory: name == nil)
        let excluded = try resource.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup
        guard excluded == true else { throw RecordError.damaged }
        #endif
        try checkPinned(url, fd: fd, namedIn: folder, name: name)
    }

    #if os(iOS)
    private static var syntheticSimulator: Bool {
        #if DEBUG && targetEnvironment(simulator)
        let arguments = ProcessInfo.processInfo.arguments
        return arguments.contains("--reader-draft-gates") || arguments.contains("--reader-draft-audit")
        #else
        return false
        #endif
    }
    #endif

    #if os(macOS)
    private static func hasHostBackupExclusion(_ fd: Int32) -> Bool {
        let name = "com.apple.metadata:com_apple_backup_excludeItem"
        let count = fgetxattr(fd, name, nil, 0, 0, 0)
        guard (1...512).contains(count) else { return false }
        var data = Data(count: count)
        let actual = data.withUnsafeMutableBytes { fgetxattr(fd, name, $0.baseAddress, $0.count, 0, 0) }
        guard actual == count,
              let recipient = try? PropertyListSerialization.propertyList(from: data, format: nil) else { return false }
        return (recipient as? String) == "com.apple.backupd"
    }
    #endif

    private func remove(_ name: String, identity: stat, folder: Folder) throws {
        try checkName(name, matches: identity, folder: folder)
        guard unlinkat(folder.fd, name, 0) == 0 else { throw StoreError.unavailable }
    }

    private func syncFolder(_ folder: Folder) throws {
        try syncStrongly(folder.fd)
    }

    private func syncStrongly(_ fd: Int32) throws {
        while fcntl(fd, F_FULLFSYNC) != 0 {
            if errno == EINTR { continue }
            guard [EINVAL, ENOTSUP, ENOTTY].contains(errno) else { throw StoreError.unavailable }
            while fsync(fd) != 0 {
                guard errno == EINTR else { throw StoreError.unavailable }
            }
            return
        }
    }

    private func readExactly(_ length: Int, from fd: Int32) throws -> Data {
        var data = Data(count: length)
        try data.withUnsafeMutableBytes { buffer in
            guard let start = buffer.baseAddress else { throw StoreError.invalidDraft }
            var offset = 0
            while offset < length {
                let count = Darwin.read(fd, start.advanced(by: offset), length - offset)
                if count < 0 && errno == EINTR { continue }
                guard count >= 0 else { throw StoreError.unavailable }
                guard count != 0 else { throw RecordError.damaged }
                offset += count
            }
        }
        return data
    }

    private func writeExactly(_ data: Data, to fd: Int32) throws {
        try data.withUnsafeBytes { buffer in
            guard let start = buffer.baseAddress else { throw StoreError.invalidDraft }
            var offset = 0
            while offset < buffer.count {
                let count = Darwin.write(fd, start.advanced(by: offset), buffer.count - offset)
                if count < 0 && errno == EINTR { continue }
                guard count > 0 else { throw StoreError.unavailable }
                offset += count
            }
        }
    }

    private func setOriginalModificationTime(_ date: Date, fd: Int32) throws {
        let interval = date.timeIntervalSince1970
        let seconds = floor(interval)
        let nanos = min(999_999_999, Int((interval - seconds) * 1_000_000_000))
        var timestamps = [timespec(tv_sec: Int(seconds), tv_nsec: nanos), timespec(tv_sec: Int(seconds), tv_nsec: nanos)]
        guard futimens(fd, &timestamps) == 0 else { throw StoreError.unavailable }
    }
}
