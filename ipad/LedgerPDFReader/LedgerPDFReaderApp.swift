import SwiftUI

@main
struct LedgerPDFReaderApp: App {
    @UIApplicationDelegateAdaptor(DraftLifecycle.self) private var drafts

    var body: some Scene {
        WindowGroup {
            #if DEBUG
            let fixtures = [
                ("--reader-source-fixture", "Evidence.pdf"),
                ("--reader-tape-gates", "Statement.pdf"),
                ("--reader-tape-fixture", "Statement.pdf"),
                ("--reader-ui-fixture", "ledgerpdf-reader-test.pdf"),
                ("--reader-page-links-fixture", "ledgerpdf-page-links-test.pdf"),
                ("--reader-tape-links-fixture", "ledgerpdf-tape-links-test.pdf"),
                ("--reader-comments-fixture", "ledgerpdf-comments-test.pdf"),
                ("--reader-comments-empty-fixture", "ledgerpdf-comments-empty.pdf"),
                ("--reader-comments-note-fixture", "ledgerpdf-comments-note.pdf"),
                ("--reader-ink-fixture", "ledgerpdf-ink-test.pdf"),
                ("--reader-ink-protected-fixture", "ledgerpdf-note-protected-test.pdf"),
                ("--reader-benchmark", "ledgerpdf-open-benchmark.pdf"),
                ("--reader-find-fixture", "ledgerpdf-find-test.pdf"),
                ("--reader-outline-fixture", "ledgerpdf-outline-test.pdf"),
                ("--reader-highlight-fixture", "ledgerpdf-highlight-test.pdf"),
                ("--reader-note-fixture", "ledgerpdf-note-test.pdf"),
                ("--reader-note-protected-fixture", "ledgerpdf-note-protected-test.pdf"),
                ("--reader-note-source-change-fixture", "ledgerpdf-note-change-test.pdf"),
                ("--reader-footing-fixture", "ledgerpdf-footing-test.pdf"),
                ("--reader-footing-empty-fixture", "ledgerpdf-footing-empty.pdf"),
                ("--reader-footing-omitted-fixture", "ledgerpdf-footing-omitted.pdf"),
                ("--reader-footing-corrupt-fixture", "ledgerpdf-footing-corrupt.pdf"),
                ("--reader-footing-fallback-fixture", "ledgerpdf-footing-fallback.pdf"),
                ("--reader-footing-conflict-fixture", "ledgerpdf-footing-conflict.pdf"),
                ("--reader-footing-geometry-fixture", "ledgerpdf-footing-geometry.pdf"),
                ("--reader-footing-ordinary-fixture", "ledgerpdf-footing-ordinary.pdf")
            ]
            if let (argument, filename) = fixtures.first(where: { ProcessInfo.processInfo.arguments.contains($0.0) }) {
                let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
                if ProcessInfo.processInfo.arguments.contains("--reader-matrix") {
                    ReaderView(initialDocument: folder.appendingPathComponent(filename))
                        .environment(\.dynamicTypeSize, ProcessInfo.processInfo.arguments.contains("--matrix-large") ? .xxxLarge : .large)
                        .preferredColorScheme(ProcessInfo.processInfo.arguments.contains("--matrix-dark") ? .dark : .light)
                } else {
                    ReaderView(initialDocument: folder.appendingPathComponent(filename),
                           noteTestDestination: argument.hasPrefix("--reader-note-") || argument.hasPrefix("--reader-ink-") || argument == "--reader-highlight-fixture" ? folder : nil,
                           noteTestSourceChangeOnSave: argument == "--reader-note-source-change-fixture")
                        #if targetEnvironment(simulator)
                        .overlay(alignment: .bottomLeading) {
                            if ProcessInfo.processInfo.arguments.contains("--reader-shield-gate") {
                                DraftPrivacyProbe { drafts.previewShield() }
                            }
                        }
                        #endif
                }
            } else {
                ReaderView()
            }
            #else
            ReaderView()
            #endif
        }
    }
}

#if DEBUG && targetEnvironment(simulator)
/// The probe reports only protection state and count on the isolated simulator.
private struct DraftPrivacyProbe: View {
    let preview: () -> Void
    @State private var state = "Unchecked"

    var body: some View {
        HStack {
            Button("Preview shield", action: preview).accessibilityIdentifier("gate.shield")
            Button("Inspect") {
                do { state = try inspect() }
                catch { state = "Unavailable" }
            }.accessibilityIdentifier("gate.inspect")
            Text(state).accessibilityIdentifier("gate.metadata")
        }
        .padding().background(.regularMaterial)
    }

    private func inspect() throws -> String {
        let manager = FileManager.default
        let root = try manager.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                   appropriateFor: nil, create: false)
            .appendingPathComponent("LedgerPDFDrafts", isDirectory: true)
        guard manager.fileExists(atPath: root.path) else { return "Empty" }
        let files = try manager.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)
        if files.isEmpty { return "Empty" }
        guard files.count == 1, files[0].pathExtension == "draft" else { return "Unexpected files" }
        var simulated = false
        for url in [root, files[0]] {
            let flags = try url.resourceValues(forKeys: [.isExcludedFromBackupKey, .isSymbolicLinkKey])
            guard flags.isExcludedFromBackup == true, flags.isSymbolicLink != true else { return "Unsafe flags" }
            if let attribute = try manager.attributesOfItem(atPath: url.path)[.protectionKey] {
                let protection = (attribute as? FileProtectionType) ?? (attribute as? String).map(FileProtectionType.init(rawValue:))
                guard protection == .complete else { return "Unsafe protection" }
            } else { simulated = true }
        }
        return simulated ? "Excluded, simulator protection unavailable" : "Excluded, complete"
    }
}
#endif
