import Foundation
import CoreGraphics
import PDFKit

/// Run on the host with the frozen control directory as its single argument.
@main
struct NativeTapeVerifier {
    static func main() throws {
        precondition(CommandLine.arguments.count == 2, "Pass the frozen source control directory")
        let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        func open(_ name: String) throws -> LocalPDF {
            try LocalPDF.open(url: directory.appendingPathComponent(name + ".pdf"))
        }
        let reader = try open("Evidence")
        let bytes = try Data(contentsOf: directory.appendingPathComponent("Evidence.pdf"))
        let worker = try OfflinePDFSearchWorker(snapshot: bytes)
        let repeats = try search("750.00", in: worker)
        let crop = CGRect(x: 37, y: 71, width: 523, height: 639)
        precondition(reader.pageCount == 4 && repeats.count == 8)
        precondition(Set(repeats.map(\.id)).count == 8)
        for index in 0..<4 {
            let matches = repeats.filter { $0.physicalPageNumber == index + 1 }
            let page = required(reader.document.page(at: index))
            precondition(page.label == "A" && page.rotation == index * 90 && page.bounds(for: .cropBox) == crop)
            precondition(matches.count == 2 && matches[0].utf16Range != matches[1].utf16Range)
            let sources = matches.map { required(reader.tapeSource(for: $0), "Missing verified amount on page \(index + 1)") }
            let reported = required(sources.first { $0.snippet.contains("Reported 750.00") })
            let comparative = required(sources.first { $0.snippet.contains("Comparative 750.00") })
            precondition(reported.rect != comparative.rect)
            var repeatedTape = CalculatorTape()
            precondition(repeatedTape.addConfirmed(reported, asStated: false))
            precondition(repeatedTape.addConfirmed(comparative, asStated: false))
            precondition(!repeatedTape.addConfirmed(reported, asStated: true))
            precondition(repeatedTape.calculated == 150_000 && repeatedTape.stated == nil)
            for source in sources {
                precondition(source.pageIndex == index && source.rotation == index * 90 && source.crop == crop)
                precondition(source.sessionID == reader.tapeSessionID && source.digest == reader.sourceSHA256)
                precondition(source.cents == 75_000 && source.text == "750.00")
                let selection = required(page.selection(for: source.range))
                let raw = selection.bounds(for: page)
                precondition(raw.minX > 160 && raw.maxX < 350 && crop.contains(raw))
                precondition(source == reader.tapeSource(for: required(reader.verifiedTapeMatch(for: source))))
                verifyProjection(source: source, page: page, raw: raw)
            }
        }
        let stated = required(reader.tapeSource(for: repeats[0]))
        let sale = required(reader.tapeSource(for: required(try search("600.00", in: worker).first)))
        let cash = required(reader.tapeSource(for: required(try search("400.00", in: worker).first)))
        let total = required(reader.tapeSource(for: required(try search("1000.00", in: worker).first)))
        let negative = try search("-12.34", in: worker)
        precondition(negative.count == 4)
        for match in negative {
            precondition(reader.tapeSource(for: match)?.cents == -1_234)
        }
        for text in ["12.34", "1.005", "125.50", "8.00"] {
            let matches = try search(text, in: worker)
            precondition(matches.count == 4, "Fixture did not exercise rejection of \(text)")
            precondition(matches.allSatisfy { reader.tapeSource(for: $0) == nil }, "Accepted \(text)")
        }

        verifyLedger(sale: sale, cash: cash, stated: stated, total: total)
        try verifyRejectedJumps(reader, original: repeats[0], source: stated, open: open)
        try verifyBack(open, matches: repeats)
        print("NativeTapeVerifier passed: four physical pages, eight exact occurrences, signed token restrictions, ledger controls, forged/changed revisions, and measured Back at 1× and 2×")
    }

    private static func verifyLedger(sale: TapeSource, cash: TapeSource, stated: TapeSource, total: TapeSource) {
        var tape = CalculatorTape()
        tape.input = "3.00"
        precondition(!tape.addConfirmed(sale, asStated: false) && tape.input == "3.00" && tape.lines.isEmpty)
        tape.cancel()
        precondition(tape.addConfirmed(sale, asStated: false))
        let overlapping = modified(sale, range: NSRange(location: sale.range.location + 1, length: 3), id: "overlap")
        precondition(!tape.addConfirmed(overlapping, asStated: false))
        precondition(!tape.addConfirmed(sale, asStated: true))
        precondition(tape.addConfirmed(cash, asStated: false))
        precondition(tape.addConfirmed(stated, asStated: true))
        precondition(tape.lines.map(\.balance) == [60_000, 100_000] && tape.difference == 25_000)
        precondition(!tape.addConfirmed(stated, asStated: false))
        precondition(!tape.addConfirmed(total, asStated: true) && tape.statedSource == stated)
        precondition(tape.replaceStatedWithConfirmed(total) && tape.difference == 0 && tape.statedSource == total)
        tape.undo()
        precondition(tape.difference == 25_000 && tape.statedSource == stated)

        let id = tape.lines[0].id
        tape.begin(.edit(id))
        tape.input = "+600"
        tape.submit()
        precondition(tape.lines[0].source == sale)
        tape.begin(.edit(id))
        tape.input = "350.00"
        tape.submit()
        precondition(tape.difference == 0 && tape.lines[0].source == nil)
        tape.undo()
        precondition(tape.difference == 25_000 && tape.lines[0].source == sale)
        tape.begin(.stated)
        tape.input = "750.0"
        tape.submit()
        precondition(tape.statedSource == stated)
        tape.begin(.stated)
        tape.input = "1.005"
        tape.submit()
        precondition(tape.statedSource == stated && tape.problem != nil)
        tape.input = "1000.00"
        tape.submit()
        precondition(tape.statedSource == nil && tape.difference == 0)
        tape.undo()
        precondition(tape.statedSource == stated && tape.difference == 25_000)
        tape.begin(.stated)
        tape.input = ""
        tape.submit()
        precondition(tape.statedSource == nil && tape.difference == nil)
        tape.undo()
        precondition(tape.statedSource == stated && tape.difference == 25_000)
        tape.remove(id)
        precondition(tape.lines.count == 1 && tape.calculated == 40_000)
        tape.undo()
        precondition(tape.lines[0].source == sale && tape.difference == 25_000)
        precondition(!tape.addConfirmed(modified(total, session: UUID()), asStated: false))

        tape = CalculatorTape()
        precondition(tape.addConfirmed(sale, asStated: false))
        tape.undo()
        precondition(tape.lines.isEmpty && !tape.addConfirmed(modified(cash, session: UUID()), asStated: false))

        tape = CalculatorTape()
        tape.input = CalculatorTape.amount(.max)
        tape.submit()
        precondition(!tape.addConfirmed(sale, asStated: false) && tape.calculated == Int64.max)
        precondition(!tape.addConfirmed(modified(cash, cents: -1), asStated: true) && tape.stated == nil)
    }

    private static func verifyRejectedJumps(_ reader: LocalPDF, original: OfflineFindMatch, source: TapeSource,
                                            open: (String) throws -> LocalPDF) throws {
        let replacements = [modified(source, cents: source.cents + 1), modified(source, page: 1),
                            modified(source, text: "751.00"), modified(source, snippet: "other context"),
                            modified(source, session: UUID()), modified(source, digest: "stale"),
                            modified(source, id: "other occurrence"),
                            modified(source, range: NSRange(location: source.range.location + 1, length: source.range.length - 1)),
                            modified(source, range: NSRange(location: Int.max, length: Int.max)),
                            modified(source, crop: source.crop.offsetBy(dx: 0.001, dy: 0)),
                            modified(source, rotation: 90),
                            modified(source, rect: source.rect.offsetBy(dx: 0, dy: 0.000001)),
                            modified(source, rect: CGRect(x: CGFloat.nan, y: 0, width: 1, height: 1))]
        let initial = reader.currentTarget
        let viewport = NavigationViewport(pageIndex: 0, center: CGPoint(x: 300, y: 390), relativeZoom: 1)
        for forged in replacements {
            precondition(reader.verifiedTapeMatch(for: forged) == nil)
            precondition(reader.go(toTapeSource: forged, from: viewport) == nil)
            precondition(reader.currentTarget == initial && !reader.canGoBack)
        }
        for forged in [changed(original, id: "wrong match ID"), changed(original, text: "750"),
                       changed(original, snippet: "wrong snippet"), changed(original, physicalPageNumber: 2),
                       changed(original, label: "B"), changed(original, savedOCR: true),
                       changed(original, range: NSRange(location: Int.max, length: Int.max)),
                       changed(original, lineRects: []), changed(original, digest: "stale")] {
            precondition(reader.tapeSource(for: forged) == nil)
        }
        let invalidViewports = [NavigationViewport(pageIndex: 1, center: viewport.center, relativeZoom: 1),
                                NavigationViewport(pageIndex: 0, center: .zero, relativeZoom: 1),
                                NavigationViewport(pageIndex: 0, center: CGPoint(x: CGFloat.nan, y: 400), relativeZoom: 1),
                                NavigationViewport(pageIndex: 0, center: viewport.center, relativeZoom: CGFloat.infinity),
                                NavigationViewport(pageIndex: 0, center: viewport.center, relativeZoom: 0)]
        for invalid in invalidViewports {
            precondition(reader.go(toTapeSource: source, from: invalid) == nil)
            precondition(reader.currentTarget == initial && !reader.canGoBack)
        }
        let evidenceAgain = try open("Evidence")
        precondition(evidenceAgain.sourceSHA256 == reader.sourceSHA256 && evidenceAgain.tapeSessionID != source.sessionID)
        for revised in [evidenceAgain] + (try ["Insert", "Reorder", "Delete", "Shift", "SameSizeSwap"].map(open)) {
            let before = revised.currentTarget
            precondition(revised.verifiedTapeMatch(for: source) == nil)
            precondition(revised.go(toTapeSource: source, from: viewport) == nil)
            precondition(revised.currentTarget == before && !revised.canGoBack)
            if revised !== evidenceAgain {
                precondition(revised.sourceSHA256 != reader.sourceSHA256)
                precondition(revised.tapeSource(for: original) == nil)
                let forged = modified(source, session: revised.tapeSessionID, digest: revised.sourceSHA256)
                precondition(revised.go(toTapeSource: forged, from: viewport) == nil)
                precondition(revised.currentTarget == before && !revised.canGoBack)
            }
        }
        let seededHistory = required(reader.go(toTapeSource: source, from: viewport))
        precondition(reader.go(toTapeSource: modified(source, rotation: 270), from: viewport) == nil)
        precondition(reader.currentTarget == seededHistory && reader.canGoBack)
        precondition(reader.back()?.anchor == .viewport(center: viewport.center, relativeZoom: 1))
        precondition(!reader.canGoBack)
    }

    private static func verifyProjection(source: TapeSource, page: PDFPage, raw: CGRect) {
        let transform = page.transform(for: .cropBox)
        let projected = raw.applying(transform).standardized
        let size = source.crop.applying(transform).standardized.size
        let measured = CGRect(x: source.rect.minX * size.width, y: source.rect.minY * size.height,
                              width: source.rect.width * size.width, height: source.rect.height * size.height)
        let expected = CGRect(x: projected.minX, y: size.height - projected.maxY,
                              width: projected.width, height: projected.height)
        for (actual, reference) in zip([measured.minX, measured.minY, measured.maxX, measured.maxY],
                                       [expected.minX, expected.minY, expected.maxX, expected.maxY]) {
            precondition(abs(actual - reference) <= 0.5, "Source projection missed PDFKit's real bounds")
        }
    }

    private static func verifyBack(_ open: (String) throws -> LocalPDF, matches: [OfflineFindMatch]) throws {
        for index in 0..<4 {
            for zoom: CGFloat in [1, 2] {
                let reader = try open("Evidence")
                let page = required(reader.document.page(at: index))
                _ = reader.go(toPage: index)
                let transform = page.transform(for: .cropBox)
                let size = page.bounds(for: .cropBox).applying(transform).standardized.size
                let bounds = CGSize(width: 600, height: 420)
                let scale = bounds.width / size.width * zoom
                // Content offsets describe a panned viewport, in screen points.
                let offset = CGPoint(x: zoom == 1 ? 0 : 113, y: 74)
                let measured = CGPoint(x: (offset.x + bounds.width / 2) / scale,
                                       y: size.height - (offset.y + bounds.height / 2) / scale)
                    .applying(transform.inverted())
                let viewport = NavigationViewport(pageIndex: index, center: measured, relativeZoom: zoom)
                // Include a same-page landing and a distinct-page landing.
                for targetIndex in [index, (index + 1) % 4] {
                    let match = required(matches.first { $0.physicalPageNumber == targetIndex + 1 })
                    let source = required(reader.tapeSource(for: match))
                    let target = required(reader.go(toTapeSource: source, from: viewport))
                    let targetPage = required(reader.document.page(at: targetIndex))
                    let targetBounds = required(targetPage.selection(for: source.range)).bounds(for: targetPage)
                    precondition(target.pageIndex == targetIndex)
                    let landed = required(target.point)
                    precondition(hypot(landed.x - targetBounds.midX, landed.y - targetBounds.midY) <= 0.5)
                    let back = required(reader.back())
                    precondition(back.pageIndex == index)
                    guard case .viewport(let center, let relativeZoom) = back.anchor else {
                        preconditionFailure("Source jump lost the measured viewport anchor")
                    }
                    precondition(relativeZoom == zoom && hypot(center.x - measured.x, center.y - measured.y) <= 0.5)
                    let restored = center.applying(transform)
                    let restoredOffset = CGPoint(x: restored.x * scale - bounds.width / 2,
                                                y: (size.height - restored.y) * scale - bounds.height / 2)
                    precondition(hypot(restoredOffset.x - offset.x, restoredOffset.y - offset.y) / scale <= 0.5)
                }
            }
        }
    }

    private static func search(_ text: String, in worker: OfflinePDFSearchWorker) throws -> [OfflineFindMatch] {
        let done = DispatchSemaphore(value: 0)
        var result: Result<OfflineFindReport, Error>?
        worker.search(text) { result = $0; done.signal() }
        precondition(done.wait(timeout: .now() + 10) == .success, "Find timed out")
        return try required(result).get().matches
    }

    private static func required<T>(_ value: T?, _ message: String = "Missing expected value",
                                    line: UInt = #line) -> T {
        guard let value else { preconditionFailure(message, line: line) }
        return value
    }

    private static func modified(_ s: TapeSource, session: UUID? = nil, digest: String? = nil,
                                 page: Int? = nil, range: NSRange? = nil, id: String? = nil,
                                 cents: Int64? = nil, text: String? = nil, snippet: String? = nil,
                                 crop: CGRect? = nil, rotation: Int? = nil, rect: CGRect? = nil) -> TapeSource {
        TapeSource(sessionID: session ?? s.sessionID, digest: digest ?? s.digest, pageIndex: page ?? s.pageIndex,
                   range: range ?? s.range, matchID: id ?? s.matchID, cents: cents ?? s.cents, text: text ?? s.text,
                   snippet: snippet ?? s.snippet, crop: crop ?? s.crop, rotation: rotation ?? s.rotation,
                   rect: rect ?? s.rect)
    }

    private static func changed(_ m: OfflineFindMatch, id: String? = nil, text: String? = nil,
                                snippet: String? = nil, physicalPageNumber: Int? = nil, label: String? = nil,
                                savedOCR: Bool? = nil, range: NSRange? = nil, lineRects: [OfflineFindRect]? = nil,
                                digest: String? = nil) -> OfflineFindMatch {
        OfflineFindMatch(id: id ?? m.id, sourceSHA256: digest ?? m.sourceSHA256, text: text ?? m.text,
                         snippet: snippet ?? m.snippet, physicalPageNumber: physicalPageNumber ?? m.physicalPageNumber,
                         logicalPageLabel: label ?? m.logicalPageLabel, isSavedOCR: savedOCR ?? m.isSavedOCR,
                         utf16Range: range ?? m.utf16Range, lineRects: lineRects ?? m.lineRects)
    }
}
