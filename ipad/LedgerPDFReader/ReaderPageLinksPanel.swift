import SwiftUI

/// Browse only vetted internal GoTo links from the opened immutable PDF bytes.
/// The model revalidates the selected row before navigation.
struct ReaderPageLinksPanel: View {
    let document: LocalPDF
    let pageIndex: Int
    let staleReason: String?
    let onSelect: (ReaderPageLinkIndex, ReaderPageLink) -> Void
    let onClose: () -> Void

    @State private var index: ReaderPageLinkIndex?
    @State private var loading = true
    @State private var errorMessage: String?
    @AccessibilityFocusState private var headingFocused: Bool

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Text("Links on this page").font(.headline)
                    .accessibilityAddTraits(.isHeader)
                    .accessibilityFocused($headingFocused)
                Spacer()
                Button(action: onClose) {
                    Label("Close", systemImage: "xmark")
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.bordered)
                .keyboardShortcut(.escape)
                .accessibilityIdentifier("reader.links.close")
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)

            Text(verbatim: status)
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
                .accessibilityIdentifier("reader.links.status")
            Divider()
            if let index {
                if index.rows.isEmpty {
                    ContentUnavailableView(
                        index.truncated ? "Link list incomplete" : "No available internal links",
                        systemImage: "link",
                        description: Text(index.truncated
                            ? "Some annotations on this page could not be fully checked."
                            : "No safe internal link was found among the checked annotations.")
                    )
                        .accessibilityIdentifier("reader.links.empty")
                } else {
                    ScrollView {
                        LazyVStack(spacing: 0) {
                            ForEach(index.rows, id: \.id) { row in
                                linkRow(row, in: index)
                                Divider()
                            }
                        }
                        .padding(.horizontal, 16)
                    }
                    .accessibilityIdentifier("reader.links.results")
                }
            } else if loading {
                ProgressView("Reading internal links…").padding()
            } else if let errorMessage {
                ContentUnavailableView(errorMessage, systemImage: "link.badge.plus")
                    .accessibilityIdentifier("reader.links.error")
            }
            Spacer(minLength: 0)
        }
        .background(.regularMaterial)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("reader.links.panel")
        .onAppear { headingFocused = true }
        .task(id: "\(document.sourceSHA256):\(pageIndex)") {
            loading = true
            index = nil
            errorMessage = nil
            do {
                let result = try await document.pageLinks(on: pageIndex)
                try Task.checkCancellation()
                guard result.sourceSHA256 == document.sourceSHA256,
                      result.pageIndex == pageIndex else {
                    errorMessage = "The document or page changed. Close and open Links again."
                    loading = false
                    return
                }
                index = result
            } catch {
                if !Task.isCancelled {
                    errorMessage = "Internal links could not be read. Try opening Links again."
                }
            }
            loading = false
        }
    }

    private func linkRow(_ row: ReaderPageLink, in index: ReaderPageLinkIndex) -> some View {
        let source = "Physical page \(row.sourcePageIndex + 1) · annotation \(row.annotationOrdinal + 1)"
        let destination = "To physical page \(row.targetPageIndex + 1)" +
            ", label \(ReaderPageLabel.display(row.targetPageLabel))" +
            " · \(destinationKind(row.targetMode))"
        return Button { onSelect(index, row) } label: {
            VStack(alignment: .leading, spacing: 5) {
                HStack(alignment: .firstTextBaseline) {
                    Text(verbatim: source).font(.headline)
                    Spacer(minLength: 8)
                    Image(systemName: "arrow.turn.down.right").accessibilityHidden(true)
                }
                Text(verbatim: destination).font(.subheadline)
                Text(verbatim: location(row)).font(.subheadline).foregroundStyle(.secondary)
                if let caption = row.contents, !caption.isEmpty {
                    Text(verbatim: "PDF caption: " + ReaderCommentPanel.literal(caption))
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                        .lineLimit(3)
                }
            }
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .padding(.vertical, 10)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(staleReason != nil)
        .accessibilityLabel(source + ". " + destination + ". " + location(row) +
            (row.contents.map { ". PDF caption: " + ReaderCommentPanel.literal($0) } ?? ""))
        .accessibilityHint("Follows this internal PDF link. Back returns to the prior reading position.")
        .accessibilityIdentifier("reader.links.row.\(row.sourcePageIndex).\(row.annotationOrdinal)")
    }

    private func location(_ row: ReaderPageLink) -> String {
        "At \(row.sourceAcrossPercent)% across, \(row.sourceDownPercent)% down"
    }

    private func destinationKind(_ mode: String) -> String {
        switch mode {
        case "FitR": return "target region"
        case "XYZ", "FitH", "FitV", "FitBH", "FitBV": return "target position"
        default: return "page destination"
        }
    }

    private var status: String {
        if let staleReason { return staleReason }
        if loading { return "Reading available internal links on physical page \(pageIndex + 1)…" }
        if let errorMessage { return errorMessage }
        guard let index else { return "Internal links unavailable" }
        var text = "\(index.rows.count) available internal \(index.rows.count == 1 ? "link" : "links")" +
            " · physical page \(pageIndex + 1), label \(ReaderPageLabel.display(index.pageLabel))"
        if index.omitted > 0 {
            text += " · \(index.omitted) link entries omitted or unavailable"
        }
        if index.truncated || index.visited < index.annotationCount {
            text += " · some annotations could not be fully checked"
        }
        return text
    }
}
