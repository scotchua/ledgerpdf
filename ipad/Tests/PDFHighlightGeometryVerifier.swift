import Foundation
import PDFKit

@main
struct CheckHighlightGeometry {
    static func main() throws {
        let source = URL(fileURLWithPath: CommandLine.arguments[1])
        let bytes = try Data(contentsOf: source)
        let savedOCRSource = URL(fileURLWithPath: source.deletingPathExtension().path + "-saved-ocr.pdf")
        let savedOCRBytes = try Data(contentsOf: savedOCRSource)
        let worker = try OfflinePDFSearchWorker(snapshot: bytes)
        func matches(_ query: String, using searchWorker: OfflinePDFSearchWorker? = nil) throws -> [OfflineFindMatch] {
            let done = DispatchSemaphore(value: 0)
            var response: Result<OfflineFindReport, Error>?
            (searchWorker ?? worker).search(query) { result in response = result; done.signal() }
            precondition(done.wait(timeout: .now() + 20) == .success)
            return try response!.get().matches
        }
        func rejects(_ match: OfflineFindMatch, _ name: String, snapshot: Data? = nil) {
            do {
                _ = try PDFHighlightGeometry.resolve(snapshot: snapshot ?? bytes, match: match)
                fatalError("Accepted \(name)")
            } catch {
                print("Refused \(name): \(error)")
            }
        }
        let amounts = try matches("8,175.00")
        assert(amounts.map(\.physicalPageNumber) == [1, 1, 3, 4, 5, 7],
               "Clipped/fragmented figures must not become valid Find occurrences")
        let duplicate = amounts.filter { $0.physicalPageNumber == 1 }
        assert(duplicate.count == 2)
        let first = try PDFHighlightGeometry.resolve(snapshot: bytes, match: duplicate[0])
        let second = try PDFHighlightGeometry.resolve(snapshot: bytes, match: duplicate[1])
        assert(first.count == 1 && second.count == 1 && !first[0].intersects(second[0]))
        let lines = try matches("Cross line")
        assert(lines.count == 1 && lines[0].lineRects.count == 2)
        let multi = try PDFHighlightGeometry.resolve(snapshot: bytes, match: lines[0])
        assert(multi.count == 2 && !multi[0].intersects(multi[1]))
        let counter = amounts.first { $0.physicalPageNumber == 3 }!
        let rotated = try PDFHighlightGeometry.resolve(snapshot: bytes, match: counter)
        assert(rotated.count == 1 && rotated[0].height > rotated[0].width)
        let counterPhrase = try matches("Counter 8,175.00")
        assert(counterPhrase.map(\.physicalPageNumber) == [3])
        let rotatedPhrase = try PDFHighlightGeometry.resolve(snapshot: bytes, match: counterPhrase[0])
        assert(rotatedPhrase.count == 1 && rotatedPhrase[0].height > rotatedPhrase[0].width)
        print("Valid duplicate/multiline/counter-rotated boxes:", first, second, multi, rotated)
        rejects(amounts.first { $0.physicalPageNumber == 4 }!, "vertical display")
        rejects(amounts.first { $0.physicalPageNumber == 5 }!, "skew")
        let ocrWorker = try OfflinePDFSearchWorker(snapshot: savedOCRBytes)
        let ocrHits = try matches("OCR 8,175.00", using: ocrWorker)
        assert(ocrHits.map(\.physicalPageNumber) == [7] && ocrHits[0].isSavedOCR)
        let ocr = ocrHits[0]
        rejects(ocr, "saved OCR", snapshot: savedOCRBytes)
        rejects(OfflineFindMatch(id: ocr.id, sourceSHA256: ocr.sourceSHA256,
            text: ocr.text, snippet: ocr.snippet,
            physicalPageNumber: ocr.physicalPageNumber,
            logicalPageLabel: ocr.logicalPageLabel, isSavedOCR: false,
            utf16Range: ocr.utf16Range, lineRects: ocr.lineRects),
            "OCR flag cleared but saved page marker remains", snapshot: savedOCRBytes)
        let farLines = try matches("Far line")
        assert(farLines.map(\.physicalPageNumber) == [9])
        rejects(farLines[0], "noncontiguous lines")
        let columns = try matches("Left right")
        assert(columns.map(\.physicalPageNumber) == [10])
        rejects(columns[0], "separate columns")
        var alteredBytes = bytes
        alteredBytes.append(Data("% changed source snapshot\n".utf8))
        do {
            _ = try PDFHighlightGeometry.resolve(snapshot: alteredBytes, match: duplicate[0])
            fatalError("Accepted changed source bytes")
        } catch PDFHighlightGeometryError.staleMatch {
            print("Refused changed source bytes")
        }
        rejects(OfflineFindMatch(id: duplicate[0].id, sourceSHA256: String(repeating: "0", count: 64),
            text: duplicate[0].text, snippet: duplicate[0].snippet,
            physicalPageNumber: duplicate[0].physicalPageNumber,
            logicalPageLabel: duplicate[0].logicalPageLabel, isSavedOCR: false,
            utf16Range: duplicate[0].utf16Range, lineRects: duplicate[0].lineRects), "wrong SHA")
        rejects(OfflineFindMatch(id: duplicate[0].id, sourceSHA256: duplicate[0].sourceSHA256,
            text: duplicate[0].text, snippet: duplicate[0].snippet,
            physicalPageNumber: duplicate[0].physicalPageNumber,
            logicalPageLabel: duplicate[0].logicalPageLabel, isSavedOCR: false,
            utf16Range: NSRange(location: duplicate[0].utf16Range.location + 1,
                                length: duplicate[0].utf16Range.length),
            lineRects: duplicate[0].lineRects), "wrong occurrence range")
        rejects(OfflineFindMatch(id: duplicate[0].id, sourceSHA256: duplicate[0].sourceSHA256,
            text: duplicate[0].text, snippet: duplicate[0].snippet,
            physicalPageNumber: duplicate[0].physicalPageNumber,
            logicalPageLabel: duplicate[0].logicalPageLabel, isSavedOCR: false,
            utf16Range: duplicate[0].utf16Range,
            lineRects: [OfflineFindRect(x: 0.8, y: 0.8, width: 0.1, height: 0.1)]),
            "forged saved rectangle")
        rejects(OfflineFindMatch(id: duplicate[0].id, sourceSHA256: duplicate[0].sourceSHA256,
            text: duplicate[0].text, snippet: duplicate[0].snippet,
            physicalPageNumber: duplicate[0].physicalPageNumber,
            logicalPageLabel: duplicate[0].logicalPageLabel, isSavedOCR: false,
            utf16Range: duplicate[0].utf16Range,
            lineRects: [OfflineFindRect(x: .nan, y: 0, width: 0.1, height: 0.1)]),
            "nonfinite saved rectangle")
        rejects(OfflineFindMatch(id: duplicate[1].id, sourceSHA256: duplicate[1].sourceSHA256,
            text: duplicate[1].text, snippet: "changed neighboring text",
            physicalPageNumber: duplicate[1].physicalPageNumber,
            logicalPageLabel: duplicate[1].logicalPageLabel, isSavedOCR: false,
            utf16Range: duplicate[1].utf16Range, lineRects: duplicate[1].lineRects),
            "changed surrounding text")

        let stem = source.deletingPathExtension().path
        func variant(_ suffix: String) throws -> (Data, OfflineFindMatch) {
            let bytes = try Data(contentsOf: URL(fileURLWithPath: stem + "-\(suffix).pdf"))
            let alteredWorker = try OfflinePDFSearchWorker(snapshot: bytes)
            let hits = try matches("8,175.00", using: alteredWorker)
                .filter { $0.physicalPageNumber == 1 }
            assert(hits.count == 2, "Defensive fixture lost native duplicate: \(suffix)")
            return (bytes, hits[1])
        }
        for name in ["hidden-text", "white-text", "faint-text", "red-text",
                     "clipped-text", "covered-text", "transparent-text",
                     "overlap-text", "overlap-annotation", "optional-content",
                     "painted-image"] {
            let (altered, hit) = try variant(name)
            rejects(hit, name, snapshot: altered)
        }
        let (disjoint, disjointHit) = try variant("disjoint-annotation")
        let disjointRects = try PDFHighlightGeometry.resolve(snapshot: disjoint, match: disjointHit)
        assert(disjointRects.count == 1,
               "A disjoint ordinary annotation must not block an exact selection")
        let (owned, ownedHit) = try variant("owned-highlight")
        rejects(ownedHit, "overlapping existing highlight", snapshot: owned)
        let retained = try PDFHighlightGeometry.resolve(snapshot: owned, match: ownedHit,
            ignoringAnnotationID: "wpt-highlight-fixture")
        assert(retained.count == 1, "The exact newly owned highlight must reverify")
        do {
            _ = try PDFHighlightGeometry.resolve(snapshot: owned, match: ownedHit,
                ignoringAnnotationID: "wpt-highlight-other")
            fatalError("Accepted a different annotation as the owned highlight")
        } catch PDFHighlightGeometryError.unsupportedText {
            print("Refused wrong owned annotation ID")
        }
        print("PDF highlight geometry: exact native occurrence and conservative refusal OK")
    }
}
