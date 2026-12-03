import Foundation
import CoreGraphics

@main
struct OfflinePDFOutlineVerifier {
    static func handoff(_ reader: LocalPDF) throws -> OfflineOutlineReport {
        let done = DispatchSemaphore(value: 0)
        var result: Result<OfflinePDFOutlineWorker, Error>?
        reader.makeOfflineOutlineWorker { value in
            result = value
            done.signal()
        }
        precondition(done.wait(timeout: .now() + 30) == .success,
                     "The bounded background outline parse did not complete")
        return try result!.get().report
    }

    static func main() throws {
        precondition(CommandLine.arguments.count == 2)
        let fixture = URL(fileURLWithPath: CommandLine.arguments[1])
        let originalBytes = try Data(contentsOf: fixture)
        let reader = try LocalPDF.open(url: fixture)
        let report = try handoff(reader)
        precondition(report.sourceSHA256 == reader.sourceSHA256)
        precondition(!report.truncated && report.rows.count == 11,
                     "The ordinary hierarchy was lost or capped")
        let rows = report.rows
        precondition(rows[0].title == "Sections" && rows[0].kind == .heading &&
                     rows[0].hasChildren && rows[0].depth == 0)
        precondition(rows[1].title == "Duplicate" && rows[2].title == "Duplicate" &&
                     rows[1].id != rows[2].id && rows[1].depth == 1 && rows[2].depth == 1)
        precondition(rows[1].kind == .destination && rows[1].pageIndex == 1 &&
                     rows[2].kind == .destination && rows[2].pageIndex == 2 &&
                     rows[1].pageLabel == "同" && rows[2].pageLabel == "同")
        precondition(rows[2].target?.anchor == .xyz(left: nil, top: 470))
        precondition(rows[2].target?.point == CGPoint(x: 306, y: 470))
        precondition(rows[3].title == "Rotated crop" && rows[3].pageIndex == 3 &&
                     rows[3].pageLabel == "ROT" &&
                     rows[3].target?.anchor == .xyz(left: 410, top: 560) &&
                     rows[3].target?.point == CGPoint(x: 410, y: 560))
        precondition(reader.page(at: 3)?.rotation == 90 &&
                     reader.page(at: 3)?.cropBox == CGRect(x: 50, y: 100, width: 450, height: 600))
        precondition(rows[4].kind == .destination && rows[4].pageIndex == 4 &&
                     rows[4].target?.anchor == .fitRect(
                        CGRect(x: 400, y: 100, width: 120, height: 130)))
        precondition(rows[5].kind == .destination && rows[5].pageIndex == 0 &&
                     rows[5].pageLabel == "" && rows[5].target?.anchor == .fitHorizontal(top: 600))
        precondition(rows[6].kind == .inert && rows[7].kind == .inert)
        precondition(rows[8].kind == .invalid && rows[9].kind == .invalid &&
                     rows[10].kind == .invalid && report.issueCount == 3)
        precondition(rows[6...10].allSatisfy { $0.target == nil })

        let source = NavigationViewport(pageIndex: 0, center: CGPoint(x: 475, y: 140),
                                        relativeZoom: 3.25)
        precondition(reader.go(toOutline: rows[3], from: source)?.pageIndex == 3)
        precondition(reader.currentTarget.anchor == .xyz(left: 410, top: 560))
        precondition(reader.back()?.anchor == .viewport(center: source.center,
                                                        relativeZoom: source.relativeZoom),
                     "Back lost the measured pan and zoom")
        precondition(reader.go(toOutline: rows[6], from: source) == nil && !reader.canGoBack,
                     "An external action became executable")
        precondition(reader.go(toOutline: rows[3], from: NavigationViewport(
            pageIndex: 1, center: source.center, relativeZoom: source.relativeZoom)) == nil &&
            !reader.canGoBack, "A stale viewport was accepted for outline Back")
        precondition(reader.go(toOutline: rows[3], from: NavigationViewport(
            pageIndex: 0, center: CGPoint(x: CGFloat.nan, y: 140), relativeZoom: 3.25)) == nil &&
            !reader.canGoBack, "A nonfinite viewport was accepted")
        precondition(reader.go(toOutline: rows[5], from: source)?.pageIndex == 0,
                     "A same-page jump was dropped")
        precondition(reader.back()?.anchor == .viewport(center: source.center,
                                                        relativeZoom: source.relativeZoom))
        let afterBytes = try Data(contentsOf: fixture)
        precondition(afterBytes == originalBytes,
                     "Read-only outline navigation changed the source PDF")

        let largeURL = URL(fileURLWithPath: fixture.path + ".large.pdf")
        let large = try LocalPDF.open(url: largeURL)
        let largeReport = try handoff(large)
        precondition(large.pageCount == 330)
        precondition(largeReport.truncated && largeReport.rows.count ==
                     OfflinePDFOutlineWorker.maximumNodes + 1)
        precondition(largeReport.rows.last?.kind == .truncated)
        precondition(largeReport.rows[0].pageIndex == 329 &&
                     largeReport.rows[OfflinePDFOutlineWorker.maximumNodes - 1].pageIndex == 329)
        precondition(large.go(toOutline: rows[3], from: source) == nil,
                     "A retained row navigated a different open PDF")
        precondition(reader.go(toOutline: largeReport.rows[0], from: source) == nil,
                     "An outline row from another PDF was accepted")
        let ambiguous = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".ambiguous.pdf"))
        let ambiguousReport = try handoff(ambiguous)
        precondition(ambiguousReport.rows[3].title == "Rotated crop" &&
                     ambiguousReport.rows[3].kind == .invalid &&
                     ambiguousReport.rows[3].target == nil,
                     "Two named destinations silently selected one page")
        let deep = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".deep.pdf"))
        let deepReport = try handoff(deep)
        precondition(deepReport.truncated && deepReport.rows.last?.kind == .truncated &&
                     deepReport.rows.count == OfflinePDFOutlineWorker.maximumDepth + 1,
                     "Deep outline did not stop with an explicit partial-coverage row")
        precondition(deepReport.rows[OfflinePDFOutlineWorker.maximumDepth - 1].depth ==
                     OfflinePDFOutlineWorker.maximumDepth - 1 &&
                     deepReport.rows.last?.depth == OfflinePDFOutlineWorker.maximumDepth,
                     "Depth cap must count displayed levels, beginning at depth zero")
        let namespace = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".namespace.pdf"))
        let namespaceRows = try handoff(namespace).rows
        precondition(namespaceRows[1].pageIndex == 4 &&
                     namespaceRows[2].pageIndex == 0 &&
                     namespaceRows[3].pageIndex == 3,
                     "String/name namespaces or raw non-UTF8 name-tree bytes aliased")
        let nulName = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".nul-name.pdf"))
        let nulReport = try handoff(nulName)
        precondition(nulReport.truncated &&
                     !nulReport.rows.contains { $0.title == "Blank label" &&
                         $0.kind == .destination },
                     "A C-string prefix of an escaped-NUL PDF name resolved")
        let guarded = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".nul-guard.pdf"))
        let guardedRows = try handoff(guarded).rows
        precondition(guardedRows[5].title == "Blank label" &&
                     guardedRows[5].kind == .invalid,
                     "The conservative escaped-NUL byte guard was not applied")
        let compressedLegacy = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".compressed-legacy.pdf"))
        let compressedRows = try handoff(compressedLegacy).rows
        precondition(compressedRows[1].kind == .destination &&
                     compressedRows[2].kind == .destination &&
                     compressedRows[3].kind == .destination &&
                     compressedRows[5].title == "Blank label" &&
                     compressedRows[5].kind == .invalid,
                     "Compressed object-stream legacy names were misrouted or blocked ordinary navigation")
        let incremental = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".incremental-legacy.pdf"))
        let incrementalRows = try handoff(incremental).rows
        precondition(incrementalRows[1].kind == .destination &&
                     incrementalRows[3].kind == .destination &&
                     incrementalRows[5].kind == .invalid,
                     "Incremental PDF was blocked or its legacy name was guessed")
        let unsafeTitle = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".unsafe-title.pdf"))
        let safeTitle = try handoff(unsafeTitle)
        precondition(safeTitle.rows[0].title == "Section X Control Tail" &&
                     safeTitle.issueCount > report.issueCount,
                     "A bidi, newline or line separator escaped into a displayed title")
        let history = try LocalPDF.open(url: fixture)
        let pageZero = NavigationViewport(pageIndex: 0, center: CGPoint(x: 475, y: 140),
                                          relativeZoom: 2)
        let pageOne = NavigationViewport(pageIndex: 1, center: CGPoint(x: 300, y: 400),
                                         relativeZoom: 2)
        for _ in 0..<150 {
            precondition(history.go(toPage: 1, from: pageZero)?.pageIndex == 1)
            precondition(history.go(toPage: 0, from: pageOne)?.pageIndex == 0)
        }
        for _ in 0..<LocalPDF.maximumBackEntries {
            precondition(history.back() != nil)
        }
        precondition(history.back() == nil && !history.canGoBack,
                     "Ordinary and outline navigation history exceeded its bound")
        print("PASS Offline outline: nested duplicate titles, blank labels, local named/array/legacy targets, inert/invalid actions, crop/rotation, measured Back, cap and document identity")
    }
}
