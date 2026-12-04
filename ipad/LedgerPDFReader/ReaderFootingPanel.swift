import SwiftUI

/// Browse footing exceptions saved in a LedgerPDF binder. Read-only: nothing is
/// edited, closed or written. ReaderView owns navigation and the Back viewport.
struct ReaderFootingPanel: View {
    let document: LocalPDF
    let onSelect: (ReaderFootingReport, ReaderFootingRow) -> Void
    let onClose: () -> Void

    @State private var report: ReaderFootingReport?
    @State private var loading = true
    @State private var errorMessage: String?
    @AccessibilityFocusState private var headingFocused: Bool

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Text("Footing exceptions").font(.headline)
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
                .accessibilityIdentifier("reader.footing.close")
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)

            Text(verbatim: status)
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
                .accessibilityIdentifier("reader.footing.status")
            Divider()
            if let report {
                content(report)
            } else if loading {
                ProgressView("Reading saved footing exceptions…").padding()
            } else if let errorMessage {
                ContentUnavailableView(errorMessage, systemImage: "exclamationmark.triangle")
                    .accessibilityIdentifier("reader.footing.error")
            }
            Spacer(minLength: 0)
        }
        .background(.regularMaterial)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("reader.footing.panel")
        .onAppear { headingFocused = true }
        .task(id: document.sourceSHA256) {
            loading = true
            report = nil
            errorMessage = nil
            do {
                let result = try await document.footingExceptions()
                try Task.checkCancellation()
                guard result.sourceSHA256 == document.sourceSHA256 else {
                    errorMessage = "The document changed. Close and open Footing exceptions again."
                    loading = false
                    return
                }
                report = result
            } catch {
                if !Task.isCancelled {
                    errorMessage = "Footing exceptions could not be read. No clean conclusion is possible."
                }
            }
            loading = false
        }
    }

    @ViewBuilder
    private func content(_ report: ReaderFootingReport) -> some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 0) {
                if !report.notices.isEmpty {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(Array(report.notices.enumerated()), id: \.offset) { _, notice in
                            Text(verbatim: notice).font(.footnote)
                        }
                    }
                    .padding(.vertical, 10)
                    .accessibilityElement(children: .combine)
                    .accessibilityIdentifier("reader.footing.notices")
                    Divider()
                }
                switch report.conclusion {
                case .clean:
                    Label("Only the saved footing register was checked. Tapes, marks and page statuses are not reviewed here.",
                          systemImage: "checkmark.circle")
                        .font(.subheadline)
                        .padding(.vertical, 12)
                        .accessibilityIdentifier("reader.footing.clean")
                case .cannotConfirm:
                    Label("This reader cannot confirm that the binder has no footing exceptions.",
                          systemImage: "questionmark.circle")
                        .font(.subheadline)
                        .padding(.vertical, 12)
                        .accessibilityIdentifier("reader.footing.declined")
                case .noSession:
                    Label("Ordinary PDF reading is unchanged.", systemImage: "doc")
                        .font(.subheadline)
                        .padding(.vertical, 12)
                        .accessibilityIdentifier("reader.footing.none")
                case .outstanding:
                    ForEach(report.rows) { row in
                        rowView(row, in: report)
                        Divider()
                    }
                }
            }
            .padding(.horizontal, 16)
        }
        .accessibilityIdentifier("reader.footing.results")
    }

    private func title(_ row: ReaderFootingRow) -> String {
        switch row.location {
        case .live(let index):
            guard row.navigable else { return "Saved page \(index + 1) · location unverified" }
            let label = document.page(at: index)?.label ?? ""
            return "Physical page \(index + 1) of \(document.pageCount), label \(ReaderPageLabel.display(label))"
        case .removed(let number, let label):
            return "Removed page · former page \(number), label \(ReaderPageLabel.display(label))"
        case .unresolved:
            return "Page unavailable"
        }
    }

    private func availability(_ row: ReaderFootingRow) -> String {
        switch row.location {
        case .live:
            return row.navigable ? "Opens this physical page. Back returns to your place."
                : "Jump unavailable: the saved page map cannot be trusted."
        case .removed:
            return "No jump available: this page was removed. The finding is still outstanding."
        case .unresolved(let reason):
            return "No jump available. " + reason
        }
    }

    private func followUps(_ row: ReaderFootingRow) -> String {
        let count = row.followUps.count
        return "Outstanding · \(count) \(count == 1 ? "follow-up" : "follow-ups") recorded"
    }

    private func rowView(_ row: ReaderFootingRow, in report: ReaderFootingReport) -> some View {
        let heading = title(row)
        let detail = ReaderCommentPanel.literal(row.detail)
        let note = availability(row)
        let progress = followUps(row)
        let spoken = [heading, detail, progress, note].joined(separator: ". ")
        let rowBody = VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .firstTextBaseline) {
                Text(verbatim: heading).font(.headline)
                Spacer(minLength: 8)
                if row.navigable {
                    Image(systemName: "arrow.turn.down.right").accessibilityHidden(true)
                }
            }
            Text(verbatim: detail).font(.subheadline)
            Text(verbatim: progress).font(.subheadline).foregroundStyle(.secondary)
            Text(verbatim: note).font(.footnote).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .padding(.vertical, 10)
        .contentShape(Rectangle())
        return Group {
            if row.navigable {
                Button { onSelect(report, row) } label: { rowBody }
                    .buttonStyle(.plain)
                    .accessibilityLabel(spoken)
                    .accessibilityHint("Opens the physical page. Back returns to the prior reading position.")
            } else {
                // Deliberately not a control: activating it does nothing.
                rowBody
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(spoken)
            }
        }
        .accessibilityIdentifier("reader.footing.row.\(row.key)")
    }

    private var status: String {
        if loading { return "Reading saved footing exceptions…" }
        if let errorMessage { return errorMessage }
        return report?.headline ?? "Footing exceptions unavailable"
    }
}
