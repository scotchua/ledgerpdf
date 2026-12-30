import Foundation
import CryptoKit
import CoreGraphics

@main
struct ReaderPageLinksVerifier {
    static func main() async throws {
        precondition(CommandLine.arguments.count >= 2, "Pass synthetic links PDF and optional genuine tape PDF")
        let file = URL(fileURLWithPath: CommandLine.arguments[1])
        let reader = try LocalPDF.open(url: file)
        let first = try await reader.pageLinks(on: 0)
        precondition(first.sourceSHA256 == reader.sourceSHA256 && first.pageCount == 4)
        precondition(first.pageIndex == 0 && first.pageLabel == "")
        precondition(first.annotationCount == 9 && first.visited == 9)
        precondition(!first.truncated && first.omitted == 5,
                     "Hidden, external, colliding and ambiguous links must be accounted for")
        precondition(first.rows.map(\.annotationOrdinal) == [0, 2, 3])
        precondition(first.rows.map(\.targetPageIndex) == [3, 0, 3])
        precondition(first.rows.map(\.targetPageLabel) == ["TOTAL", "", "TOTAL"])
        precondition(first.rows.map(\.targetMode) == ["XYZ", "FitR", "XYZ"])
        precondition(first.rows.map(\.contents) == ["Review total", "Same-page detail", "Review total"])
        precondition(first.rows[0].id != first.rows[2].id &&
                     first.rows[0].target == first.rows[2].target,
                     "Distinct saved annotations to the same target were conflated")
        precondition(first.rows[0].rawRect == CGRect(x: 64, y: 620, width: 196, height: 30))
        precondition(first.rows[2].rect == CGRect(x: 430, y: 120, width: 120, height: 35))
        precondition(first.rows.allSatisfy {
            (0...100).contains($0.sourceAcrossPercent) &&
            (0...100).contains($0.sourceDownPercent)
        }, "Source display position was not derived from the verified snapshot")
        precondition(first.containsExact(first.rows[0]))
        let from = NavigationViewport(pageIndex: 0, center: CGPoint(x: 480, y: 130), relativeZoom: 2.25)
        precondition(reader.go(toPageLink: first.rows[1], in: first, from: from)?.pageIndex == 0)
        precondition(reader.currentTarget.anchor == .fitRect(CGRect(x: 70, y: 300, width: 120, height: 50)))
        precondition(reader.back()?.anchor == .viewport(center: from.center, relativeZoom: 2.25),
                     "Same-page link did not preserve measured Back viewport")
        precondition(reader.go(toPageLink: first.rows[2], in: first, from: from)?.pageIndex == 3)
        precondition(reader.back()?.pageIndex == 0)
        precondition(reader.go(toPageLink: first.rows[0], in: first,
                              from: NavigationViewport(pageIndex: 3, center: from.center,
                                                       relativeZoom: from.relativeZoom)) == nil,
                     "A stale viewport was accepted")
        precondition(!reader.canGoBack)
        let rotated = try await reader.pageLinks(on: 2)
        precondition(rotated.pageLabel == "同" && rotated.rows.map(\.annotationOrdinal) == [0, 1])
        precondition(rotated.rows[0].rawRect == CGRect(x: 40, y: 120, width: 60, height: 30))
        precondition(rotated.rows[0].rect == CGRect(x: 50, y: 120, width: 50, height: 30))
        precondition(rotated.rows.map(\.targetPageLabel) == ["同", "同"])
        precondition(rotated.rows.map(\.targetMode) == ["XYZ", "FitH"])
        do {
            _ = try await reader.pageLinks(on: 4)
            preconditionFailure("Nonexistent page was listed")
        } catch ReaderPageLinkError.invalidPage { /* expected */ }
        let changed = try Data(contentsOf: file) + Data("\n% alternate revision\n".utf8)
        let changedSHA = SHA256.hash(data: changed).map { String(format: "%02x", $0) }.joined()
        do {
            _ = try ReaderPageLinkIndex.read(snapshot: changed,
                sourceSHA256: reader.sourceSHA256, pageIndex: 0)
            preconditionFailure("Stale snapshot hash was accepted")
        } catch ReaderPageLinkError.sourceChanged { /* expected */ }
        let other = try ReaderPageLinkIndex.read(snapshot: changed,
            sourceSHA256: changedSHA, pageIndex: 0)
        precondition(!first.containsExact(other.rows[0]) &&
                     reader.go(toPageLink: other.rows[0], in: other, from: from) == nil,
                     "An otherwise identical row from another source revision was accepted")

        let oversized = URL(fileURLWithPath: file.path + ".many.pdf")
        if FileManager.default.fileExists(atPath: oversized.path) {
            let bytes = try Data(contentsOf: oversized)
            let sha = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            let capped = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 0)
            precondition(capped.annotationCount == 513 && capped.visited == 0 &&
                         capped.rows.isEmpty && capped.truncated,
                         "Oversized annotation arrays must remain explicitly unread")
        }
        let untrusted = URL(fileURLWithPath: file.path + ".untrusted.pdf")
        if FileManager.default.fileExists(atPath: untrusted.path) {
            let bytes = try Data(contentsOf: untrusted)
            let sha = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            let safe = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 0)
            precondition(safe.rows.map(\.annotationOrdinal) == [0, 2, 3])
            precondition(safe.rows.map(\.contents) == [nil, "Same-page detail", nil],
                         "Bidi and oversized saved Contents leaked into list captions")
        }
        let malformed = URL(fileURLWithPath: file.path + ".malformed.pdf")
        if FileManager.default.fileExists(atPath: malformed.path) {
            let bytes = try Data(contentsOf: malformed)
            let sha = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            let unread = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 3)
            precondition(unread.rows.isEmpty && unread.visited == 0 && unread.truncated,
                         "A malformed Annots value must not look like an empty page")
        }
        let overlaps = URL(fileURLWithPath: file.path + ".overlap.pdf")
        if FileManager.default.fileExists(atPath: overlaps.path) {
            let bytes = try Data(contentsOf: overlaps)
            let sha = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            let checked = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 0)
            precondition(checked.annotationCount == 12 && checked.visited == 12 &&
                         checked.rows.isEmpty && checked.omitted == 10,
                         "Partly overlapping URI, widget or /AA link was selectable")
        }
        let passive = URL(fileURLWithPath: file.path + ".passive.pdf")
        if FileManager.default.fileExists(atPath: passive.path) {
            let bytes = try Data(contentsOf: passive)
            let sha = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            let checked = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 0)
            precondition(checked.annotationCount == 13 && checked.visited == 13 &&
                         checked.rows.map(\.annotationOrdinal) == [0, 2, 3] &&
                         checked.omitted == 6 && !checked.truncated,
                         "Null, zero-area widget, passive Highlight, or edge contact hid a safe link")
        }
        let unknown = URL(fileURLWithPath: file.path + ".unknown.pdf")
        if FileManager.default.fileExists(atPath: unknown.path) {
            let bytes = try Data(contentsOf: unknown)
            let sha = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            let checked = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 0)
            precondition(checked.rows.isEmpty && checked.truncated && checked.omitted == 8,
                         "Malformed potentially actionable annotation was silently ignored")
        }
        let flags = URL(fileURLWithPath: file.path + ".flags.pdf")
        if FileManager.default.fileExists(atPath: flags.path) {
            let bytes = try Data(contentsOf: flags)
            let sha = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            let checked = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 0)
            precondition(checked.rows.map(\.annotationOrdinal) == [3] &&
                         checked.omitted == 9 && !checked.truncated,
                         "Invisible/NoView competitor must block; Hidden must not")
        }
        let badWidget = URL(fileURLWithPath: file.path + ".badwidget.pdf")
        if FileManager.default.fileExists(atPath: badWidget.path) {
            let bytes = try Data(contentsOf: badWidget)
            let sha = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            let checked = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 0)
            precondition(checked.rows.isEmpty && checked.truncated && checked.omitted == 8,
                         "Malformed Widget footprint was silently ignored")
        }
        let corners = URL(fileURLWithPath: file.path + ".corners.pdf")
        if FileManager.default.fileExists(atPath: corners.path) {
            let bytes = try Data(contentsOf: corners)
            let sha = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            let checked = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 3)
            precondition(checked.rows.map(\.annotationOrdinal) == [0, 1, 2, 3, 4, 5, 6] &&
                         checked.rows.map(\.targetMode) ==
                            ["XYZ", "XYZ", "XYZ", "XYZ", "FitH", "FitV", "FitR"],
                         "An inclusive visual CropBox corner was refused")
            let rotatedCorner = try ReaderPageLinkIndex.read(snapshot: bytes,
                sourceSHA256: sha, pageIndex: 2)
            precondition(rotatedCorner.rows.last?.annotationOrdinal == 2 &&
                         rotatedCorner.rows.last?.target.point == CGPoint(x: 500, y: 700),
                         "The rotated cropped page corner was refused")
        }

        if CommandLine.arguments.count >= 3 {
            let tapeFile = URL(fileURLWithPath: CommandLine.arguments[2])
            let tape = try LocalPDF.open(url: tapeFile)
            precondition(tape.sourceSHA256 == "8259ce008707fa76a185f2d4ccec8b78e11c408f96072d3e0e0a06faabfc4e6e",
                         "Genuine tape fixture bytes changed")
            precondition(tape.pageCount == 2)
            let report = try await tape.pageLinks(on: 1)
            precondition(report.sourceSHA256 == tape.sourceSHA256 && !report.truncated && report.omitted == 0)
            precondition(report.rows.map(\.annotationOrdinal) == [0, 1, 2])
            precondition(report.rows.map(\.targetPageIndex) == [1, 1, 0])
            precondition(report.rows.allSatisfy { $0.targetMode == "FitR" })
            let stated = report.rows.filter { $0.targetMode == "FitR" && $0.targetPageIndex == 0 }
            precondition(stated.count == 1, "The genuine saved stated-total FitR link is missing")
            let area: CGRect
            if case .fitRect(let rect) = stated[0].target.anchor { area = rect }
            else { preconditionFailure("Stated-total target was not FitR") }
            precondition(area.contains(CGPoint(x: 470, y: 650)))
            precondition(!area.contains(CGPoint(x: 470, y: 596)))
            print("genuine LedgerPDF tape links: \(report.rows.count) selected native rows, " +
                  "stated ordinal \(stated[0].annotationOrdinal), /FitR source identity PASS")
        }
        print("PASS ReaderPageLinks: physical ordinals, duplicate destinations, safe omissions, crop/rotation, exact Back and source revision")
    }
}
