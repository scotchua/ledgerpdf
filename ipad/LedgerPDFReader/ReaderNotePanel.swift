import SwiftUI
import UniformTypeIdentifiers

/// The note remains an in-memory draft until Save copy picks a Files folder.
struct ReaderNotePanel: View {
    @Binding var contents: String
    @Binding var filename: String
    let physicalPage: Int
    let originalLabel: String
    let location: CGPoint
    let previewImage: UIImage?
    let hasCurrentPreview: Bool
    let working: Bool
    let error: String?
    let onPreview: () -> Void
    let onSave: (URL) -> Void
    let onCancel: () -> Void
    let onFolderError: () -> Void
    let testDestination: URL?

    @State private var choosingFolder = false
    @FocusState private var textFocused: Bool

    private var validNoteText: Bool {
        contents.count <= 1000 &&
            !contents.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                HStack {
                    Button { onCancel() } label: {
                        Text("Cancel")
                            .padding(.horizontal, 16)
                            .frame(minWidth: 80, minHeight: 48)
                            .background(.quaternary, in: Capsule())
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(working)
                    .keyboardShortcut(.escape, modifiers: [])
                    .accessibilityIdentifier("reader.note.cancel")
                    Spacer()
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 4)
                Divider()
                ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text("Physical page \(physicalPage) · Original label: \(originalLabel.isEmpty ? "(blank)" : originalLabel)")
                        .font(.subheadline)
                        .accessibilityIdentifier("reader.note.page")
                    Text("Note location: \(Int(location.x.rounded())) × \(Int(location.y.rounded())) PDF points")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .accessibilityIdentifier("reader.note.location")

                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text("Note text")
                                .font(.headline)
                            Spacer()
                            if textFocused {
                                Button { textFocused = false } label: {
                                    Text("Done typing")
                                        .frame(minHeight: 44)
                                        .contentShape(Rectangle())
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.large)
                                .accessibilityIdentifier("reader.note.doneTyping")
                            }
                        }
                        TextEditor(text: $contents)
                            .frame(minHeight: 130)
                            .overlay(RoundedRectangle(cornerRadius: 8).stroke(.secondary.opacity(0.45)))
                            .focused($textFocused)
                            .disabled(working)
                            .accessibilityLabel("Note text, 1 to 1000 characters")
                            .accessibilityIdentifier("reader.note.text")
                        Text("\(contents.count) of 1000 characters")
                            .font(.caption)
                            .foregroundStyle(validNoteText ? Color.secondary : Color.red)
                    }

                    Button {
                        textFocused = false
                        onPreview()
                    } label: {
                        Text("Preview note copy")
                            .frame(minWidth: 44, minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    .disabled(working || !validNoteText)
                    .accessibilityIdentifier("reader.note.preview")

                    if let previewImage, hasCurrentPreview {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("Preview with note")
                                .font(.headline)
                            Image(uiImage: previewImage)
                                .resizable()
                                .scaledToFit()
                                .frame(maxWidth: .infinity)
                                .frame(maxHeight: 340)
                                .accessibilityLabel("PDF page preview with the new note")
                                .accessibilityIdentifier("reader.note.previewImage")
                        }
                    }

                    TextField("New PDF filename", text: $filename)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .textFieldStyle(.roundedBorder)
                        .disabled(working)
                        .accessibilityIdentifier("reader.note.filename")

                    Button {
                        textFocused = false
                        #if DEBUG
                        if let testDestination { onSave(testDestination) }
                        else { choosingFolder = true }
                        #else
                        choosingFolder = true
                        #endif
                    } label: {
                        Text("Save note copy…")
                            .frame(minWidth: 44, minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(working || !hasCurrentPreview || filename.isEmpty)
                    .accessibilityIdentifier("reader.note.save")

                    Text("Saving makes a separate PDF in the folder you choose. The original stays unchanged.")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    if working { ProgressView("Working on note copy…") }
                    if let error {
                        Text(error)
                            .foregroundStyle(.red)
                            .accessibilityIdentifier("reader.note.error")
                    }
                }
                .padding(20)
                .frame(maxWidth: 720)
                .frame(maxWidth: .infinity)
                }
                .accessibilityIdentifier("reader.note.scroll")
            }
            .navigationTitle("Add note to a copy")
            .navigationBarTitleDisplayMode(.inline)
            .fileImporter(isPresented: $choosingFolder, allowedContentTypes: [.folder]) { result in
                switch result {
                case .success(let url): onSave(url)
                case .failure(let error):
                    if (error as? CocoaError)?.code != .userCancelled { onFolderError() }
                }
            }
            .task { textFocused = true }
        }
    }
}
