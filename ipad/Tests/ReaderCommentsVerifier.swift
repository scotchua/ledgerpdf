import CoreGraphics
import CryptoKit
import Foundation
import PDFKit

@main
struct ReaderCommentsVerifier {
    static func digest(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    static func read(_ path: String) throws -> (Data, ReaderCommentIndex) {
        let data = try Data(contentsOf: URL(fileURLWithPath: path))
        return (data, try ReaderCommentIndex.read(snapshot: data, sourceSHA256: digest(data)))
    }

    static func main() async throws {
        precondition(CommandLine.arguments.count == 2)
        let path = CommandLine.arguments[1]
        let (source, index) = try read(path)
        precondition(index.pageCount == 3 && index.rows.count == 7 &&
                     index.sourceSHA256 == digest(source) && !index.omissions.truncated)
        precondition(index.omissions.hidden == 1 && index.omissions.unsupported == 4 &&
                     index.omissions.invalid == 3 && index.omissions.noPlainText == 1)
        let rows = index.rows
        precondition(rows.map(\.id) == ["0:0", "0:1", "1:0", "1:1", "1:2", "2:0", "2:1"])
        precondition(rows[0].text == "Review this amount" && rows[1].text == rows[0].text &&
                     rows[2].text == rows[0].text && rows[0].author == "Pat" &&
                     rows[0].pageLabel == "同" && rows[2].pageLabel == "同")
        precondition(rows[0].rect == CGRect(x: 100, y: 500, width: 24, height: 24) &&
                     rows[1].rect == CGRect(x: 140, y: 500, width: 24, height: 24) &&
                     rows[2].rect == rows[0].rect)
        precondition(rows[0].kind == .text && rows[0].title == "Note" &&
                     rows[3].kind == .highlight && rows[4].kind == .strikeOut &&
                     rows[5].kind == .underline && rows[6].kind == .squiggly)
        precondition(rows[3].text == "Résumé 同 ₹\u{202E}AB" && rows[3].author == "Zoë" &&
                     rows[3].rect == CGRect(x: 200, y: 400, width: 160, height: 20))
        precondition(rows[5].pageIndex == 2 && rows[5].pageLabel == "ROT" &&
                     rows[5].rect == CGRect(x: 210, y: 400, width: 170, height: 20))
        precondition(index.containsExact(rows[0]) && index.containsExact(rows[1]))
        let forged = ReaderPDFComment(sourceSHA256: rows[0].sourceSHA256,
            pageIndex: rows[0].pageIndex, annotationIndex: rows[0].annotationIndex,
            pageLabel: rows[0].pageLabel, kind: rows[0].kind, text: rows[0].text,
            author: rows[0].author, rect: rows[1].rect)
        precondition(!index.containsExact(forged))
        let stale = ReaderPDFComment(sourceSHA256: String(repeating: "0", count: 64),
            pageIndex: rows[0].pageIndex, annotationIndex: rows[0].annotationIndex,
            pageLabel: rows[0].pageLabel, kind: rows[0].kind, text: rows[0].text,
            author: rows[0].author, rect: rows[0].rect)
        precondition(!index.containsExact(stale))
        do {
            _ = try ReaderCommentIndex.read(snapshot: source,
                sourceSHA256: String(repeating: "0", count: 64))
            preconditionFailure("A stale snapshot was accepted")
        } catch ReaderCommentError.staleSnapshot {}

        let (_, empty) = try read(path + ".empty.pdf")
        precondition(empty.rows.isEmpty && empty.omissions.knownCount == 0 &&
                     !empty.omissions.truncated)
        let (_, limited) = try read(path + ".limits.pdf")
        precondition(limited.rows.count == 1_005 && limited.omissions.overLimit == 2 &&
                     limited.omissions.truncated)
        let (_, overText) = try read(path + ".overtext.pdf")
        let (_, shared) = try read(path + ".shared.pdf")
        precondition(shared.rows.map(\.id) == ["1:0"] && shared.omissions.invalid == 4 &&
                     !shared.omissions.truncated && shared.rows[0].text == "One physical note")
        let (_, compressed) = try read(path + ".shared-compressed.pdf")
        precondition(compressed.rows.map(\.id) == ["1:0"] && compressed.omissions.invalid == 4)
        precondition(overText.rows.count == 7 && overText.omissions.overLimit == 1 &&
                     !overText.omissions.truncated)
        let (_, userUnit) = try read(path + ".userunit.pdf")
        precondition(userUnit.rows.count == 5 && userUnit.omissions.unsupported == 7 &&
                     userUnit.omissions.invalid == 2)

        let noteSource = try Data(contentsOf: URL(fileURLWithPath: path + ".note-source.pdf"))
        let note = try PDFNoteCopy.make(snapshot: noteSource, pageIndex: 0,
                                        point: CGPoint(x: 200, y: 500),
                                        contents: "Saved native note 同")
        let saved = try ReaderCommentIndex.read(snapshot: note.data,
                                                 sourceSHA256: note.outputSHA256)
        precondition(saved.rows.count == 1 && saved.rows[0].kind == .text &&
                     saved.rows[0].text == "Saved native note 同" &&
                     saved.rows[0].rect == note.rect && saved.containsExact(saved.rows[0]))
        try note.data.write(to: URL(fileURLWithPath: path + ".saved-note.pdf"))

        let cancelled = Task { () -> Bool in
            withUnsafeCurrentTask { $0?.cancel() }
            do {
                _ = try ReaderCommentIndex.read(snapshot: source, sourceSHA256: digest(source))
                return false
            } catch is CancellationError { return true }
            catch { return false }
        }
        let wasCancelled = await cancelled.value
        precondition(wasCancelled, "Cancellation was ignored before raw PDF parsing")
        let afterSource = try Data(contentsOf: URL(fileURLWithPath: path))
        precondition(afterSource == source,
                     "Read-only indexing changed the source")
        print("ReaderCommentsVerifier passed: 7 physical comments, bounded omissions, native saved note")
    }
}
