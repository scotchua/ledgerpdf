import CryptoKit
import Darwin
import Foundation

private typealias Boundary = DraftStore.Boundary
private typealias StoreError = DraftStore.StoreError

private struct CheckFailure: Error, CustomStringConvertible {
    let description: String
}

@main
struct DraftStoreVerifier {
    private static let reference = Date(timeIntervalSince1970: 1_790_000_000)
    private static let lifetime: TimeInterval = 86_400
    private static let digest = String(repeating: "a", count: 64)
    private static let otherDigest = String(repeating: "b", count: 64)
    private static let oldBytes = Data("SYNTHETIC OLD TAPE RECORD".utf8)
    private static let newBytes = Data("SYNTHETIC NEW TAPE RECORD".utf8)
    private static let fm = FileManager.default
    private static let backupAttribute = "com.apple.metadata:com_apple_backup_excludeItem"
    private static let postCommit: Set<Boundary> = [.afterRename, .beforeDirectorySync, .afterDirectorySync]
    private static let containsPayload: Set<Boundary> = [.afterPayloadWrite, .beforeStageSync, .afterStageSync, .beforeRename]

    private enum Mode: String, CaseIterable {
        case empty, replacement, migration
    }

    static func main() {
        do {
            try verify()
        } catch {
            fputs("FAIL DraftStore \(error)\n", stderr)
            exit(1)
        }
    }

    private static func verify() throws {
        let arguments = Array(CommandLine.arguments.dropFirst())
        if arguments.first == "--interrupt" {
            try interrupt(arguments)
            return
        }
        guard arguments.count <= 1,
              let iterations = Int(arguments.first ?? "100"), (1...100).contains(iterations) else {
            throw CheckFailure(description: "usage: DraftStoreVerifier [1–100 iterations per mode and boundary]")
        }
        let parent = URL(fileURLWithPath: "/private/tmp", isDirectory: true)
        let root = parent.appendingPathComponent("LedgerPDF-DraftCheck-" + UUID().uuidString, isDirectory: true)
        try fm.createDirectory(at: root, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? fm.removeItem(at: root) }
        let checks: [(String, (URL) throws -> Void)] = [
            ("lifecycle", verifyLifecycle), ("concurrency", verifyConcurrency), ("corruption", verifyCorruption),
            ("scan denied", verifyScanDenied), ("links", verifyLinks), ("backup exclusion", verifyProtection),
            ("faults", verifyFailures),
            ("interruption", { try verifyInterruptions($0, iterations: iterations) })
        ]
        for (name, run) in checks {
            do { try run(root) } catch { throw CheckFailure(description: "\(name): \(error)") }
        }
        print("PASS DraftStore lifecycle, concurrency, corruption, no-follow, backup, fault recovery and migration")
        print("PASS \(iterations * Mode.allCases.count * Boundary.allCases.count) real SIGKILL subprocess cases (\(iterations) per mode and boundary)")
    }

    private static func store(_ url: URL, now: @escaping () -> Date = { reference },
                              fault: @escaping (Boundary) throws -> Void = { _ in }) -> DraftStore {
        DraftStore(directory: url, now: now, fault: fault)
    }

    private static func location(_ parent: URL, _ label: String) -> URL {
        parent.appendingPathComponent(label, isDirectory: true)
    }

    private static func draft(_ directory: URL, _ ticket: DraftTicket) -> URL {
        directory.appendingPathComponent(ticket.id.uuidString + ".draft")
    }

    private static func entries(_ directory: URL) throws -> [String] {
        guard fm.fileExists(atPath: directory.path) else { return [] }
        return try fm.contentsOfDirectory(atPath: directory.path)
    }

    private static func check(_ predicate: @autoclosure () throws -> Bool, _ description: String) throws {
        guard try predicate() else { throw CheckFailure(description: description) }
    }

    private static func fails(_ expected: StoreError, _ operation: () throws -> Void) throws {
        do {
            try operation()
        } catch let error as StoreError where error == expected {
            return
        } catch {
            throw CheckFailure(description: "expected \(expected), got \(error)")
        }
        throw CheckFailure(description: "unexpected success, expected \(expected)")
    }

    private static func verifyLifecycle(_ root: URL) throws {
        let directory = location(root, "lifecycle")
        var clock = reference.addingTimeInterval(0.123456789)
        let storage = store(directory, now: { clock })
        try check(try storage.list(digest: digest).isEmpty, "empty list")
        try check(try storage.nextExpiration() == nil, "empty deadline")
        try storage.purgeExpired()
        try check(!fm.fileExists(atPath: directory.path), "reads must not create a store")
        try fails(.invalidDraft) { _ = try storage.save(oldBytes, digest: "different.pdf", replacing: nil) }
        try fails(.invalidDraft) { _ = try storage.save(Data(), digest: digest, replacing: nil) }
        try fails(.invalidDraft) { _ = try storage.save(Data(repeating: 2, count: 4 * 1024 * 1024 + 1), digest: digest, replacing: nil) }
        let first = try storage.save(oldBytes, digest: digest, replacing: nil)
        try check(first.created == clock && first.expires == clock.addingTimeInterval(lifetime), "exact creation and expiry")
        clock.addTimeInterval(30)
        let second = try storage.save(newBytes, digest: digest, replacing: nil)
        let other = try storage.save(newBytes, digest: otherDigest, replacing: nil)
        try check(try storage.list(digest: digest) == [second, first], "independent same-byte drafts sorted newest first")
        try check(try storage.list(digest: otherDigest) == [other], "digest isolation")
        try fails(.stale) { _ = try storage.load(first, digest: otherDigest) }
        try fails(.stale) { _ = try storage.save(newBytes, digest: otherDigest, replacing: first) }
        try fails(.stale) { try storage.discard(first, digest: otherDigest) }
        try check(try storage.nextExpiration() == first.expires, "global earliest expiration")
        let updated = try storage.save(newBytes, digest: digest, replacing: first)
        try check(updated.id == first.id && updated.revision != first.revision, "save rotates only the revision")
        try check(updated.created == first.created && updated.expires == first.expires, "save retains original deadline")
        try check(try storage.load(updated, digest: digest) == newBytes, "replaced bytes")
        try fails(.stale) { _ = try storage.load(first, digest: digest) }
        try fails(.stale) { _ = try storage.save(oldBytes, digest: digest, replacing: first) }
        try fails(.stale) { try storage.discard(first, digest: digest) }
        clock = first.created.addingTimeInterval(-1)
        try fails(.clockChanged) { _ = try storage.load(updated, digest: digest) }
        try fails(.clockChanged) { _ = try storage.save(oldBytes, digest: digest, replacing: updated) }
        try check(try storage.list(digest: digest).isEmpty, "clock rollback suppresses future-created tickets")
        try check(try storage.nextExpiration() == updated.expires, "clock rollback preserves cleanup deadline")
        clock = first.expires.addingTimeInterval(-0.001)
        try check(try storage.load(updated, digest: digest) == newBytes, "read immediately before deadline")
        clock = first.expires
        try fails(.expired) { _ = try storage.save(oldBytes, digest: digest, replacing: updated) }
        try fails(.stale) { _ = try storage.save(oldBytes, digest: digest, replacing: updated) }
        try check(!fm.fileExists(atPath: draft(directory, updated).path), "expired replacement does not revive lineage")
        let orphan = directory.appendingPathComponent(".stage-" + UUID().uuidString)
        try oldBytes.write(to: orphan)
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: orphan.path)
        let unknown = directory.appendingPathComponent("unrelated")
        try oldBytes.write(to: unknown)
        clock = second.expires
        try storage.purgeExpired()
        try check(try entries(directory) == ["unrelated"], "global expiry and orphan purge preserve unrelated file")
        try check(try storage.nextExpiration() == nil, "no deadline after purge")
        let manual = try storage.save(oldBytes, digest: digest, replacing: nil)
        try storage.discard(manual, digest: digest)
        try fails(.stale) { _ = try storage.load(manual, digest: digest) }
        try check(try entries(directory) == ["unrelated"], "explicit discard removes the only snapshot file")
    }

    private static func verifyConcurrency(_ root: URL) throws {
        let directory = location(root, "concurrency")
        let original = try store(directory).save(oldBytes, digest: digest, replacing: nil)
        let resultLock = NSLock()
        var winners: [DraftTicket] = []
        var stale = 0
        var unexpected = 0
        DispatchQueue.concurrentPerform(iterations: 12) { _ in
            do {
                let ticket = try store(directory).save(newBytes, digest: digest, replacing: original)
                resultLock.lock()
                winners.append(ticket)
                resultLock.unlock()
            } catch StoreError.stale {
                resultLock.lock()
                stale += 1
                resultLock.unlock()
            } catch {
                resultLock.lock()
                unexpected += 1
                resultLock.unlock()
            }
        }
        try check(winners.count == 1 && stale == 11 && unexpected == 0, "lock shared across store instances")
        try check(try store(directory).list(digest: digest) == winners, "one coherent winner")
        try check(try store(directory).load(winners[0], digest: digest) == newBytes, "one winning payload")
    }

    private static func overwrite(_ url: URL, with bytes: Data, at offset: UInt64) throws {
        let handle = try FileHandle(forWritingTo: url)
        defer { try? handle.close() }
        try handle.seek(toOffset: offset)
        try handle.write(contentsOf: bytes)
    }

    private static func header(_ raw: Data) throws -> (count: Int, plist: [String: Any]) {
        let count = raw[8..<12].reduce(0) { ($0 << 8) | Int($1) }
        guard let object = try PropertyListSerialization.propertyList(from: raw[12..<(12 + count)], format: nil) as? [String: Any] else {
            throw CheckFailure(description: "could not inspect test fixture header")
        }
        return (count, object)
    }

    private static func version(_ url: URL) throws -> Int? {
        try header(Data(contentsOf: url)).plist["version"] as? Int
    }

    private static func verifyCorruption(_ root: URL) throws {
        let directory = location(root, "corruption")
        var now = reference
        let storage = store(directory, now: { now })
        let payloadCorrupt = try storage.save(oldBytes, digest: digest, replacing: nil)
        let corruptedURL = draft(directory, payloadCorrupt)
        let raw = try Data(contentsOf: corruptedURL)
        try overwrite(corruptedURL, with: Data([0]), at: UInt64(raw.count - 1))
        let damaged = try Data(contentsOf: corruptedURL)
        try fails(.invalidDraft) { _ = try storage.load(payloadCorrupt, digest: digest) }
        try fails(.invalidDraft) { _ = try storage.save(newBytes, digest: digest, replacing: payloadCorrupt) }
        try check(try Data(contentsOf: corruptedURL) == damaged, "a corrupt destination was not overwritten")
        try storage.discard(payloadCorrupt, digest: digest)

        let headerCorrupt = try storage.save(oldBytes, digest: digest, replacing: nil)
        let headerURL = draft(directory, headerCorrupt)
        try overwrite(headerURL, with: Data([0]), at: 0)
        try fm.setAttributes([.modificationDate: reference], ofItemAtPath: headerURL.path)
        let unknown = try storage.save(oldBytes, digest: digest, replacing: nil)
        let unknownURL = draft(directory, unknown)
        let unknownRaw = try Data(contentsOf: unknownURL)
        let (length, plist) = try header(unknownRaw)
        var future = plist
        future["version"] = 3
        let futureData = try PropertyListSerialization.data(fromPropertyList: future, format: .binary, options: 0)
        try check(futureData.count == length, "synthetic forward version keeps frame size")
        try overwrite(unknownURL, with: futureData + Data(SHA256.hash(data: futureData)), at: 12)
        try fm.setAttributes([.modificationDate: reference], ofItemAtPath: unknownURL.path)
        now.addTimeInterval(10)
        let healthy = try storage.save(newBytes, digest: digest, replacing: nil)
        try check(try storage.list(digest: digest) == [healthy], "bad records do not hide healthy records")
        try check(try storage.nextExpiration() == reference.addingTimeInterval(lifetime), "damaged and unknown records have a fallback deadline")
        try fails(.invalidDraft) { _ = try storage.save(newBytes, digest: digest, replacing: headerCorrupt) }
        try fails(.invalidDraft) { _ = try storage.save(newBytes, digest: digest, replacing: unknown) }
        now = reference.addingTimeInterval(lifetime)
        try storage.purgeExpired()
        try check(try entries(directory) == [draft(directory, healthy).lastPathComponent], "corrupt and unknown owned records purge at fallback deadline")
        try check(try storage.load(healthy, digest: digest) == newBytes, "healthy data survives global purge")
    }

    private static func verifyLinks(_ root: URL) throws {
        let outside = location(root, "outside")
        try fm.createDirectory(at: outside, withIntermediateDirectories: false)
        let marker = outside.appendingPathComponent("outside-marker")
        try oldBytes.write(to: marker)
        let through = location(root, "through")
        try fm.createSymbolicLink(at: through, withDestinationURL: outside)
        try fails(.unavailable) { _ = try store(through).save(newBytes, digest: digest, replacing: nil) }
        try fails(.unavailable) { _ = try store(location(through, "nested")).save(newBytes, digest: digest, replacing: nil) }
        try check(try entries(outside) == ["outside-marker"], "symlinked ancestor was not opened")
        let directory = location(root, "links")
        let storage = store(directory)
        let ticket = try storage.save(oldBytes, digest: digest, replacing: nil)
        let path = draft(directory, ticket)
        let untouched = try Data(contentsOf: marker)
        try fm.removeItem(at: path)
        try fm.createSymbolicLink(at: path, withDestinationURL: marker)
        let stage = directory.appendingPathComponent(".stage-" + UUID().uuidString)
        try fm.createSymbolicLink(at: stage, withDestinationURL: marker)
        try fails(.invalidDraft) { _ = try storage.load(ticket, digest: digest) }
        try fails(.invalidDraft) { _ = try storage.save(newBytes, digest: digest, replacing: ticket) }
        try storage.purgeExpired()
        try check(try Data(contentsOf: marker) == untouched, "symlink target remained untouched")
        try fm.removeItem(at: path)
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: marker.path)
        try check(link(marker.path, path.path) == 0, "test created a hard link")
        try fails(.invalidDraft) { _ = try storage.load(ticket, digest: digest) }
        try check(try Data(contentsOf: marker) == untouched, "hard link target remained untouched")
    }

    private static func verifyScanDenied(_ root: URL) throws {
        let directory = location(root, "scan-denied")
        let storage = store(directory)
        let healthy = try storage.save(oldBytes, digest: digest, replacing: nil)
        let denied = try storage.save(newBytes, digest: digest, replacing: nil)
        let path = draft(directory, denied).path
        func chmodACL(_ arguments: [String]) throws {
            let chmod = Process()
            chmod.executableURL = URL(fileURLWithPath: "/bin/chmod")
            chmod.arguments = arguments + [path]
            try chmod.run()
            chmod.waitUntilExit()
            try check(chmod.terminationReason == .exit && chmod.terminationStatus == 0, "test could not change ACL")
        }
        try chmodACL(["+a", "everyone deny read"])
        defer { try? chmodACL(["-N"]) }
        let fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
        let openError = errno
        if fd >= 0 { close(fd) }
        try check(fd < 0 && openError == EACCES, "kernel denied a private regular file")
        try fails(.unavailable) { _ = try storage.list(digest: digest) }
        try fails(.unavailable) { _ = try storage.nextExpiration() }
        try fails(.unavailable) { try storage.purgeExpired() }
        try chmodACL(["-N"])
        let recovered = try storage.list(digest: digest)
        try check(Set(recovered.map(\.id)) == [healthy.id, denied.id], "list recovers both records when ACL is restored")
        try check(try storage.load(healthy, digest: digest) == oldBytes, "unreadable neighbor left healthy data intact")
    }

    private static func verifyBackup(_ url: URL, mode: Int) throws {
        let attributes = try fm.attributesOfItem(atPath: url.path)
        try check(attributes[.posixPermissions] as? Int == mode, "private permissions at \(url.lastPathComponent)")
        let length = getxattr(url.path, backupAttribute, nil, 0, 0, XATTR_NOFOLLOW)
        try check(length > 0 && length <= 512, "persisted backup exclusion at \(url.lastPathComponent)")
        var marker = Data(count: length)
        let actual = marker.withUnsafeMutableBytes {
            getxattr(url.path, backupAttribute, $0.baseAddress, $0.count, 0, XATTR_NOFOLLOW)
        }
        let recipient = try PropertyListSerialization.propertyList(from: marker, format: nil) as? String
        try check(actual == length && recipient == "com.apple.backupd", "specific Time Machine exclusion marker")
    }

    private static func verifyProtection(_ root: URL) throws {
        let directory = location(root, "protection")
        var stage: URL?
        let storage = store(directory, fault: { boundary in
            switch boundary {
            case .afterDirectoryPreparation:
                try verifyBackup(directory, mode: 0o700)
            case .afterStageCreate:
                guard let name = try entries(directory).first(where: { $0.hasPrefix(".stage-") }) else {
                    throw CheckFailure(description: "missing empty staging inode")
                }
                let url = directory.appendingPathComponent(name)
                stage = url
                try check(try Data(contentsOf: url).isEmpty, "no bytes before flags")
            case .afterStageProtection, .beforePayloadWrite:
                guard let stage else { throw CheckFailure(description: "lost staging inode") }
                try verifyBackup(stage, mode: 0o600)
                try check(try Data(contentsOf: stage).isEmpty, "verified protection precedes all bytes")
            case .afterHeaderWrite:
                guard let stage else { throw CheckFailure(description: "lost staged header") }
                try verifyBackup(stage, mode: 0o600)
                try check(try Data(contentsOf: stage).range(of: oldBytes) == nil, "header contains no payload bytes")
            case .afterPayloadWrite:
                guard let stage else { throw CheckFailure(description: "lost staging payload") }
                try verifyBackup(stage, mode: 0o600)
                try check(try Data(contentsOf: stage).suffix(oldBytes.count) == oldBytes, "protected staging payload")
            default:
                break
            }
        })
        let ticket = try storage.save(oldBytes, digest: digest, replacing: nil)
        try verifyBackup(draft(directory, ticket), mode: 0o600)
        try check(try entries(directory) == [draft(directory, ticket).lastPathComponent], "rename left only protected destination")
        let revoked = location(root, "backup-revoked")
        let revokedStore = store(revoked)
        let saved = try revokedStore.save(oldBytes, digest: digest, replacing: nil)
        try check(removexattr(draft(revoked, saved).path, backupAttribute, XATTR_NOFOLLOW) == 0, "revoked explicit backup flag")
        try fails(.invalidDraft) { _ = try revokedStore.load(saved, digest: digest) }
        try fails(.invalidDraft) { _ = try revokedStore.save(newBytes, digest: digest, replacing: saved) }

        let stageRevoked = location(root, "stage-revoked")
        var wrotePayloadAfterRevocation = false
        let stageRevokedStore = store(stageRevoked, fault: { boundary in
            if boundary == .afterHeaderWrite {
                guard let stageName = try entries(stageRevoked).first(where: { $0.hasPrefix(".stage-") }) else {
                    throw CheckFailure(description: "missing stage for protection revocation")
                }
                let path = stageRevoked.appendingPathComponent(stageName).path
                try check(removexattr(path, backupAttribute, XATTR_NOFOLLOW) == 0, "revoked staging backup flag")
            }
            if boundary == .afterPayloadWrite { wrotePayloadAfterRevocation = true }
        })
        try fails(.invalidDraft) { _ = try stageRevokedStore.save(oldBytes, digest: digest, replacing: nil) }
        try check(!wrotePayloadAfterRevocation && (try entries(stageRevoked).isEmpty), "revoked stage was cleaned before writing payload")
    }

    private static func verifyFailures(_ root: URL) throws {
        for boundary in [Boundary.beforePayloadWrite, .afterHeaderWrite, .beforeStageSync, .beforeRename, .afterRename] {
            let directory = location(root, "enospc-" + boundary.rawValue)
            let off = store(directory)
            let original = try off.save(oldBytes, digest: digest, replacing: nil)
            let faulty = store(directory, fault: {
                if $0 == boundary { throw POSIXError(.ENOSPC) }
            })
            let published = postCommit.contains(boundary)
            try fails(published ? .saveUnconfirmed : .unavailable) {
                _ = try faulty.save(newBytes, digest: digest, replacing: original)
            }
            let candidates = try off.list(digest: digest)
            try check(candidates.count == 1, "ENOSPC preserved exactly one draft")
            let current = candidates[0]
            try check(try off.load(current, digest: digest) == (published ? newBytes : oldBytes), "ENOSPC coherent payload")
            try check((current == original) == !published, "ENOSPC coherent revision")
            try check(try entries(directory) == [draft(directory, current).lastPathComponent], "ENOSPC cleanup")
        }
        let directory = location(root, "cross-deadline")
        var now = reference
        let original = try store(directory, now: { now }).save(oldBytes, digest: digest, replacing: nil)
        let faulty = store(directory, now: { now }) {
            if $0 == .beforeRename { now = original.expires }
        }
        try fails(.expired) { _ = try faulty.save(newBytes, digest: digest, replacing: original) }
        try check(try entries(directory) == [draft(directory, original).lastPathComponent], "cross-deadline replacement preserved old inode pending purge")
        try faulty.purgeExpired()
        try check(try entries(directory).isEmpty, "cross-deadline expiration purges original")
    }

    private static func interrupt(_ arguments: [String]) throws {
        guard arguments.count == 4, let mode = Mode(rawValue: arguments[1]),
              let point = Boundary(rawValue: arguments[2]) else {
            throw CheckFailure(description: "invalid interruption child arguments")
        }
        let directory = URL(fileURLWithPath: arguments[3], isDirectory: true)
        var lastBoundary: Boundary?
        let faulty = store(directory, fault: { boundary in
            lastBoundary = boundary
            if boundary == point {
                kill(getpid(), SIGKILL)
                _exit(97)
            }
        })
        do {
            let original = try store(directory).list(digest: digest).first
            switch mode {
            case .empty:
                _ = try faulty.save(newBytes, digest: digest, replacing: nil)
            case .replacement:
                guard let original else { throw CheckFailure(description: "missing replacement fixture") }
                _ = try faulty.save(newBytes, digest: digest, replacing: original)
            case .migration:
                guard let original else { throw CheckFailure(description: "missing migration fixture") }
                _ = try faulty.load(original, digest: digest)
            }
        } catch {
            let reached = lastBoundary?.rawValue ?? "no boundary"
            throw CheckFailure(description: "\(mode.rawValue) targeting \(point.rawValue) failed after \(reached): \(error)")
        }
        throw CheckFailure(description: "child missed \(point.rawValue)")
    }

    private static func verifyInterruptions(_ root: URL, iterations: Int) throws {
        let directory = location(root, "interruption")
        let executable = URL(fileURLWithPath: CommandLine.arguments[0])
        for mode in Mode.allCases {
            for point in Boundary.allCases {
                for iteration in 1...iterations {
                    let storage = store(directory)
                    let original: DraftTicket?
                    switch mode {
                    case .empty: original = nil
                    case .replacement: original = try storage.save(oldBytes, digest: digest, replacing: nil)
                    case .migration: original = try storage.writeLegacyFixture(oldBytes, digest: digest)
                    }
                    let child = try runChild(executable, mode: mode, point: point, directory: directory)
                    try check(child.si_code == CLD_KILLED && child.si_status == SIGKILL,
                              "\(mode.rawValue) trial \(iteration) at \(point.rawValue) ended with wait code \(child.si_code), status \(child.si_status)")
                    let rawFiles = try entries(directory)
                    let stages = rawFiles.filter { $0.hasPrefix(".stage-") }
                    try check(stages.count <= 1, "one stage at most after interruption")
                    for stage in stages where containsPayload.contains(point) {
                        try verifyBackup(directory.appendingPathComponent(stage), mode: 0o600)
                    }
                    let committed = postCommit.contains(point)
                    let drafts = try storage.list(digest: digest)
                    if mode == .empty && !committed {
                        try check(drafts.isEmpty, "incomplete first save must stay absent")
                        if point == .afterDirectoryCreate {
                            let repaired = try storage.save(newBytes, digest: digest, replacing: nil)
                            let repairedURL = draft(directory, repaired)
                            try check(try storage.list(digest: digest) == [repaired], "repair restored an empty unprotected store")
                            try check(try storage.load(repaired, digest: digest) == newBytes, "repair preserved the new payload")
                            try verifyBackup(directory, mode: 0o700)
                            try verifyBackup(repairedURL, mode: 0o600)
                            try check(try entries(directory) == [repairedURL.lastPathComponent], "repair left only the protected snapshot")
                        }
                    } else {
                        try check(drafts.count == 1, "exactly one whole snapshot survives")
                        let ticket = drafts[0]
                        if let original {
                            try check(ticket.id == original.id && ticket.created == original.created && ticket.expires == original.expires,
                                      "interruption preserves identity and original deadline")
                        }
                        if mode == .migration {
                            try check(ticket == original, "migration preserves the ticket")
                            try check(try version(draft(directory, ticket)) == (committed ? 2 : 1), "migration is old or new format atomically")
                            try check(try storage.load(ticket, digest: digest) == oldBytes, "migration resumes without changing data")
                            try check(try version(draft(directory, ticket)) == 2, "migration retry commits current format")
                        } else {
                            try check(try storage.load(ticket, digest: digest) == (committed ? newBytes : oldBytes), "only whole old or new payload survives")
                            if let original { try check((ticket == original) == !committed, "ticket matches surviving revision") }
                        }
                        try verifyBackup(draft(directory, ticket), mode: 0o600)
                    }
                    try check(try entries(directory).allSatisfy { !$0.hasPrefix(".stage-") }, "abandoned stage was purged")
                    if fm.fileExists(atPath: directory.path) { try fm.removeItem(at: directory) }
                }
            }
        }
    }

    private static func runChild(_ executable: URL, mode: Mode, point: Boundary, directory: URL) throws -> siginfo_t {
        let arguments = [executable.path, "--interrupt", mode.rawValue, point.rawValue, directory.path]
        let strings = arguments.map { strdup($0) }
        defer { strings.forEach { free($0) } }
        try check(strings.allSatisfy { $0 != nil }, "could not allocate child arguments")
        var pid: pid_t = 0
        let error = (strings + [nil]).withUnsafeBufferPointer { terminated in
            posix_spawn(&pid, executable.path, nil, nil, terminated.baseAddress!, nil)
        }
        try check(error == 0, "could not spawn interruption child: \(error)")
        var result = siginfo_t()
        while waitid(P_PID, id_t(pid), &result, WEXITED) != 0 {
            guard errno == EINTR else { throw CheckFailure(description: "could not wait for interruption child") }
        }
        try check(result.si_pid == pid, "wait result did not identify our child")
        return result
    }
}
