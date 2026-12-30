import Foundation
import CoreGraphics

/// Headless check of the footing register reader. Compile it with the app's
/// LocalPDF, ReaderFootingExceptions and FootingStrictJSON sources, then pass the
/// directory written by `make_footing_fixture.py`. No UI or Simulator is used.
@main
struct ReaderFootingVerifier {
    static func main() async throws {
        precondition(CommandLine.arguments.count >= 2, "Pass the directory written by make_footing_fixture.py")
        let directory = URL(fileURLWithPath: CommandLine.arguments[1])
        func open(_ name: String) throws -> LocalPDF {
            try LocalPDF.open(url: directory.appendingPathComponent(name))
        }
        try verifyStrictJSON()

        let reader = try open("ledgerpdf-footing-test.pdf")
        let report = try await reader.footingExceptions()
        precondition(report.sourceSHA256 == reader.sourceSHA256 && report.pageCount == 4)
        precondition(report.conclusion == .outstanding)
        precondition(report.rows.map(\.findingID) == ["fx_1", "fx_2"])
        let live = report.rows[0]
        let removed = report.rows[1]
        precondition(live.location == .live(pageIndex: 2) && live.navigable,
                     "pg_target must resolve by array position, not by its source index")
        precondition(live.followUps.count == 1 && live.detail.contains("$250.00"))
        precondition(removed.location == .removed(pageNumber: 2, label: "B") && !removed.navigable,
                     "The removed finding keeps its history and has no destination")
        precondition(report.containsExact(live) && report.containsExact(removed))

        let viewport = NavigationViewport(pageIndex: 0, center: CGPoint(x: 306, y: 396), relativeZoom: 1.5)
        precondition(reader.go(toFootingException: removed, in: report, from: viewport) == nil)
        precondition(reader.currentPageIndex == 0 && !reader.canGoBack, "A removed row must not move or record history")
        let forged = ReaderFootingRow(
            key: live.key, ordinal: live.ordinal, findingID: live.findingID, detail: live.detail,
            author: live.author, actor: live.actor, run: live.run, created: live.created,
            followUps: live.followUps, location: .live(pageIndex: 1), navigable: true)
        precondition(!report.containsExact(forged))
        precondition(reader.go(toFootingException: forged, in: report, from: viewport) == nil && !reader.canGoBack)
        precondition(reader.go(toFootingException: live, in: report,
                               from: NavigationViewport(pageIndex: 3, center: viewport.center,
                                                        relativeZoom: 1.5)) == nil,
                     "A stale viewport was accepted")
        precondition(reader.go(toFootingException: live, in: report, from: viewport)?.pageIndex == 2)
        precondition(reader.back()?.anchor == .viewport(center: viewport.center, relativeZoom: 1.5))
        precondition(reader.currentPageIndex == 0)

        let changed = try Data(contentsOf: directory.appendingPathComponent("ledgerpdf-footing-test.pdf"))
            + Data("\n% alternate revision\n".utf8)
        do {
            _ = try ReaderFootingReader.read(snapshot: changed, sourceSHA256: reader.sourceSHA256)
            preconditionFailure("A changed snapshot was accepted")
        } catch ReaderFootingError.sourceChanged { /* expected */ }

        let empty = try await open("ledgerpdf-footing-empty.pdf").footingExceptions()
        precondition(empty.conclusion == .clean && empty.rows.isEmpty)
        for name in ["ledgerpdf-footing-omitted.pdf", "ledgerpdf-footing-corrupt.pdf",
                     "ledgerpdf-footing-conflict.pdf", "ledgerpdf-footing-short-map.pdf",
                     "ledgerpdf-footing-duplicate-id.pdf", "ledgerpdf-footing-empty-id.pdf",
                     "ledgerpdf-footing-noncanonical.pdf"] {
            let declined = try await open(name).footingExceptions()
            precondition(declined.conclusion == .cannotConfirm && declined.rows.isEmpty, name)
        }
        for name in ["size-negative", "size-mismatch", "plain-size-mismatch", "size-string", "array-filter", "decode-params"] {
            let declined = try await open("ledgerpdf-footing-\(name).pdf").footingExceptions()
            precondition(declined.conclusion == .cannotConfirm && declined.rows.isEmpty, name)
        }
        for name in ["plain", "size-absent", "duplicate-open"] {
            let result = try await open("ledgerpdf-footing-\(name).pdf").footingExceptions()
            precondition(result.conclusion == .outstanding && result.rows.count == 2, name)
            precondition(result.rows[0].detail.contains("$250.00") && result.rows[0].navigable == (name != "duplicate-open"))
            precondition(!result.rows[1].navigable)
        }
        // The absent-Size carrier fits in 900 bytes compressed but exceeds that size decoded.
        let small = try Data(contentsOf: directory.appendingPathComponent("ledgerpdf-footing-size-absent.pdf"))
        func mustDecline(_ snapshot: Data, limit: Int) throws {
            let bounded = try PDFBoundedAttachmentReader(snapshot: snapshot, limit: limit)
            do {
                _ = try bounded.bytes(at: [.key("Names"), .key("EmbeddedFiles"), .key("Names"), .index(1)],
                                      named: ReaderFootingReader.carrierName)
                preconditionFailure("Accepted an attachment above the supplied limit")
            } catch PDFNoteCopyError.unsupported { /* expected */ }
        }
        try mustDecline(small, limit: 900) // decoded output exceeds the cap
        try mustDecline(small, limit: 16) // encoded input exceeds the cap
        let valid = try Data(contentsOf: directory.appendingPathComponent("ledgerpdf-footing-test.pdf"))
        try mustDecline(valid, limit: 900) // declared Size exceeds the cap
        precondition(!PDFNoteCopy.checkEligibility(snapshot: valid).eligible)
        if CommandLine.arguments.count >= 3 {
            let data = try Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[2]))
            let result = try ReaderFootingReader.read(snapshot: data, sourceSHA256: ReaderFootingReader.digestHex(data))
            precondition(result.pageCount == 10_000 && result.conclusion == .outstanding && result.rows.count == 2_000)
            precondition(result.rows.allSatisfy { $0.navigable && $0.followUps.count == 1 })
            print("Verified 10,000 physical pages and 2,000 navigable findings")
        }
        if CommandLine.arguments.count == 6 {
            let noted = try await LocalPDF.open(url: URL(fileURLWithPath: CommandLine.arguments[3])).footingExceptions()
            precondition(noted.conclusion == .noSession && noted.rows.isEmpty)
            let appended = try await LocalPDF.open(url: URL(fileURLWithPath: CommandLine.arguments[4])).footingExceptions()
            precondition(appended.conclusion == .cannotConfirm && appended.rows.isEmpty &&
                         appended.notices.contains { $0.contains("fresh editable export") })
            let exported = try await LocalPDF.open(url: URL(fileURLWithPath: CommandLine.arguments[5])).footingExceptions()
            precondition(exported.conclusion == .outstanding && exported.rows.count == 2)
            print("Verified ordinary note copy, incremental binder and desktop export from an object-stream source")
        }
        let fallback = try await open("ledgerpdf-footing-fallback.pdf").footingExceptions()
        precondition(fallback.conclusion == .outstanding && fallback.rows.count == 2 &&
                     fallback.rows[0].navigable && !fallback.notices.isEmpty)
        let geometry = try await open("ledgerpdf-footing-geometry.pdf").footingExceptions()
        precondition(geometry.conclusion == .outstanding && geometry.rows.count == 2 &&
                     geometry.rows.allSatisfy { !$0.navigable }, "Moved pages must not be navigated to")
        let ordinary = try await open("ledgerpdf-footing-ordinary.pdf").footingExceptions()
        precondition(ordinary.conclusion == .noSession && ordinary.rows.isEmpty)
        try await verifyPageIdentity(in: directory, viewport: viewport)
        print("ReaderFootingVerifier passed")
    }

    static func verifyPageIdentity(in directory: URL, viewport: NavigationViewport) async throws {
        func open(_ variant: String) throws -> LocalPDF {
            try LocalPDF.open(url: directory.appendingPathComponent("ledgerpdf-footing-\(variant).pdf"))
        }
        for variant in ["same-size-swap", "missing-stamp", "nonstring-stamp", "foreign-stamp", "duplicate-stamp",
                        "insert-page", "delete-page", "legacy-no-token"] {
            let reader = try open(variant)
            let result = try await reader.footingExceptions()
            precondition(result.conclusion == .outstanding && result.rows.map(\.findingID) == ["fx_1", "fx_2"], variant)
            precondition(result.rows[0].detail.contains("$250.00") && result.rows[0].followUps.count == 1, variant)
            precondition(result.rows.allSatisfy { !$0.navigable }, "Unverified page stamps allowed a jump: \(variant)")
            precondition(reader.go(toFootingException: result.rows[0], in: result, from: viewport) == nil, variant)
            precondition(reader.currentPageIndex == 0 && !reader.canGoBack, variant)
        }
        for variant in ["same-size-swap-empty", "legacy-no-token-empty", "token-conflict", "evidence-conflict", "future-format"] {
            let result = try await open(variant).footingExceptions()
            precondition(result.conclusion == .cannotConfirm && result.rows.isEmpty, variant)
            if variant.hasSuffix("-conflict") {
                precondition(result.notices.contains { $0.contains("disagree") }, variant)
            }
        }
        for variant in ["only-document", "only-page"] {
            let result = try await open(variant).footingExceptions()
            precondition(result.conclusion == .outstanding && result.rows.count == 2, variant)
            precondition(result.rows[0].location == .live(pageIndex: 2) && result.rows[0].navigable, variant)
            precondition(!result.rows[1].navigable, variant)
        }
        print("Verified saved page stamps, conflicting and surviving carriers, and unsupported format")
    }

    static func verifyStrictJSON() throws {
        let text = #"{"a":1.0,"b":"é😀","c":[1e-05,250,-0],"d":{"x":null}}"#
        let document = try StrictJSONParser.parse(Array(text.utf8))
        // Only the session member must have the writer's compact, sorted,
        // ASCII-escaped spelling for this reader to hash the original bytes.
        func native(_ member: String) throws -> Bool {
            try StrictJSONParser.parse(Array(("{ \"session\" : " + member + " }").utf8)).nativeSessionEncoding
        }
        let canonical = try native(#"{"a":"\u00eb","b":[null,1e-05,250.0]}"#)
        precondition(canonical)
        let numbers = try native("[1e+16,1.5e+16,1.8014398509481984e+16,0.0001,1e-05,5e-324,-0.0]")
        precondition(numbers)
        for member in [#"{"b":1,"a":2}"#, #"{"a": 0}"#, #"{"a":"ë"}"#, #"{"a":"\u00EB"}"#,
                       #"{"a":"\u0061"}"#, #"{"a":"\/"}"#, #"{"a":1.00}"#, #"{"a":-0}"#,
                       #"{"a":"\u0022"}"#, #"{"a":"\u0008"}"#, "{\"a\":\"\u{7f}\"}",
                       #"[1 ,2]"#, #"[1 ]"#, #"[1E-05]"#] {
            let accepted = try native(member)
            precondition(!accepted, "Accepted a non-native spelling in the hashed session")
        }
        let object = document.root.objectValue!
        precondition(object.value("b")?.stringValue == "\u{e9}\u{1F600}")
        precondition(object.value("c")?.arrayValue?.count == 3)
        precondition(object.value("a")?.intValue == nil, "1.0 is a float spelling, not an integer")
        precondition(document.topLevelRanges.map(\.key) == ["a", "b", "c", "d"])
        let range = document.topLevelRanges[0].range
        precondition(String(decoding: Array(text.utf8)[range], as: UTF8.self) == "1.0")
        for bad in [#"{"a":1,"a":2}"#, #"{"a":"\ud800"}"#, #"{"a":NaN}"#, #"{"a":01}"#,
                    #"{"session":{"formatVersion":8,"formatVersion":13}}"#,
                    #"{"a":1} x"#, #"[1]"#, "{\"a\":\"\u{1}\"}"] {
            do {
                _ = try StrictJSONParser.parse(Array(bad.utf8))
                preconditionFailure("Accepted \(bad)")
            } catch is StrictJSONError { /* expected */ }
        }
        precondition(ReaderFootingReader.isUTCDateTime("2026-03-02T15:04:05.250Z"))
        precondition(!ReaderFootingReader.isUTCDateTime("2026-02-30T15:04:05Z"))
        precondition(!ReaderFootingReader.isUTCDateTime("2026-03-02T15:04:05+00:00"))
    }
}
