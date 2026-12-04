import Foundation

@main
struct CheckOfflineFind {
    static func main() throws {
        let source = URL(fileURLWithPath: CommandLine.arguments[1])
        let bytes = try Data(contentsOf: source)
        let worker = try OfflinePDFSearchWorker(snapshot: bytes)
        let opened = try LocalPDF.open(url: source)
        let handoffDone = DispatchSemaphore(value: 0)
        var handedOff: Result<OfflinePDFSearchWorker, Error>?
        opened.makeOfflineSearchWorker { result in
            handedOff = result
            handoffDone.signal()
        }
        assert(handoffDone.wait(timeout: .now() + 10) == .success)
        let handedOffWorker = try handedOff!.get()
        assert(handedOffWorker.sourceSHA256 == worker.sourceSHA256,
               "LocalPDF search handoff did not use exact opened bytes")
        func search(_ query: String, limits: OfflineFindLimits = .init()) throws -> OfflineFindReport {
            let done = DispatchSemaphore(value: 0)
            var outcome: Result<OfflineFindReport, Error>?
            worker.search(query, limits: limits) { result in
                outcome = result
                done.signal()
            }
            guard done.wait(timeout: .now() + 20) == .success, let outcome else {
                fatalError("Offline search did not complete")
            }
            return try outcome.get()
        }
        let report = try search("February receipt")
        assert(report.pageCount == 7)
        assert(report.pagesVisited == 7)
        assert(report.matches.count == 4)
        assert(report.pagesWithoutNativeText == [4, 5])
        assert(!report.truncated && !report.cancelled)
        assert(report.matches.map(\.physicalPageNumber) == [1, 1, 2, 3])
        assert(report.matches.map(\.isSavedOCR) == [false, false, false, true])
        assert(report.matches.map(\.logicalPageLabel) == ["A", "A", "A", "C"])
        assert(Set(report.matches.map(\.id)).count == 4)
        assert(report.matches.allSatisfy { !$0.snippet.isEmpty && $0.snippet.count <= 162 })
        assert(report.matches[0].snippet.contains("alpha"))
        assert(!report.matches[0].snippet.contains("beta"))
        assert(report.matches[1].snippet.contains("beta"))
        assert(!report.matches[1].snippet.contains("alpha"))
        for hit in report.matches {
            assert(hit.sourceSHA256 == worker.sourceSHA256)
            assert(!hit.lineRects.isEmpty)
            for rect in hit.lineRects {
                assert(rect.x >= 0 && rect.y >= 0 && rect.width > 0 && rect.height > 0)
                assert(rect.x + rect.width <= 1.000001 && rect.y + rect.height <= 1.000001)
            }
        }
        let ninety = report.matches[2].lineRects[0]
        let twoSeventy = report.matches[3].lineRects[0]
        print("90-degree normalized:", ninety)
        print("270-degree normalized:", twoSeventy)
        assert(ninety.x < 0.5 && ninety.y < 0.5)
        assert(twoSeventy.x > 0.5 && twoSeventy.y > 0.5)
        let repeatReport = try search("February receipt")
        assert(report.matches.map(\.id) == repeatReport.matches.map(\.id))
        let cap = try search("February receipt", limits: .init(maxMatches: 2))
        assert(cap.matches.count == 2 && cap.hitCountLowerBound == 2 && cap.truncated)
        let examinedCap = try search("February receipt",
                                     limits: .init(maxMatches: 500, maxExaminedOccurrences: 3))
        assert(examinedCap.matches.count == 3 && examinedCap.truncated)
        let pages = try search("February receipt", limits: .init(maxPages: 2))
        assert(pages.pagesVisited == 2 && pages.matches.count == 3 && pages.truncated)
        let absent = try search("no such text")
        assert(absent.matches.isEmpty && absent.pagesWithoutNativeText == [4, 5] && !absent.truncated)
        let tooMuch = try search("February receipt", limits: .init(maxCharactersPerPage: 10))
        assert(tooMuch.matches.isEmpty && tooMuch.pagesSkippedForTextLimit == [1, 2, 3, 6, 7])
        assert(tooMuch.truncated)
        let offcrop = try search("needle")
        assert(offcrop.matches.isEmpty && offcrop.pagesWithoutNativeText == [4, 5])
        let integerAmount = try search("100")
        assert(integerAmount.matches.count == 6)
        assert(integerAmount.matches.allSatisfy { $0.physicalPageNumber == 6 })
        assert(integerAmount.matches.contains { $0.snippet.contains("Standalone 100") })
        assert(integerAmount.matches.contains { $0.snippet.contains("Currency $100") })
        assert(integerAmount.matches.contains { $0.snippet.contains("Sentence 100.") })
        assert(integerAmount.matches.contains { $0.snippet.contains("Clause 100, then") })
        assert(integerAmount.matches.contains { $0.snippet.contains("Minus -100") })
        assert(integerAmount.matches.contains { $0.snippet.contains("Plus +100") })
        assert(!integerAmount.matches.contains { $0.snippet.contains("Tax 100.25") })
        assert(!integerAmount.matches.contains { $0.snippet.contains("Invoice 1,100,000") })
        assert(!integerAmount.matches.contains { $0.snippet.contains("Parentheses (1,100)") })
        let decimalAmount = try search("100.25")
        let commaAmount = try search("1,100,000")
        assert(decimalAmount.matches.count == 1)
        assert(commaAmount.matches.count == 1)
        let groupedAmount = try search("1,100")
        assert(groupedAmount.matches.count == 1)
        assert(groupedAmount.matches[0].snippet.contains("(1,100)"))
        let explicitCurrency = try search("$100")
        let explicitSigned = try search("-100")
        let explicitParentheses = try search("(1,100)")
        assert(explicitCurrency.matches.count == 1 &&
               explicitCurrency.matches[0].snippet.contains("Currency $100"))
        assert(explicitSigned.matches.count == 1 &&
               explicitSigned.matches[0].snippet.contains("Minus -100"))
        assert(explicitParentheses.matches.count == 1)
        let phrase = try search("Cross line")
        assert(phrase.matches.count == 1)
        assert(phrase.matches[0].physicalPageNumber == 7)
        assert(phrase.matches[0].lineRects.count == 2)
        let nbspPhrase = try search("April receipt")
        assert(nbspPhrase.matches.count == 1)
        // The worker is serial: hold an earlier completion, queue a second
        // search, cancel it, and verify no page is visited after the release.
        let firstEntered = DispatchSemaphore(value: 0)
        let releaseFirst = DispatchSemaphore(value: 0)
        let secondDone = DispatchSemaphore(value: 0)
        var cancelledOutcome: Result<OfflineFindReport, Error>?
        worker.search("first") { _ in
            firstEntered.signal()
            releaseFirst.wait()
        }
        assert(firstEntered.wait(timeout: .now() + 10) == .success)
        let cancellation = worker.search("February receipt") { result in
            cancelledOutcome = result
            secondDone.signal()
        }
        cancellation.cancel()
        releaseFirst.signal()
        assert(secondDone.wait(timeout: .now() + 10) == .success)
        let cancelled = try cancelledOutcome!.get()
        assert(cancelled.cancelled && cancelled.pageCount == 0 &&
               cancelled.pagesVisited == 0 && cancelled.matches.isEmpty)
        print("Offline PDF Find model: duplicate identity, labels, rotations, caps and blank-page feedback OK")
    }
}
