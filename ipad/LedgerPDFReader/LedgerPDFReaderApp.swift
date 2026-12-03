import SwiftUI

@main
struct LedgerPDFReaderApp: App {
    var body: some Scene {
        WindowGroup {
            #if DEBUG
            let fixtures = [
                ("--reader-ui-fixture", "ledgerpdf-reader-test.pdf"),
                ("--reader-page-links-fixture", "ledgerpdf-page-links-test.pdf"),
                ("--reader-tape-links-fixture", "ledgerpdf-tape-links-test.pdf"),
                ("--reader-comments-fixture", "ledgerpdf-comments-test.pdf"),
                ("--reader-comments-empty-fixture", "ledgerpdf-comments-empty.pdf"),
                ("--reader-comments-note-fixture", "ledgerpdf-comments-note.pdf"),
                ("--reader-ink-fixture", "ledgerpdf-ink-test.pdf"),
                ("--reader-ink-protected-fixture", "ledgerpdf-note-protected-test.pdf"),
                ("--reader-find-fixture", "ledgerpdf-find-test.pdf"),
                ("--reader-outline-fixture", "ledgerpdf-outline-test.pdf"),
                ("--reader-highlight-fixture", "ledgerpdf-highlight-test.pdf"),
                ("--reader-note-fixture", "ledgerpdf-note-test.pdf"),
                ("--reader-note-protected-fixture", "ledgerpdf-note-protected-test.pdf"),
                ("--reader-note-source-change-fixture", "ledgerpdf-note-change-test.pdf")
            ]
            if let (argument, filename) = fixtures.first(where: { ProcessInfo.processInfo.arguments.contains($0.0) }) {
                let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
                ReaderView(initialDocument: folder.appendingPathComponent(filename),
                           noteTestDestination: argument.hasPrefix("--reader-note-") || argument.hasPrefix("--reader-ink-") || argument == "--reader-highlight-fixture" ? folder : nil,
                           noteTestSourceChangeOnSave: argument == "--reader-note-source-change-fixture")
            } else {
                ReaderView()
            }
            #else
            ReaderView()
            #endif
        }
    }
}
