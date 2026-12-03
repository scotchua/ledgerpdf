import Foundation
import PDFKit

@main
struct PDFNoteCopyVerifier {
    static func main() async throws {
        let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let source = try Data(contentsOf: folder.appendingPathComponent("ordinary.pdf"))
        let local = try LocalPDF.open(url: folder.appendingPathComponent("ordinary.pdf"))
        try await local.checkNoteEligibility()
        let bridged = try await local.prepareNote(pageIndex: 0,
            point: CGPoint(x: 240, y: 420), contents: "Bridge provenance")
        precondition(bridged.sourceSHA256 == local.sourceSHA256)
        let published = try await local.publishNote(bridged, to: folder,
            filename: "bridge-\(UUID().uuidString).pdf")
        defer { try? FileManager.default.removeItem(at: published.url) }
        let publishedBytes = try Data(contentsOf: published.url)
        let sourceAfter = try Data(contentsOf: folder.appendingPathComponent("ordinary.pdf"))
        precondition(publishedBytes == bridged.data && sourceAfter == source,
                     "The merged LocalPDF note bridge lost its opened-source provenance")
        let eligibility = PDFNoteCopy.checkEligibility(snapshot: source)
        precondition(eligibility.eligible && eligibility.pageCount == 3, eligibility.reason ?? "eligibility")
        let contents = "café 📝\nSecond line"
        let made = try PDFNoteCopy.make(snapshot: source, pageIndex: 0,
                                        point: CGPoint(x: 200, y: 400), contents: contents)
        precondition(made.data.starts(with: source))
        precondition(made.noteID.hasPrefix("wpt-note-"))
        precondition(made.sourceSHA256 != made.outputSHA256)
        try made.data.write(to: folder.appendingPathComponent("noted.pdf"))
        precondition(!PDFNoteCopy.checkEligibility(snapshot: made.data).eligible)
        let opened = PDFDocument(data: made.data)!
        let byID = opened.page(at: 0)!.annotations.filter {
            ($0.value(forAnnotationKey: .name) as? String) == made.noteID
        }
        precondition(byID.count == 1 && byID[0].contents == contents)
        precondition(byID[0].bounds == made.rect)
        let rotated = try PDFNoteCopy.make(snapshot: source, pageIndex: 1,
                                           point: CGPoint(x: 60, y: 110), contents: "Rotated note")
        precondition(rotated.rect.minX >= 50 && rotated.rect.minY >= 100)
        try rotated.data.write(to: folder.appendingPathComponent("rotated-noted.pdf"))
        let safeOutline = try Data(contentsOf: folder.appendingPathComponent("safe-outline.pdf"))
        precondition(PDFNoteCopy.checkEligibility(snapshot: safeOutline).eligible)
        let outlined = try PDFNoteCopy.make(snapshot: safeOutline, pageIndex: 0,
                                            point: CGPoint(x: 200, y: 400), contents: "Outline safe")
        try outlined.data.write(to: folder.appendingPathComponent("outlined-noted.pdf"))
        let noID = try Data(contentsOf: folder.appendingPathComponent("no-id.pdf"))
        precondition(PDFNoteCopy.checkEligibility(snapshot: noID).eligible)
        let noIDNote = try PDFNoteCopy.make(snapshot: noID, pageIndex: 0,
                                           point: CGPoint(x: 200, y: 400), contents: "No ID source")
        try noIDNote.data.write(to: folder.appendingPathComponent("no-id-noted.pdf"))
        let identical = try Data(contentsOf: folder.appendingPathComponent("matching-note.pdf"))
        precondition(PDFNoteCopy.checkEligibility(snapshot: identical).eligible)
        let withIdentical = try PDFNoteCopy.make(snapshot: identical, pageIndex: 0,
                                                point: CGPoint(x: 200, y: 400), contents: contents)
        try withIdentical.data.write(to: folder.appendingPathComponent("matching-noted.pdf"))
        let matches = PDFDocument(data: withIdentical.data)!.page(at: 0)!.annotations.filter {
            $0.contents == contents && $0.bounds == withIdentical.rect
        }
        precondition(matches.count == 2)
        precondition(matches.filter { ($0.value(forAnnotationKey: .name) as? String) == withIdentical.noteID }.count == 1)

        for name in ["private", "form", "tagged", "signed", "attached", "action",
                     "unsafe-uri", "chained-action", "dynamic-outline", "wrong-annot-parent",
                     "repeated-annot", "wrong-page-parent", "escaped-name", "xref-zero",
                     "xref-size", "xref-header", "xref-duplicate", "xref-range"] {
            let bytes = try Data(contentsOf: folder.appendingPathComponent("\(name).pdf"))
            precondition(!PDFNoteCopy.checkEligibility(snapshot: bytes).eligible, name)
        }
        for invalid in ["", "  ", String(repeating: "a", count: 1001), "unsafe\u{202E}text"] {
            do {
                _ = try PDFNoteCopy.make(snapshot: source, pageIndex: 0,
                                         point: CGPoint(x: 200, y: 400), contents: invalid)
                preconditionFailure("accepted invalid contents")
            } catch PDFNoteCopyError.invalidContents { }
        }
        print("PDFNoteCopy model: PASS")
    }
}
