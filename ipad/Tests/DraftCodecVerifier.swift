import Foundation
import CoreGraphics
import PDFKit

/// Standalone host verification against the frozen Stage 3 source fixtures.
@main
@MainActor
enum DraftCodecVerifier {
    static func main() throws {
        precondition(CommandLine.arguments.count == 2, "Pass the frozen source fixture directory")
        let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let evidenceURL = directory.appendingPathComponent("Evidence.pdf")
        let original = try LocalPDF.open(url: evidenceURL)
        let reopened = try LocalPDF.open(url: evidenceURL)
        check(original.sourceSHA256 == reopened.sourceSHA256 && original.tapeSessionID != reopened.tapeSessionID,
              "Identical bytes must open a separate session")
        let originalTarget = original.currentTarget
        let reopenedTarget = reopened.currentTarget

        let exact = try verifyAmounts(original: original, reopened: reopened)
        try verifyRejections(exact, in: reopened)
        let linked = try verifyLinks(original: original, reopened: reopened, evidenceURL: evidenceURL)
        try verifyDocumentBinding(linked, original: original, evidenceURL: evidenceURL, directory: directory)
        check(original.currentTarget == originalTarget && reopened.currentTarget == reopenedTarget &&
              !original.canGoBack && !reopened.canGoBack, "Codec moved the reader")
        print("DraftCodecVerifier passed: exact cents, pending state, 20 undo steps, malformed drafts, immutable document binding, and source evidence on all four rotations")
    }

    private static func verifyAmounts(original: LocalPDF, reopened: LocalPDF) throws -> Data {
        let empty = try reopened.restoredTape(from: original.draftData(for: CalculatorTape()))
        check(empty.calculated == nil && empty.stated == nil && empty.difference == nil && !empty.canUndo,
              "An empty tape must stay unknown")

        var tape = CalculatorTape()
        tape.begin(.stated)
        let blankTarget = try reopened.restoredTape(from: original.draftData(for: tape))
        check(blankTarget.editing && blankTarget.target == .stated && blankTarget.input.isEmpty &&
              blankTarget.stated == nil, "Blank pending stated input was not restored")
        tape.input = String(repeating: "é", count: 2_049)
        try reject("Saving oversized pending input") { try original.draftData(for: tape) }
        check(tape.target == .stated && tape.input.utf8.count == 4_098, "Failed save altered live input")
        tape.cancel()
        enter(.max, in: &tape)
        enter(-1, in: &tape)
        enter(1, in: &tape)
        tape.begin(.stated)
        enter(0, in: &tape)
        tape.begin(.edit(tape.lines[1].id))
        tape.input = "0"
        tape.submit()
        let ids = tape.lines.map(\.id)
        let bytes = try original.draftData(for: tape)
        var resumed = try reopened.restoredTape(from: bytes)
        check(resumed.lines.map(\.id) == ids && resumed.lines.map(\.cents) == [Int64.max, -1, 1],
              "Draft changed ordered rows, IDs or signed cents")
        check(resumed.lines.map(\.balance) == [Int64.max, Int64.max - 1, Int64.max] &&
              resumed.stated == 0 && resumed.difference == .max, "Restored balances and known zero are incorrect")
        check(resumed.target == .edit(ids[1]) && resumed.input == "0" && resumed.problem == tape.problem &&
              resumed.problem == "Running total out of range. Tape unchanged.", "Pending edit or issue was lost")
        resumed.submit()
        check(resumed.lines.map(\.cents) == [Int64.max, -1, 1] && resumed.problem == tape.problem,
              "Rejected pending edit mutated the ledger")
        resumed.cancel()
        resumed.undo()
        check(resumed.calculated == .max && resumed.stated == nil && resumed.difference == nil,
              "Undo lost unknown stated total")
        resumed.undo()
        check(resumed.calculated == Int64.max - 1 && resumed.lines.map(\.id) == Array(ids.prefix(2)),
              "Undo order or row IDs changed")
        check(resumed.matchesSourceBinding(sessionID: reopened.tapeSessionID, digest: reopened.sourceSHA256) &&
              !resumed.matchesSourceBinding(sessionID: original.tapeSessionID, digest: original.sourceSHA256),
              "A restored manual tape must be bound to its active session")
        try reject("Resave from stale session") { try original.draftData(for: resumed) }

        tape = CalculatorTape()
        enter(.min, in: &tape)
        tape.begin(.stated)
        tape.input = "0.01"
        tape.submit()
        resumed = try reopened.restoredTape(from: original.draftData(for: tape))
        check(resumed.calculated == .min && resumed.stated == nil && resumed.difference == nil &&
              resumed.input == "0.01" && resumed.target == .stated &&
              resumed.problem == "Difference out of range. Tape unchanged.", "Int64 minimum or pending stated target changed")
        resumed.input = "0.00"
        resumed.submit()
        check(resumed.stated == 0 && resumed.difference == .min, "Known zero cannot be used after resume")

        tape = CalculatorTape()
        for _ in 0..<25 { enter(0, in: &tape) }
        let oldestUndoIDs = tape.lines.prefix(5).map(\.id)
        tape.input = "-1.005"
        tape.submit()
        resumed = try reopened.restoredTape(from: original.draftData(for: tape))
        check(resumed.target == .newLine && resumed.input == "-1.005" && resumed.problem == tape.problem,
              "Pending new input lost exact spelling or validation state")
        resumed.submit()
        check(resumed.lines.count == 25 && resumed.problem != nil, "Restored input implicitly rounded")
        resumed.cancel()
        for _ in 0..<20 {
            check(resumed.canUndo, "Draft omitted an undo step")
            resumed.undo()
        }
        check(!resumed.canUndo && resumed.lines.map(\.id) == oldestUndoIDs && resumed.calculated == 0,
              "History did not stop after exactly 20 undo steps")
        return bytes
    }

    private static func verifyLinks(original: LocalPDF, reopened: LocalPDF, evidenceURL: URL) throws -> Data {
        let worker = try OfflinePDFSearchWorker(snapshot: Data(contentsOf: evidenceURL))
        let matches = try search("750.00", in: worker)
        let negativeMatch = require(try search("-12.34", in: worker).first)
        var negativeTape = CalculatorTape()
        check(negativeTape.addConfirmed(require(original.tapeSource(for: negativeMatch)), asStated: false),
              "Negative fixture source did not link")
        let restoredNegative = try reopened.restoredTape(from: original.draftData(for: negativeTape))
        check(restoredNegative.calculated == -1_234 && restoredNegative.lines.first?.source?.text == "-12.34",
              "Draft changed signed source evidence")
        check(try reopened.draftData(for: restoredNegative).count > 0, "Rebound source could not be saved again")
        let originals = (1...4).map { page -> TapeSource in
            let match = require(matches.first { $0.physicalPageNumber == page && $0.snippet.contains("Reported") })
            return require(original.tapeSource(for: match))
        }
        let alternate = require(matches.first { $0.physicalPageNumber == 4 && $0.snippet.contains("Comparative") })
        let stated = require(original.tapeSource(for: alternate))
        var tape = CalculatorTape()
        for source in originals { check(tape.addConfirmed(source, asStated: false), "Fixture source linking failed") }
        check(tape.addConfirmed(stated, asStated: true), "Fixture stated source linking failed")
        let linked = try original.draftData(for: tape)
        let serialized = String(decoding: linked, as: UTF8.self)
        for prohibited in ["Evidence.pdf", evidenceURL.deletingLastPathComponent().path, "Reported", "Comparative",
                           "750.00", "snippet", "crop", "rotation", "balance", "difference"] {
            check(!serialized.contains(prohibited), "Draft includes unnecessary or derived fields")
        }
        let allLinks = try reopened.restoredTape(from: linked)
        check(allLinks.lines.map(\.id) == tape.lines.map(\.id), "Linked row IDs changed")
        verifySources(allLinks, originals: originals, stated: stated, in: reopened)
        check(allLinks.calculated == 300_000 && allLinks.difference == 225_000, "Linked ledger arithmetic changed")

        let editID = tape.lines[0].id
        tape.begin(.edit(editID))
        enter(-1_234, in: &tape)
        let removedID = tape.lines[1].id
        tape.remove(removedID)
        tape.begin(.stated)
        tape.input = ""
        tape.submit()
        tape.begin(.edit(editID))
        tape.input = "-12."
        let history = try original.draftData(for: tape)
        var restored = try reopened.restoredTape(from: history)
        check(restored.target == .edit(editID) && restored.input == "-12." && restored.lines[0].source == nil &&
              !restored.lines.contains(where: { $0.id == removedID }) && restored.statedSource == nil,
              "Restore changed unsent or detached working rows")
        restored.cancel()
        restored.undo()
        check(restored.statedSource == allLinks.statedSource, "Undo-only stated link was not restored")
        restored.undo()
        check(restored.lines[1].id == removedID && restored.lines[1].source == allLinks.lines[1].source &&
              restored.lines[1].balance == 73_766, "Removed source row was not restored through Undo")
        restored.undo()
        verifySources(restored, originals: originals, stated: stated, in: reopened)
        check(restored.lines == allLinks.lines && restored.difference == allLinks.difference,
              "Editing and removal did not restore full verified row evidence through Undo")

        let brokenHistory = try change(history) { draft in
            var ledgers = require(draft["history"] as? [Record])
            let index = require(ledgers.firstIndex { ledger in
                (ledger["lines"] as? [Record])?.first?["source"] != nil
            })
            ledgers[index] = replaceFirstSource(in: ledgers[index]) { $0["location"] = Int.max }
            draft["history"] = ledgers
        }
        try reject("Invalid UTF-16 range in undo-only ledger") { try reopened.restoredTape(from: brokenHistory) }

        let changedPDFKit = try LocalPDF.open(url: evidenceURL)
        check(changedPDFKit.sourceSHA256 == original.sourceSHA256, "Geometry case requires exact bytes")
        let page = require(changedPDFKit.document.page(at: 0))
        page.rotation = 90
        try reject("PDFKit rotation changed for an undo-only source") { try changedPDFKit.restoredTape(from: history) }
        page.rotation = 0
        let crop = page.bounds(for: .cropBox)
        page.setBounds(crop.insetBy(dx: 0.25, dy: 0.25), for: .cropBox)
        try reject("PDFKit crop and projection changed for an undo-only source") {
            try changedPDFKit.restoredTape(from: history)
        }

        let source = originals[0]
        let forged = TapeSource(sessionID: source.sessionID, digest: source.digest, pageIndex: source.pageIndex,
                                range: source.range, matchID: source.matchID, cents: source.cents, text: "+0750.00",
                                snippet: source.snippet, crop: source.crop, rotation: source.rotation, rect: source.rect)
        var forgedTape = CalculatorTape()
        check(forgedTape.addConfirmed(forged, asStated: false), "Invalid-source test setup failed")
        forgedTape.remove(forgedTape.lines[0].id)
        try reject("Reformatted source text survives only in Undo") { try original.draftData(for: forgedTape) }
        try reject("Original source-bound tape cannot be saved in a same-bytes new session") {
            try reopened.draftData(for: tape)
        }

        for (key, value): (String, Any) in [("evidenceID", String(repeating: "0", count: 64)),
                                            ("matchID", originals[1].matchID), ("pageIndex", -1), ("length", 0)] {
            let malformed = try change(linked) { draft in
                draft["ledger"] = replaceFirstSource(in: require(draft["ledger"] as? Record)) { $0[key] = value }
            }
            try reject("Invalid occurrence metadata") { try reopened.restoredTape(from: malformed) }
        }
        let wrongCents = try editRows(linked) { $0[0]["cents"] = "-75000" }
        try reject("Linked cents differ from PDF text") { try reopened.restoredTape(from: wrongCents) }
        let duplicateSource = try editRows(linked) { $0[1]["source"] = $0[0]["source"] }
        try reject("Overlapping sources in one ledger") { try reopened.restoredTape(from: duplicateSource) }
        let missingBinding = try change(linked) { $0.removeValue(forKey: "sourceSessionID") }
        try reject("Missing original session binding") { try reopened.restoredTape(from: missingBinding) }
        return linked
    }

    private static func verifySources(_ tape: CalculatorTape, originals: [TapeSource], stated: TapeSource,
                                      in reader: LocalPDF) {
        check(tape.lines.count == originals.count, "Source row count changed")
        for (index, row) in tape.lines.enumerated() {
            let source = require(row.source)
            let before = originals[index]
            check(source.sessionID == reader.tapeSessionID && source.sessionID != before.sessionID &&
                  source.digest == before.digest && source.matchID == before.matchID && source.range == before.range &&
                  source.rotation == 90 * index && source.crop == before.crop && source.rect == before.rect &&
                  source.text == before.text && source.snippet == before.snippet && reader.verifiedTapeMatch(for: source) != nil,
                  "Source was not reconstructed for its exact rotated page")
        }
        let expected = require(tape.statedSource)
        check(expected.matchID == stated.matchID && expected.rect == stated.rect &&
              reader.verifiedTapeMatch(for: expected) != nil, "Stated source was not rebound")
    }

    private static func verifyDocumentBinding(_ data: Data, original: LocalPDF, evidenceURL: URL,
                                              directory: URL) throws {
        let changedURL = directory.appendingPathComponent("SameSizeSwap.pdf")
        let originalSize = try evidenceURL.resourceValues(forKeys: [.fileSizeKey]).fileSize
        let changedSize = try changedURL.resourceValues(forKeys: [.fileSizeKey]).fileSize
        check(originalSize != nil && originalSize == changedSize, "Replacement fixture lengths differ")

        // A second directory entry gives the replacement the same name without
        // creating or changing any PDF bytes. The scratch entry is disposable.
        let scratch = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: scratch, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: scratch) }
        let sameName = scratch.appendingPathComponent(evidenceURL.lastPathComponent)
        try FileManager.default.linkItem(at: changedURL, to: sameName)
        let changed = try LocalPDF.open(url: sameName)
        check(changed.sourceSHA256 != original.sourceSHA256, "Equal names and byte counts must still use the digest")
        try reject("Different bytes at the same filename and byte count") { try changed.restoredTape(from: data) }
        for name in ["Insert", "Delete", "Reorder", "Shift"] {
            let revised = try LocalPDF.open(url: directory.appendingPathComponent(name + ".pdf"))
            try reject("Different PDF revision") { try revised.restoredTape(from: data) }
        }
    }

    private static func verifyRejections(_ valid: Data, in reader: LocalPDF) throws {
        try reject("Truncated encoded JSON") { try reader.restoredTape(from: valid.dropLast()) }
        try reject("Empty draft") { try reader.restoredTape(from: Data()) }
        try reject("Oversized draft") { try reader.restoredTape(from: Data(count: 512 * 1024 + 1)) }
        let corruptions: [(String, (inout Record) -> Void)] = [
            ("Unknown version", { $0["version"] = 9 }),
            ("Bad original session ID", { $0["sourceSessionID"] = UUID().uuidString }),
            ("Unknown edit ID", { $0["editID"] = UUID().uuidString }),
            ("Unexpected target identifier", { $0["target"] = "newLine" }),
            ("Unknown problem", { $0["problem"] = "sensitive text" }),
            ("Overlong pending input", { $0["input"] = String(repeating: "é", count: 2_049) }),
            ("Too many undo snapshots", { $0["history"] = Array(repeating: ["lines": []], count: 21) })
        ]
        for (description, mutation) in corruptions {
            let malformed = try change(valid, mutation)
            try reject(description) { try reader.restoredTape(from: malformed) }
        }
        for cents in ["9223372036854775808", "-9223372036854775809", "1.0", "+1", "-0", "1e0"] {
            let malformed = try editRows(valid) { $0[0]["cents"] = cents }
            try reject("Noncanonical or overflowing cents") { try reader.restoredTape(from: malformed) }
        }
        let numeric = try editRows(valid) { $0[0]["cents"] = 1 }
        try reject("JSON number used for cents") { try reader.restoredTape(from: numeric) }
        let duplicate = try editRows(valid) { $0[1]["id"] = $0[0]["id"] }
        try reject("Duplicate row identifier") { try reader.restoredTape(from: duplicate) }
        let prefixOverflow = try editRows(valid) { $0[1]["cents"] = "1" }
        try reject("Overflowing intermediate sum") { try reader.restoredTape(from: prefixOverflow) }
        let differenceOverflow = try change(valid) { draft in
            var ledger = require(draft["ledger"] as? Record)
            ledger["stated"] = "-1"
            draft["ledger"] = ledger
        }
        try reject("Overflowing variance") { try reader.restoredTape(from: differenceOverflow) }
        let invalidUndo = try change(valid) { draft in
            var ledgers = require(draft["history"] as? [Record])
            var last = require(ledgers.last)
            var rows = require(last["lines"] as? [Record])
            rows[1]["cents"] = "1"
            last["lines"] = rows
            ledgers[ledgers.count - 1] = last
            draft["history"] = ledgers
        }
        try reject("Overflowing calculation in Undo") { try reader.restoredTape(from: invalidUndo) }
        let fakeCache = try change(valid) { draft in
            var ledger = require(draft["ledger"] as? Record)
            var rows = require(ledger["lines"] as? [Record])
            rows[0]["balance"] = 0
            ledger["lines"] = rows
            ledger["difference"] = 0
            draft["ledger"] = ledger
        }
        let rebuilt = try reader.restoredTape(from: fakeCache)
        check(rebuilt.lines[0].balance == .max && rebuilt.difference == .max, "Restoration trusted cached totals")
    }

    private typealias Record = [String: Any]

    private static func change(_ data: Data, _ mutation: (inout Record) -> Void) throws -> Data {
        var draft = require(try JSONSerialization.jsonObject(with: data) as? Record)
        mutation(&draft)
        return try JSONSerialization.data(withJSONObject: draft, options: [.sortedKeys])
    }

    private static func editRows(_ data: Data, _ mutation: (inout [Record]) -> Void) throws -> Data {
        try change(data) { draft in
            var ledger = require(draft["ledger"] as? Record)
            var lines = require(ledger["lines"] as? [Record])
            mutation(&lines)
            ledger["lines"] = lines
            draft["ledger"] = ledger
        }
    }

    private static func replaceFirstSource(in ledger: Record, _ mutation: (inout Record) -> Void) -> Record {
        var updated = ledger
        var lines = require(ledger["lines"] as? [Record])
        var source = require(lines[0]["source"] as? Record)
        mutation(&source)
        lines[0]["source"] = source
        updated["lines"] = lines
        return updated
    }

    private static func enter(_ cents: Int64, in tape: inout CalculatorTape) {
        tape.input = CalculatorTape.amount(cents)
        tape.submit()
        check(tape.problem == nil, "Fixture amount was rejected")
    }

    private nonisolated static func search(_ text: String, in worker: OfflinePDFSearchWorker) throws -> [OfflineFindMatch] {
        let done = DispatchSemaphore(value: 0)
        var result: Result<OfflineFindReport, Error>?
        worker.search(text) { result = $0; done.signal() }
        check(done.wait(timeout: .now() + 10) == .success, "Find timed out")
        return try require(result).get().matches
    }

    private static func reject<T>(_ label: String, _ run: () throws -> T) throws {
        do {
            _ = try run()
            preconditionFailure("Accepted: \(label)")
        } catch let error as CalculatorTape.DraftError {
            check(error.localizedDescription == "The tape draft could not be verified for this PDF." ||
                  error.localizedDescription == "The tape exceeds the draft size limit.", "Draft surfaced internal diagnostics")
        }
    }

    private nonisolated static func check(_ condition: Bool, _ message: String, line: UInt = #line) {
        precondition(condition, message, line: line)
    }

    private nonisolated static func require<T>(_ value: T?, line: UInt = #line) -> T {
        guard let value else { preconditionFailure("Expected fixture data", line: line) }
        return value
    }
}
