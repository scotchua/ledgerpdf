import SwiftUI

struct ReaderCommentPanel: View {
    let document: LocalPDF
    let onSelect: (ReaderCommentIndex, ReaderPDFComment) -> Void
    let onClose: () -> Void

    @State private var report: ReaderCommentIndex?
    @State private var errorMessage: String?
    @State private var expanded: Set<String> = []

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("Saved comments").font(.headline)
                Spacer()
                Button(action: onClose) {
                    Label("Close", systemImage: "xmark").frame(minHeight: 44)
                }
                .buttonStyle(.bordered)
                .keyboardShortcut(.escape)
                .accessibilityIdentifier("reader.comments.close")
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)
            Text(verbatim: status)
                .foregroundStyle(.secondary)
                .font(.subheadline)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
                .accessibilityIdentifier("reader.comments.status")
            Divider()
            if let report {
                if report.rows.isEmpty {
                    ContentUnavailableView("No readable saved comments", systemImage: "text.bubble")
                        .accessibilityIdentifier("reader.comments.empty")
                } else {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 0) {
                            ForEach(report.rows) { row in
                                comment(row, in: report)
                                Divider()
                            }
                        }
                        .padding(.horizontal, 16)
                    }
                }
            } else if errorMessage == nil {
                ProgressView().padding()
            }
            Spacer(minLength: 0)
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("reader.comments.panel")
        .task(id: document.sourceSHA256) {
            do {
                let result = try await document.savedComments()
                try Task.checkCancellation()
                report = result
            } catch {
                if !Task.isCancelled {
                    errorMessage = "Saved comments could not be read from this PDF."
                }
            }
        }
    }

    private func comment(_ row: ReaderPDFComment, in report: ReaderCommentIndex) -> some View {
        let body = Self.literal(row.text)
        let isLong = body.count > 220
        let full = expanded.contains(row.id)
        let excerpt = isLong && !full ? String(body.prefix(220)) + "…" : body
        let location = "Physical page \(row.pageIndex + 1) · annotation \(row.annotationIndex + 1)"
        return VStack(alignment: .leading, spacing: 4) {
            Button { onSelect(report, row) } label: {
                VStack(alignment: .leading, spacing: 5) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(verbatim: row.title).font(.headline)
                        Spacer()
                        Image(systemName: "scope").accessibilityHidden(true)
                    }
                    Text(verbatim: location).font(.subheadline)
                    if let label = row.pageLabel {
                        Text(verbatim: "Page label: " + ReaderPageLabel.display(label))
                            .font(.subheadline)
                    }
                    if let author = row.author {
                        Text(verbatim: "PDF author: " + Self.literal(author))
                            .font(.subheadline)
                    }
                    Text(verbatim: excerpt).frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint("Shows this saved annotation on its PDF page.")
            .accessibilityIdentifier("reader.comments.row.\(row.pageIndex).\(row.annotationIndex)")
            if isLong {
                Button(full ? "Show less" : "Read full comment") {
                    if full { expanded.remove(row.id) } else { expanded.insert(row.id) }
                }
                .frame(minHeight: 44)
            }
        }
        .padding(.vertical, 10)
    }

    private var status: String {
        if let errorMessage { return errorMessage }
        guard let report else { return "Reading saved PDF comments…" }
        let count = report.rows.count
        var result = "\(count) saved \(count == 1 ? "comment" : "comments")"
        let omitted = report.omissions
        if omitted.knownCount > 0 {
            result += " · \(omitted.knownCount) hidden, unsupported or unreadable annotations omitted"
        }
        if omitted.truncated { result += " · read limit reached" }
        if omitted.unvisitedPages > 0 { result += " · \(omitted.unvisitedPages) pages unchecked" }
        return result
    }

    /// Preserve literal lines and printable Unicode. Mark invisible controls and
    /// the brackets used by those markers so PDF text cannot imitate a marker.
    static func literal(_ value: String) -> String {
        value.unicodeScalars.map { scalar in
            let category = scalar.properties.generalCategory
            if scalar == "[" || scalar == "]" || scalar.properties.isDefaultIgnorableCodePoint ||
                (scalar != "\n" && [.control, .format, .lineSeparator, .paragraphSeparator].contains(category)) {
                return String(format: "[U+%04X]", scalar.value)
            }
            return String(scalar)
        }.joined()
    }
}
