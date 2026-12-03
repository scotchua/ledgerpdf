import SwiftUI

@main
struct LedgerPDFReaderApp: App {
    var body: some Scene {
        WindowGroup {
            #if DEBUG
            if ProcessInfo.processInfo.arguments.contains("--reader-ui-fixture") ||
                ProcessInfo.processInfo.arguments.contains("--reader-find-fixture") ||
                ProcessInfo.processInfo.arguments.contains("--reader-note-fixture") ||
                ProcessInfo.processInfo.arguments.contains("--reader-note-protected-fixture") ||
                ProcessInfo.processInfo.arguments.contains("--reader-note-source-change-fixture") {
                let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
                let find = ProcessInfo.processInfo.arguments.contains("--reader-find-fixture")
                let note = ProcessInfo.processInfo.arguments.contains("--reader-note-fixture")
                let protectedNote = ProcessInfo.processInfo.arguments.contains("--reader-note-protected-fixture")
                let changedNote = ProcessInfo.processInfo.arguments.contains("--reader-note-source-change-fixture")
                let name = changedNote ? "ledgerpdf-note-change-test.pdf" :
                    (protectedNote ? "ledgerpdf-note-protected-test.pdf" :
                    (note ? "ledgerpdf-note-test.pdf" :
                     (find ? "ledgerpdf-find-test.pdf" : "ledgerpdf-reader-test.pdf")))
                ReaderView(initialDocument: folder.appendingPathComponent(name),
                           noteTestDestination: note || protectedNote || changedNote ? folder : nil,
                           noteTestSourceChangeOnSave: changedNote)
            } else {
                ReaderView()
            }
            #else
            ReaderView()
            #endif
        }
    }
}
