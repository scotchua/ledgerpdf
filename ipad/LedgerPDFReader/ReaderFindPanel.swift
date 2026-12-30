import SwiftUI

/// A bounded, read-only native text search pane. ReaderView owns the worker,
/// request generation, selected match, and canvas highlight/navigation.
struct ReaderFindPanel: View {
    @Binding var query: String
    let report: OfflineFindReport?
    let selectedMatchID: String?
    let isSearching: Bool
    let errorMessage: String?
    let onSubmit: (String) -> Void
    let onReturn: (String) -> Void
    let onCancel: () -> Void
    let onSelect: (OfflineFindMatch) -> Void
    let onPrevious: () -> Void
    let onNext: () -> Void
    let onHighlight: () -> Void
    let onTape: () -> Void
    let onClose: () -> Void

    @Environment(\.isEnabled) private var isEnabled
    @FocusState private var queryFocused: Bool

    private var matches: [OfflineFindMatch] { report?.matches ?? [] }
    private var hasSelection: Bool {
        selectedMatchID != nil && matches.contains(where: { $0.id == selectedMatchID })
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Text("Find in PDF")
                    .font(.headline)
                Spacer()
                Button("Close", systemImage: "xmark") { onClose() }
                    .frame(minHeight: 44)
                    .keyboardShortcut(.escape, modifiers: [])
                    .accessibilityIdentifier("reader.find.close")
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)

            HStack(spacing: 8) {
                HStack(spacing: 0) {
                    TextField("Find native text", text: $query)
                        .textFieldStyle(.plain)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.search)
                        .focused($queryFocused)
                        .onSubmit { onReturn(query) }
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("reader.find.query")
                    if !query.isEmpty {
                        Button {
                            query = ""
                            queryFocused = true
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                                .frame(width: 44, height: 44)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Clear search")
                        .accessibilityIdentifier("reader.find.clear")
                    }
                }
                .padding(.leading, 8)
                .background(Color(uiColor: .systemBackground), in: RoundedRectangle(cornerRadius: 8))
                Button("Find") { onSubmit(query) }
                    .frame(minHeight: 44)
                    .disabled(query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .accessibilityIdentifier("reader.find.submit")
                if isSearching {
                    Button("Cancel") { onCancel() }
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("reader.find.cancel")
                }
            }
            .buttonStyle(.bordered)
            .controlSize(.large)
            .padding(.horizontal, 16)
            .padding(.vertical, 8)

            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    if isSearching { ProgressView().accessibilityLabel("Searching PDF") }
                    Text(statusText)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("reader.find.status")
                    Spacer(minLength: 0)
                }
                HStack(spacing: 5) {
                    Button(action: onHighlight) {
                        Image(systemName: "highlighter")
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(!hasSelection || isSearching)
                    .accessibilityLabel("Highlight result")
                    .accessibilityHint("Preview this occurrence in a separate highlighted PDF.")
                    .accessibilityIdentifier("reader.find.highlight")
                    Button {
                        queryFocused = false
                        onTape()
                    } label: {
                        ViewThatFits(in: .horizontal) {
                            Label("Use in Tape", systemImage: "plus.forwardslash.minus").fixedSize()
                            Text("Use in Tape").fixedSize(horizontal: false, vertical: true)
                        }
                        .font(.subheadline.weight(.semibold))
                        .frame(minHeight: 44)
                    }
                    .buttonStyle(.bordered)
                    .disabled(!hasSelection || isSearching)
                    .accessibilityLabel("Use in Tape")
                    .accessibilityHint("Review the selected amount before linking it to Calculator Tape.")
                    .accessibilityIdentifier("reader.find.tape")
                    Spacer(minLength: 0)
                    Button(action: onPrevious) {
                        Image(systemName: "chevron.up").frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(!hasSelection)
                    .accessibilityLabel("Previous match")
                    .accessibilityIdentifier("reader.find.previous")
                    Button(action: onNext) {
                        Image(systemName: "chevron.down").frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(matches.isEmpty)
                    .accessibilityLabel("Next match")
                    .accessibilityIdentifier("reader.find.next")
                }
            }
            .padding(.horizontal, 16)
            .padding(.bottom, 8)

            if let errorMessage {
                Text(errorMessage)
                    .foregroundStyle(.red)
                    .font(.subheadline)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 16)
                    .accessibilityIdentifier("reader.find.error")
            }
            if let report {
                limits(for: report)
            }
            Divider()
            ScrollView {
                LazyVStack(spacing: 4) {
                    ForEach(Array(matches.enumerated()), id: \.element.id) { index, match in
                        Button {
                            onSelect(match)
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(location(for: match))
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(.secondary)
                                Text(match.snippet)
                                    .font(.body)
                                    .lineLimit(2)
                                    .multilineTextAlignment(.leading)
                                    .foregroundStyle(.primary)
                            }
                            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 7)
                            .background(match.id == selectedMatchID ? Color.accentColor.opacity(0.16) : Color.clear)
                            .clipShape(RoundedRectangle(cornerRadius: 8))
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Result \(index + 1) of \(matches.count), \(location(for: match)), \(match.snippet)")
                        .accessibilityAddTraits(match.id == selectedMatchID ? .isSelected : [])
                        .accessibilityIdentifier("reader.find.result.\(index + 1)")
                    }
                    if !isSearching && report != nil && matches.isEmpty {
                        Text("No located native-text matches in the pages searched.")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(16)
                    }
                }
                .padding(8)
            }
            .accessibilityIdentifier("reader.find.results")
        }
        .background(.regularMaterial)
        // Reopening existing hits should leave them above the software keyboard.
        .onAppear { if isEnabled && matches.isEmpty { queryFocused = true } }
    }

    private var statusText: String {
        if isSearching { return "Searching native PDF text…" }
        guard let report else { return "Enter a word or phrase." }
        return "\(report.matches.count) located match\(report.matches.count == 1 ? "" : "es") · \(report.pagesVisited)/\(report.pageCount) pages searched"
    }

    private func location(for match: OfflineFindMatch) -> String {
        let number = match.physicalPageNumber
        let label = match.logicalPageLabel
        var location = "Physical page \(number)"
        if label.isEmpty { location += " · blank original label" }
        else if label != String(number) { location += " · original label \(label)" }
        return match.isSavedOCR ? location + " · OCR estimate" : location
    }

    @ViewBuilder
    private func limits(for report: OfflineFindReport) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text("Find reads the saved text layer. Check figures against the visible page.")
            if report.truncated {
                Text("At least \(report.hitCountLowerBound) matches. Results are capped; refine the query.")
            }
            if report.cancelled {
                Text("Search stopped. Results may be incomplete.")
            }
            if !report.pagesWithoutNativeText.isEmpty {
                Text("\(report.pagesWithoutNativeText.count) page\(report.pagesWithoutNativeText.count == 1 ? "" : "s") had no native text. Scanned text was not searched.")
            }
            if !report.pagesSkippedForTextLimit.isEmpty {
                Text("\(report.pagesSkippedForTextLimit.count) page\(report.pagesSkippedForTextLimit.count == 1 ? "" : "s") exceeded the text limit and were skipped.")
            }
            if !report.pagesUnreadable.isEmpty {
                Text("\(report.pagesUnreadable.count) page\(report.pagesUnreadable.count == 1 ? "" : "s") could not be read. Results are partial.")
            }
            if report.unlocatableNativeHits > 0 {
                Text("\(report.unlocatableNativeHits) match\(report.unlocatableNativeHits == 1 ? "" : "es") could not be located on a visible page.")
            }
        }
        .font(.caption)
        .foregroundStyle(.secondary)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 16)
        .padding(.bottom, 8)
    }
}
