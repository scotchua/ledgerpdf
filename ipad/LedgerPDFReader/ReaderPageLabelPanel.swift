import SwiftUI
import UIKit

/// Browse only labels read from the opened PDF's original PageLabels table.
/// ReaderView owns navigation and the measured Back viewport.
struct ReaderPageLabelPanel: View {
    let document: LocalPDF
    let onSelect: (ReaderPageLabelIndex, ReaderPageLabel) -> Void
    let onClose: () -> Void

    @State private var index: ReaderPageLabelIndex?
    @State private var query = ""
    @State private var blanksOnly = false
    @State private var loading = true
    @State private var errorMessage: String?

    private var matches: [ReaderPageLabel] {
        index?.matches(query, blanksOnly: blanksOnly) ?? []
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Text("Original PDF labels")
                    .font(.headline)
                Spacer()
                Button { onClose() } label: {
                    Label("Close", systemImage: "xmark")
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                    .buttonStyle(.bordered)
                    .keyboardShortcut(.escape)
                    .accessibilityIdentifier("reader.labels.close")
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)

            Text(statusText)
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.bottom, 8)
                .accessibilityIdentifier("reader.labels.status")

            HStack(spacing: 8) {
                ExactLabelField(text: $query, enabled: !blanksOnly && index != nil)
                    .frame(minHeight: 44)
                Button {
                    query = ""
                    blanksOnly = false
                } label: {
                    Text("Show all")
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                }
                .disabled(index == nil)
                .accessibilityIdentifier("reader.labels.browse")
            }
            .buttonStyle(.bordered)
            .controlSize(.large)
            .padding(.horizontal, 16)

            Button { blanksOnly.toggle() } label: {
                HStack(spacing: 10) {
                    Image(systemName: blanksOnly ? "checkmark.square.fill" : "square")
                        .accessibilityHidden(true)
                    Text("Blank labels only")
                    Spacer(minLength: 0)
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
                .buttonStyle(.plain)
                .accessibilityValue(blanksOnly ? "On" : "Off")
                .accessibilityIdentifier("reader.labels.blank")
                .padding(.horizontal, 16)
                .padding(.vertical, 8)

            if let errorMessage {
                Text(errorMessage)
                    .font(.subheadline)
                    .foregroundStyle(.red)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 16)
                    .accessibilityIdentifier("reader.labels.error")
            }
            Divider()
            ScrollView {
                LazyVStack(spacing: 4) {
                    ForEach(matches) { row in
                        Button { if let index { onSelect(index, row) } } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("Physical page \(row.pageIndex + 1)")
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(.secondary)
                                Text("Original label \(ReaderPageLabel.display(row.label))")
                                    .font(.body)
                                    .foregroundStyle(.primary)
                                    .lineLimit(2)
                            }
                            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 7)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Physical page \(row.pageIndex + 1), original label \(ReaderPageLabel.display(row.label))")
                        .accessibilityIdentifier("reader.labels.row.\(row.pageIndex)")
                    }
                    if !loading && index != nil && matches.isEmpty {
                        Text(emptyText)
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(16)
                            .accessibilityIdentifier("reader.labels.empty")
                    }
                }
                .padding(8)
            }
            .accessibilityIdentifier("reader.labels.results")
        }
        .background(.regularMaterial)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("reader.labels.panel")
        .task(id: document.sourceSHA256) {
            loading = true
            errorMessage = nil
            index = nil
            do {
                let loaded = try await document.originalPageLabels()
                guard !Task.isCancelled else { return }
                guard loaded.sourceSHA256 == document.sourceSHA256 else {
                    errorMessage = "The opened PDF changed. Close and reopen its labels."
                    loading = false
                    return
                }
                index = loaded
            } catch {
                if !Task.isCancelled {
                    errorMessage = (error as? LocalizedError)?.errorDescription ??
                        "The original page labels could not be read. Physical page entry remains available."
                }
            }
            loading = false
        }
    }

    private var statusText: String {
        if loading { return "Reading original PDF page labels…" }
        guard let index else { return "Original labels unavailable · physical page entry remains available" }
        guard index.hasOriginalLabels else { return "No original page labels · use physical page entry" }
        let partial = index.omitted > 0 || index.visited < index.pageCount
            ? " · \(index.omitted) unreadable or \(index.pageCount - index.visited) beyond the read limit"
            : ""
        return "\(matches.count) matching of \(index.rows.count) original labels · " +
            "\(index.visited)/\(index.pageCount) physical pages checked\(partial)"
    }

    private var emptyText: String {
        guard index?.hasOriginalLabels == true else { return "This PDF has no original page labels." }
        if blanksOnly { return "No blank original labels were found." }
        return query.isEmpty ? "No readable original labels were found." :
            "No exact original label matches. Labels are case-sensitive; try Show all."
    }
}

/// Page identifiers can contain literal quotes, dashes and repeated spaces.
private struct ExactLabelField: UIViewRepresentable {
    @Binding var text: String
    let enabled: Bool

    final class Coordinator: NSObject, UITextFieldDelegate {
        var text: Binding<String>
        init(_ text: Binding<String>) { self.text = text }
        @objc func changed(_ field: UITextField) { text.wrappedValue = field.text ?? "" }
        func textFieldShouldReturn(_ textField: UITextField) -> Bool {
            textField.resignFirstResponder()
            return true
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator($text) }

    func makeUIView(context: Context) -> UITextField {
        let field = UITextField()
        field.placeholder = "Exact original label"
        field.accessibilityLabel = field.placeholder
        field.accessibilityIdentifier = "reader.labels.query"
        field.font = .preferredFont(forTextStyle: .body)
        field.adjustsFontForContentSizeCategory = true
        field.borderStyle = .roundedRect
        field.autocorrectionType = .no
        field.autocapitalizationType = .none
        field.spellCheckingType = .no
        field.smartDashesType = .no
        field.smartQuotesType = .no
        field.smartInsertDeleteType = .no
        field.returnKeyType = .done
        field.delegate = context.coordinator
        field.addTarget(context.coordinator, action: #selector(Coordinator.changed(_:)), for: .editingChanged)
        field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        return field
    }

    func updateUIView(_ field: UITextField, context: Context) {
        if field.markedTextRange == nil && field.text != text { field.text = text }
        field.isEnabled = enabled
    }
}
