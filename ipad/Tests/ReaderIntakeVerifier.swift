import CryptoKit
import Foundation

private struct VerificationFailure: LocalizedError {
    let message: String

    var errorDescription: String? { message }
}

private struct SourceFingerprint: Equatable {
    let byteCount: Int
    let sha256: String

    init(_ url: URL) throws {
        let attributes = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
        try require(attributes.isRegularFile == true && attributes.isSymbolicLink == false,
                    "Expected a regular synthetic source at \(url.path)")

        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }

        var count = 0
        var digest = SHA256()
        while let chunk = try handle.read(upToCount: 1_048_576), !chunk.isEmpty {
            count += chunk.count
            digest.update(data: chunk)
        }
        byteCount = count
        sha256 = digest.finalize().map { String(format: "%02x", $0) }.joined()
    }
}

private func require(_ condition: Bool, _ message: String) throws {
    if !condition {
        throw VerificationFailure(message: message)
    }
}

@main
struct ReaderIntakeVerifier {
    static func main() throws {
        try require(CommandLine.arguments.count == 2, "Pass the synthetic intake fixture directory")
        let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let missing = directory.appendingPathComponent("Missing.pdf")
        let locked = directory.appendingPathComponent("Locked.pdf")
        let boundary = directory.appendingPathComponent("Boundary.pdf")
        let oversize = directory.appendingPathComponent("Oversize.pdf")
        let limitBytes = 134_217_728

        try requireMissing(missing)
        let lockedBefore = try SourceFingerprint(locked)
        let boundaryBefore = try SourceFingerprint(boundary)
        let oversizeBefore = try SourceFingerprint(oversize)
        try require(boundaryBefore.byteCount == limitBytes, "Boundary.pdf must be exactly 128 MiB")
        try require(oversizeBefore.byteCount == limitBytes + 1,
                    "Oversize.pdf must be exactly 128 MiB plus one byte")

        let missingResult = Result { try LocalPDF.open(url: missing) }
        let lockedResult = Result { try LocalPDF.open(url: locked) }
        let boundaryResult = Result { try LocalPDF.open(url: boundary) }
            .map { (pageCount: $0.pageCount, sha256: $0.sourceSHA256) }
        let oversizeResult = Result { try LocalPDF.open(url: oversize) }

        try requireMissing(missing)
        for (url, before) in [(locked, lockedBefore), (boundary, boundaryBefore), (oversize, oversizeBefore)] {
            let after = try SourceFingerprint(url)
            try require(after == before, "\(url.lastPathComponent) changed during intake")
            print("Unchanged \(url.lastPathComponent) (\(after.byteCount) bytes, SHA-256 \(after.sha256))")
        }

        try requireRefusal(missingResult, for: missing, expected: .missingFile)
        try requireRefusal(lockedResult, for: locked, expected: .encryptedPDF)
        try requireRefusal(oversizeResult, for: oversize, expected: .fileTooLarge)

        switch boundaryResult {
        case .success(let snapshot):
            try require(snapshot.pageCount == 1, "Boundary.pdf must open with one physical page")
            try require(snapshot.sha256 == boundaryBefore.sha256,
                        "Boundary.pdf snapshot digest differs from the input bytes")
        case .failure(let error):
            throw VerificationFailure(message: "Boundary.pdf must open at exactly 128 MiB: \(error)")
        }
        print("PASS: missing, encrypted and oversize refusals, exact-limit open, and immutable inputs")
    }

    private static func requireMissing(_ url: URL) throws {
        let manager = FileManager.default
        let path = url.path
        try require(!manager.fileExists(atPath: path)
                    && (try? manager.destinationOfSymbolicLink(atPath: path)) == nil,
                    "\(url.lastPathComponent) must be absent")
    }

    private static func requireRefusal(
        _ result: Result<LocalPDF, Error>,
        for url: URL,
        expected: LocalPDFError
    ) throws {
        let name = url.lastPathComponent
        guard case .failure(let failure) = result else {
            throw VerificationFailure(message: "\(name) opened; expected \(expected)")
        }
        guard let actual = failure as? LocalPDFError else {
            throw VerificationFailure(message: "\(name) returned \(failure); expected \(expected)")
        }
        switch (expected, actual) {
        case (.missingFile, .missingFile), (.encryptedPDF, .encryptedPDF), (.fileTooLarge, .fileTooLarge):
            print("PASS \(name): \(actual)")
        default:
            throw VerificationFailure(message: "\(name) returned \(actual); expected \(expected)")
        }
    }
}
