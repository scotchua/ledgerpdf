import CryptoKit
import Darwin
import Foundation

@main
struct NotePublisherVerifier {
    static func main() throws {
        let files = FileManager.default
        let folder = files.temporaryDirectory.appendingPathComponent("ledgerpdf-note-publish-" + UUID().uuidString)
        try files.createDirectory(at: folder, withIntermediateDirectories: false)
        defer { try? files.removeItem(at: folder) }
        let source = folder.appendingPathComponent("original.pdf")
        let old = Data("%PDF-1.4 synthetic source".utf8), new = old + Data("\n% verified new revision".utf8)
        try old.write(to: source)
        let sha = SHA256.hash(data: old).map { String(format: "%02x", $0) }.joined()
        func publish(_ name: String) throws -> NotePublishedCopy {
            try NoteFilePublisher.publish(new, source: source, expectedSourceSHA256: sha,
                                          directory: folder, filename: name)
        }
        let done = try publish("Quarterly review.pdf")
        let published = try Data(contentsOf: done.url)
        precondition(published == new && !done.cleanupWarning)
        for blocked in ["Quarterly review.pdf", "original.pdf", "../outside.pdf", ".hidden.pdf", ""] {
            do { _ = try publish(blocked); fatalError("Unexpected publication of " + blocked) }
            catch is NotePublishError {}
        }
        let original = try Data(contentsOf: source)
        precondition(original == old)
        let occupied = folder.appendingPathComponent("symlink.pdf")
        try files.createSymbolicLink(at: occupied, withDestinationURL: source)
        do { _ = try publish("symlink.pdf"); fatalError("Symlink destination overwritten") }
        catch NotePublishError.outputExists {}
        try (old + Data("changed".utf8)).write(to: source)
        do { _ = try publish("stale.pdf"); fatalError("Stale source accepted") }
        catch NotePublishError.sourceChanged {}
        let fd = open(folder.path, O_RDONLY | O_DIRECTORY)
        precondition(fd >= 0)
        defer { close(fd) }
        let raced = folder.appendingPathComponent("raced.pdf")
        do {
            _ = try NoteFilePublisher.publishExclusively(new, folder: fd, name: "raced.pdf") {
                try old.write(to: raced)
            }
            fatalError("Concurrent destination overwritten")
        } catch NotePublishError.outputExists {}
        let concurrent = try Data(contentsOf: raced)
        let leftovers = try files.contentsOfDirectory(atPath: folder.path)
        precondition(concurrent == old && !leftovers.contains(where: { $0.hasPrefix(".ledgerpdf-note-") }))

        func branch(_ name: String) throws -> (URL, Int32) {
            let place = folder.appendingPathComponent(name)
            try files.createDirectory(at: place, withIntermediateDirectories: false)
            let descriptor = open(place.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
            precondition(descriptor >= 0)
            return (place, descriptor)
        }
        func stageName(in place: URL) -> String {
            let entries = try! files.contentsOfDirectory(atPath: place.path)
                .filter { $0.hasPrefix(".ledgerpdf-note-") }
            precondition(entries.count == 1)
            return entries[0]
        }

        // A path-based hard link can race with a same-folder rename. It must
        // report an unverified publication, not success, and never unlink the
        // foreign object that replaced our random stage name.
        let (swappedFolder, swappedFD) = try branch("swapped-stage")
        defer { close(swappedFD) }
        var foreignStage = ""
        do {
            _ = try NoteFilePublisher.publishExclusively(new, folder: swappedFD,
                                                         name: "swapped.pdf", afterStageCheck: {
                let name = stageName(in: swappedFolder)
                foreignStage = name
                try! files.moveItem(at: swappedFolder.appendingPathComponent(name),
                                    to: swappedFolder.appendingPathComponent("original-stage"))
                try! Data("foreign stage".utf8).write(to: swappedFolder.appendingPathComponent(name))
            }) {}
            fatalError("Replaced stage was reported as a verified PDF")
        } catch NotePublishError.publishedUnverified(let name, let stage) {
            precondition(name == "swapped.pdf" && stage == foreignStage)
        }
        precondition((try! Data(contentsOf: swappedFolder.appendingPathComponent("swapped.pdf"))) ==
            Data("foreign stage".utf8))
        precondition((try! Data(contentsOf: swappedFolder.appendingPathComponent(foreignStage))) ==
            Data("foreign stage".utf8))
        precondition((try! Data(contentsOf: swappedFolder.appendingPathComponent("original-stage"))) == new)

        let (changedFolder, changedFD) = try branch("swapped-final")
        defer { close(changedFD) }
        do {
            _ = try NoteFilePublisher.publishExclusively(new, folder: changedFD,
                                                         name: "changed.pdf", afterPublication: {
                try! files.moveItem(at: changedFolder.appendingPathComponent("changed.pdf"),
                                    to: changedFolder.appendingPathComponent("correct-but-moved.pdf"))
                try! Data("foreign final".utf8).write(to: changedFolder.appendingPathComponent("changed.pdf"))
            }) {}
            fatalError("Replaced destination was reported as verified")
        } catch NotePublishError.publishedUnverified(let name, _) {
            precondition(name == "changed.pdf")
        }
        precondition((try! Data(contentsOf: changedFolder.appendingPathComponent("changed.pdf"))) ==
            Data("foreign final".utf8))
        precondition((try! Data(contentsOf: changedFolder.appendingPathComponent("correct-but-moved.pdf"))) == new)
        precondition((try! files.contentsOfDirectory(atPath: changedFolder.path))
            .allSatisfy { !$0.hasPrefix(".ledgerpdf-note-") })

        // Failed stage cleanup is a distinct, user-visible error. On a
        // successful publication the final PDF remains verified and receives
        // a warning about the residual temporary file instead.
        let (cleanupFolder, cleanupFD) = try branch("cleanup-failure")
        defer { close(cleanupFD) }
        defer { _ = chmod(cleanupFolder.path, 0o700) }
        do {
            _ = try NoteFilePublisher.publishExclusively(new, folder: cleanupFD,
                                                         name: "not-created.pdf") {
                precondition(chmod(cleanupFolder.path, 0o500) == 0)
                throw NotePublishError.sourceChanged
            }
            fatalError("Failure with residual note bytes was not reported")
        } catch NotePublishError.cleanupFailed(let stage) {
            precondition(stage.hasPrefix(".ledgerpdf-note-"))
        }
        precondition(chmod(cleanupFolder.path, 0o700) == 0)
        precondition((try! files.contentsOfDirectory(atPath: cleanupFolder.path))
            .contains { $0.hasPrefix(".ledgerpdf-note-") })
        precondition(!files.fileExists(atPath: cleanupFolder.appendingPathComponent("not-created.pdf").path))

        let (warnFolder, warnFD) = try branch("published-warning")
        defer { close(warnFD) }
        defer { _ = chmod(warnFolder.path, 0o700) }
        let verified = try NoteFilePublisher.publishExclusively(new, folder: warnFD,
                                                               name: "verified.pdf", afterPublication: {
            precondition(chmod(warnFolder.path, 0o500) == 0)
        }) {}
        precondition(verified)
        precondition(chmod(warnFolder.path, 0o700) == 0)
        precondition((try! Data(contentsOf: warnFolder.appendingPathComponent("verified.pdf"))) == new)
        precondition((try! files.contentsOfDirectory(atPath: warnFolder.path))
            .contains { $0.hasPrefix(".ledgerpdf-note-") })
        print("PASS coordinated source/hash, exclusive publish, final identity, swapped paths and cleanup receipts")
    }
}
