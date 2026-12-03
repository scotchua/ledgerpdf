import SwiftUI

@main
struct LedgerPDFReaderApp: App {
    var body: some Scene {
        WindowGroup {
            #if DEBUG
            if ProcessInfo.processInfo.arguments.contains("--reader-outline-fixture") {
                let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
                ReaderView(initialDocument: folder.appendingPathComponent("ledgerpdf-outline-test.pdf"))
            } else if ProcessInfo.processInfo.arguments.contains("--reader-ui-fixture") ||
                ProcessInfo.processInfo.arguments.contains("--reader-find-fixture") {
                let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
                let find = ProcessInfo.processInfo.arguments.contains("--reader-find-fixture")
                ReaderView(initialDocument: folder.appendingPathComponent(find ? "ledgerpdf-find-test.pdf" : "ledgerpdf-reader-test.pdf"))
            } else {
                ReaderView()
            }
            #else
            ReaderView()
            #endif
        }
    }
}
