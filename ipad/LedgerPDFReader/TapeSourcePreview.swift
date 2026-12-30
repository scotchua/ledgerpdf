import SwiftUI

/// Confirmation remains beside the page so the highlighted figure can be checked.
struct TapeSourcePreview: View {
    let source: TapeSource
    let replacingStated: Bool
    let problem: String?
    let onConfirm: (Bool) -> Void
    let onCancel: () -> Void

    @AccessibilityFocusState private var titleFocused: Bool

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Text("Confirm tape source")
                    .font(.headline)
                    .accessibilityAddTraits(.isHeader)
                    .accessibilityFocused($titleFocused)
                    .accessibilityIdentifier("tape.source.title")
                Spacer(minLength: 0)
                Button("Cancel", action: onCancel)
                    .frame(minWidth: 44, minHeight: 44)
                    .keyboardShortcut(.escape, modifiers: [])
                    .accessibilityIdentifier("tape.source.cancel")
            }
            .padding(.horizontal, 16)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Check the highlighted figure against the visible PDF before confirming.")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    VStack(alignment: .leading, spacing: 4) {
                        Label("Physical page \(source.pageIndex + 1)", systemImage: "link")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                            .accessibilityIdentifier("tape.source.page")
                        Text(verbatim: source.text)
                            .font(.title2.bold().monospacedDigit())
                            .accessibilityIdentifier("tape.source.amount")
                        Text(verbatim: source.snippet)
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                            .accessibilityIdentifier("tape.source.snippet")
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(12)
                    .background(.quaternary, in: RoundedRectangle(cornerRadius: 10))
                    if let problem {
                        Text(problem)
                            .font(.footnote)
                            .foregroundStyle(Color(uiColor: .systemRed))
                            .accessibilityIdentifier("tape.source.error")
                    }
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 10) { actions }
                            .fixedSize(horizontal: true, vertical: false)
                        VStack(alignment: .leading, spacing: 6) { actions }
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.regularMaterial)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("tape.source.preview")
        .onAppear { titleFocused = true }
    }

    @ViewBuilder private var actions: some View {
        Button { onConfirm(false) } label: {
            Text("Add to Tape").frame(minHeight: 44)
        }
        .buttonStyle(.borderedProminent)
        .accessibilityIdentifier("tape.source.add")
        Button { onConfirm(true) } label: {
            Text(replacingStated ? "Replace stated total" : "Set stated total").frame(minHeight: 44)
        }
        .buttonStyle(.bordered)
        .accessibilityIdentifier("tape.source.stated")
    }
}
