import SwiftUI

@main
struct LedgerPDFReaderApp: App {
    var body: some Scene {
        WindowGroup {
            #if DEBUG
            if ProcessInfo.processInfo.arguments.contains("--reader-ui-fixture") {
                let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
                ReaderView(initialDocument: folder.appendingPathComponent("ledgerpdf-reader-test.pdf"))
            } else {
                ReaderView()
            }
            #else
            ReaderView()
            #endif
        }
    }
}
