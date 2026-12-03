import SwiftUI

/// A bounded local PDF outline. ReaderView owns the immutable source check and
/// navigation history; this panel only expands rows and asks to follow a target.
struct ReaderOutlinePanel: View {
    let report: OfflineOutlineReport?
    let isLoading: Bool
    let errorMessage: String?
    @Binding var collapsed: Set<String>
    let onSelect: (OfflineOutlineRow) -> Void
    let onClose: () -> Void

    private struct VisibleRow: Identifiable {
        let index: Int
        let row: OfflineOutlineRow
        var id: String { row.id }
    }

    private var visibleRows: [VisibleRow] {
        guard let report else { return [] }
        var hiddenBelow: Int?
        var visible: [VisibleRow] = []
        for (index, row) in report.rows.enumerated() {
            if let depth = hiddenBelow {
                if row.depth > depth { continue }
                hiddenBelow = nil
            }
            visible.append(VisibleRow(index: index, row: row))
            if row.hasChildren && collapsed.contains(row.id) { hiddenBelow = row.depth }
        }
        return visible
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Text("PDF outline")
                    .font(.headline)
                Spacer()
                Button { onClose() } label: {
                    Label("Close", systemImage: "xmark")
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                    .keyboardShortcut(.escape)
                    .accessibilityIdentifier("reader.outline.close")
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)

            Text(statusText)
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.bottom, 8)
                .accessibilityIdentifier("reader.outline.status")

            if let errorMessage {
                Text(errorMessage)
                    .font(.subheadline)
                    .foregroundStyle(.red)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 16)
                    .accessibilityIdentifier("reader.outline.error")
            }
            Divider()
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 3) {
                    ForEach(visibleRows) { item in
                        rowView(item.row)
                    }
                    if !isLoading && report?.rows.isEmpty == true {
                        Text("This PDF has no saved bookmarks.")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .padding(16)
                            .accessibilityIdentifier("reader.outline.empty")
                    }
                }
                .padding(8)
            }
            .accessibilityIdentifier("reader.outline.list")
        }
        .background(.regularMaterial)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("reader.outline.panel")
    }

    private var statusText: String {
        if isLoading { return "Reading saved PDF bookmarks…" }
        guard let report else { return "Saved bookmarks are unavailable." }
        let count = report.rows.filter { $0.kind != .truncated }.count
        let partial = report.truncated ? " · more bookmarks omitted" : ""
        let issues = report.issueCount > 0 ? " · \(report.issueCount) unavailable or unsupported" : ""
        return "\(count) outline entr\(count == 1 ? "y" : "ies") shown\(partial)\(issues)"
    }

    @ViewBuilder
    private func rowView(_ row: OfflineOutlineRow) -> some View {
        HStack(alignment: .center, spacing: 4) {
            if row.hasChildren {
                Button {
                    if collapsed.contains(row.id) { collapsed.remove(row.id) }
                    else { collapsed.insert(row.id) }
                } label: {
                    Image(systemName: collapsed.contains(row.id) ? "chevron.right" : "chevron.down")
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Level \(row.depth + 1), \(collapsed.contains(row.id) ? "expand" : "collapse") \(row.title)")
                .accessibilityIdentifier("reader.outline.disclosure.\(row.id)")
            } else {
                Color.clear.frame(width: 44, height: 44).accessibilityHidden(true)
            }
            if case .destination = row.kind, row.target != nil, row.pageIndex != nil {
                Button { onSelect(row) } label: { rowLabel(row) }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Level \(row.depth + 1), \(row.title), \(location(row))")
                    .accessibilityIdentifier("reader.outline.row.\(row.id)")
            } else if row.kind == .heading {
                rowLabel(row)
                    .accessibilityElement(children: .combine)
                    .accessibilityLabel("Level \(row.depth + 1), \(row.title), \(location(row))")
                    .accessibilityIdentifier("reader.outline.row.\(row.id)")
            } else {
                Button {} label: { rowLabel(row).foregroundStyle(.secondary) }
                    .buttonStyle(.plain)
                    .disabled(true)
                    .accessibilityLabel("Level \(row.depth + 1), unavailable, \(row.title), \(location(row))")
                    .accessibilityIdentifier("reader.outline.row.\(row.id)")
            }
        }
        .padding(.leading, CGFloat(min(max(row.depth, 0), 12)) * 14)
        .padding(.trailing, 8)
        .background(Color.secondary.opacity(0.06))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    private func rowLabel(_ row: OfflineOutlineRow) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(row.title)
                .font(.body)
                .lineLimit(2)
                .foregroundStyle(row.kind == .inert || row.kind == .invalid || row.kind == .truncated
                    ? Color.secondary : Color.primary)
            Text(location(row))
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(2)
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .contentShape(Rectangle())
    }

    private func location(_ row: OfflineOutlineRow) -> String {
        switch row.kind {
        case .destination:
            guard let pageIndex = row.pageIndex else { return "Destination unavailable" }
            let number = pageIndex + 1
            guard let label = row.pageLabel else {
                return "Physical page \(number) · original label unavailable"
            }
            if label.isEmpty { return "Physical page \(number) · blank original label" }
            return "Physical page \(number) · original label \(label)"
        case .heading:
            if !row.hasChildren { return "Heading · no local page destination" }
            return collapsed.contains(row.id) ? "Heading · collapsed" : "Heading · expanded"
        case .inert: return "No local page destination · external action ignored"
        case .invalid: return "Destination unavailable"
        case .truncated: return "Further bookmarks omitted for this PDF"
        }
    }
}
