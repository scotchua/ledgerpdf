import PDFKit
import SwiftUI
import UniformTypeIdentifiers

/// Shows the rendered output of the immutable Find occurrence before Files publishes it.
struct ReaderHighlightPanel: View {
    let document: LocalPDF
    let match: OfflineFindMatch
    let testDestination: URL?
    let onCancel: () -> Void
    let onSaved: (NotePublishedCopy) -> Void

    @State private var prepared: PDFHighlightCopyResult?
    @State private var preview: UIImage?
    @State private var filename = "Highlighted copy.pdf"
    @State private var choosingFolder = false
    @State private var saving = false
    @State private var error: String?

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                HStack {
                    Button(action: onCancel) {
                        Text("Cancel").frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    .disabled(saving)
                    .keyboardShortcut(.escape, modifiers: [])
                    .accessibilityIdentifier("reader.highlight.cancel")
                    Spacer()
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 4)
                Divider()
                panelContent
            }
            .navigationTitle("Highlight a PDF copy")
            .navigationBarTitleDisplayMode(.inline)
        }
        .interactiveDismissDisabled(saving)
        .task(id: match.id) { await prepare() }
        .fileImporter(isPresented: $choosingFolder, allowedContentTypes: [.folder]) { result in
            switch result {
            case .success(let folder): save(to: folder)
            case .failure(let issue):
                if (issue as? CocoaError)?.code != .userCancelled {
                    error = "Could not open that folder in Files. Choose a folder again."
                }
            }
        }
    }

    private var panelContent: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Physical page \(match.physicalPageNumber) · \(match.logicalPageLabel.isEmpty ? "Blank original label" : match.logicalPageLabel)")
                    .font(.subheadline)
                Text(match.text).textSelection(.enabled)
                if let preview {
                    Image(uiImage: preview)
                        .resizable().scaledToFit()
                        .frame(maxWidth: .infinity, maxHeight: 450)
                        .accessibilityLabel("Saved page preview with the selected occurrence highlighted")
                        .accessibilityIdentifier("reader.highlight.preview")
                    TextField("New PDF filename", text: $filename)
                        .textFieldStyle(.roundedBorder)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .disabled(saving)
                        .accessibilityIdentifier("reader.highlight.filename")
                    Button {
                        #if DEBUG
                        if let testDestination { save(to: testDestination) }
                        else { choosingFolder = true }
                        #else
                        choosingFolder = true
                        #endif
                    } label: {
                        Text("Save highlighted copy…")
                            .frame(minWidth: 44, minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(saving || filename.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .accessibilityIdentifier("reader.highlight.save")
                } else if error == nil {
                    ProgressView("Checking the selected text and preparing its highlight…")
                }
                if let error {
                    Text(error).foregroundStyle(.red)
                        .accessibilityIdentifier("reader.highlight.error")
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(20)
        }
    }

    private func prepare() async {
        do {
            let result = try await document.prepareHighlight(match)
            try Task.checkCancellation()
            let bytes = result.data
            let pageIndex = result.pageIndex
            let png = await Task.detached(priority: .userInitiated) {
                PDFDocument(data: bytes)?.page(at: pageIndex)?
                    .thumbnail(of: CGSize(width: 900, height: 1200), for: .cropBox).pngData()
            }.value
            try Task.checkCancellation()
            guard let png, let image = UIImage(data: png) else {
                error = "The highlighted page could not be previewed."
                return
            }
            prepared = result
            preview = image
        } catch {
            if !Task.isCancelled { self.error = error.localizedDescription }
        }
    }

    private func save(to directory: URL) {
        guard let prepared, preview != nil, !saving else { return }
        let name = filename
        saving = true
        error = nil
        Task {
            do {
                let result = try await document.publishHighlight(prepared, to: directory, filename: name)
                onSaved(result)
            } catch {
                saving = false
                self.error = error.localizedDescription
            }
        }
    }
}
