import Foundation

@main
struct PageLabelVerifier {
    static func main() throws {
        let folder = URL(fileURLWithPath: CommandLine.arguments[1])
        func read(_ name: String, limit: Int = 5_000) throws -> ReaderPageLabelIndex {
            try ReaderPageLabelIndex.read(snapshot: Data(contentsOf: folder.appendingPathComponent(name + ".pdf")),
                                          sourceSHA256: "fixture", limit: limit)
        }
        let plain = try read("no-labels")
        precondition(!plain.hasOriginalLabels && plain.rows.isEmpty)
        let result = try read("labels")
        func numbers(_ query: String, blank: Bool = false) -> [Int] {
            result.matches(query, blanksOnly: blank).map { $0.pageIndex + 1 }
        }
        precondition(result.pageCount == 16 && result.visited == 16)
        precondition(numbers("5").prefix(2).elementsEqual([7, 15]) && !numbers("5").contains(5))
        // PDFKit versions disagree about repeated prefix-only labels after the last range.
        // Show it only when the displayed label and the saved number tree agree.
        let final = result.rows.last?.pageIndex == 15
        precondition(result.omitted == (final ? 0 : 1) && numbers("") == Array(1...(final ? 16 : 15)))
        precondition(numbers("5") == (final ? [7, 15, 16] : [7, 15]) && numbers("", blank: true) == [5])
        precondition(numbers(" ") == [6] && numbers("é") == [8, 9])
        precondition(numbers("i") == [1] && numbers("I").isEmpty && numbers("1") == [3])
        precondition(numbers("AA") == [12] && numbers("WP-7") == [13])
        precondition(ReaderPageLabel.display("A\u{202e}-1") == "A[U+202E]-1")
        precondition(ReaderPageLabel.display("(blank)") != ReaderPageLabel.display(""))
        precondition(ReaderPageLabel.display("[U+202E]") != ReaderPageLabel.display("\u{202e}"))
        precondition(ReaderPageLabel.display("A\u{a0}B\u{fe0f}") == "A[U+00A0]B[U+FE0F]")
        let partial = try read("labels", limit: 8)
        precondition(partial.visited == 8 && partial.pageCount == 16 && partial.rows.count == 8)
        do {
            _ = try read("malformed")
            preconditionFailure("Inconsistent number-tree limits must not provide a target")
        } catch { }
        print("iPad page-label index, duplicate/blank/Unicode, number styles, scan bounds, malformed table: PASS")
    }
}
