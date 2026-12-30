import SwiftUI

// A disabled editor still displays evidence needed for comparison.
private struct TapeValueStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.foregroundStyle(.primary).opacity(configuration.isPressed ? 0.7 : 1)
    }
}

struct TapePanel: View {
    @Binding var tape: CalculatorTape
    let docked: Bool
    let sourceProblem: String?
    let draftsPresented: Bool
    let onEntry: () -> Void
    let onSource: (TapeSource) -> Void
    let close: () -> Void
    @Environment(\.colorScheme) private var scheme
    @FocusState private var typing: Bool
    @Environment(\.dynamicTypeSize) private var textSize

    private var status: String {
        guard let delta = tape.difference else { return "Difference" }
        return delta == 0 ? "Balanced" : delta > 0 ? "Calculated exceeds stated" : "Calculated below stated"
    }

    private var action: String {
        switch tape.target {
        case .newLine: return "Add"
        case .edit: return "Save"
        case .stated: return tape.input.isEmpty ? "Unset" : "Set"
        }
    }

    private var accent: Color {
        guard let delta = tape.difference else { return .indigo }
        return delta == 0 ? .green : .orange
    }

    var body: some View {
        GeometryReader { bounds in
            // Reserve space for at least one row and the validation line.
            // Switching modes must not depend on whether input is valid.
            let short = bounds.size.height < (textSize >= .xxLarge ? 410 : 315)
            // The dock has a separate variance row. Leave room for both
            // lines of that row, a committed amount and validation feedback.
            let columnHeight: CGFloat = short && docked ? (textSize >= .xxLarge ? 290 : 260) : 230
            VStack(spacing: 0) {
                VStack(spacing: 0) {
                    if !short {
                        header
                        comparison
                    } else {
                        VStack(spacing: 0) {
                            compactComparison
                            if docked {
                                differenceRow(compact: true)
                                    .padding(.horizontal, 12).padding(.vertical, 2)
                            }
                        }
                        .accessibilityElement(children: .contain)
                        .accessibilityLabel("Calculator Tape, synthetic use")
                        .accessibilityIdentifier("tape.heading")
                        .background(accent.opacity(0.12))
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilitySortPriority(3)
                ScrollViewReader { proxy in
                    ScrollView {
                        VStack(spacing: 0) {
                            if bounds.size.height >= columnHeight {
                                HStack {
                                    Text("LINE")
                                    Text("AMOUNT").frame(maxWidth: .infinity, alignment: .trailing)
                                    Text("RUNNING").frame(maxWidth: .infinity, alignment: .trailing)
                                }
                                .font(.caption.bold()).foregroundStyle(.secondary)
                                .padding(.leading, 12).padding(.trailing, 44)
                                .padding(.vertical, short && docked ? 2 : 10)
                            }
                            if tape.lines.isEmpty {
                                Text("Enter an amount below. Use ± for a deduction.")
                                    .font(.subheadline).foregroundStyle(.secondary).padding()
                            }
                            ForEach(Array(tape.lines.enumerated()), id: \.element.id) { index, line in
                                row(index, line, short: short)
                            }
                        }.frame(maxWidth: 520)
                    }
                    .scrollDismissesKeyboard(.interactively)
                    .onChange(of: tape.lines.count) { old, count in
                        if count > old, let id = tape.lines.last?.id { proxy.scrollTo(id, anchor: .bottom) }
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilitySortPriority(2)
                Divider()
                // Keep entry in a sibling group after the scrollable rows.
                editor
                    .accessibilityElement(children: .contain)
                    .accessibilitySortPriority(1)
            }
            .accessibilityElement(children: .contain)
        }
        .background(Color(uiColor: .secondarySystemGroupedBackground))
        .onChange(of: typing) { _, active in if active { onEntry() } }
        .onChange(of: draftsPresented) { _, presented in if presented { typing = false } }
    }

    // The drawer needs all three figures on one line. In the side panel
    // the full variance description sits below the two comparison amounts.
    private var compactComparison: some View {
        HStack(spacing: 4) {
            compactFigure("Total", tape.calculated, id: "tape.total")
            Button {
                tape.begin(.stated)
                typing = true
            } label: {
                compactFigure("Stated", tape.stated, id: "tape.stated.value")
                    .contentShape(Rectangle())
            }
            .buttonStyle(TapeValueStyle())
            .disabled(tape.editing)
            .accessibilityIdentifier("tape.stated")
            if let source = tape.statedSource {
                sourceLink(source, for: "stated total", id: "tape.source.statedJump", compact: true)
            }
            if !docked {
                VStack(spacing: 1) {
                    HStack(spacing: 3) {
                        if let difference = tape.difference {
                            Image(systemName: difference == 0 ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                                .font(.caption2)
                                .foregroundStyle(accent).accessibilityHidden(true)
                        }
                        Text(compactStatus).font(.caption).minimumScaleFactor(0.6)
                    }
                    Text(tape.difference.map { CalculatorTape.amount($0, signed: true) } ?? "—")
                        .font(.subheadline.bold().monospacedDigit()).minimumScaleFactor(tape.statedSource == nil ? 0.5 : 0.4)
                        .accessibilityIdentifier("tape.delta")
                }
                .frame(maxWidth: .infinity)
            }
            undoButton
            Button(action: close) {
                Image(systemName: "xmark.circle.fill").frame(width: 44, height: 44)
            }.accessibilityLabel("Hide tape").accessibilityIdentifier("tape.close")
        }
        .lineLimit(1)
        .minimumScaleFactor(0.75)
        .padding(.horizontal, 6)
    }

    private var compactStatus: String {
        guard let delta = tape.difference else { return "Difference" }
        return delta == 0 ? "Balanced" : delta > 0 ? "Above" : "Below"
    }

    private func compactFigure(_ title: String, _ cents: Int64?, id: String) -> some View {
        VStack(spacing: 1) {
            Text(title).font(.caption)
            Text(cents.map { CalculatorTape.amount($0) } ?? (id == "tape.total" ? "—" : "Unset"))
                .font(.subheadline.bold().monospacedDigit()).minimumScaleFactor(tape.statedSource == nil ? 0.5 : 0.4)
                .accessibilityIdentifier(id)
        }
        .frame(maxWidth: .infinity, minHeight: 44)
    }

    private var undoButton: some View {
        Button { tape.undo() } label: {
            Image(systemName: "arrow.uturn.backward").frame(width: 44, height: 44)
        }
        .disabled(!tape.canUndo || tape.editing)
        .accessibilityLabel("Undo tape change").accessibilityIdentifier("tape.undo")
    }

    private var header: some View {
        HStack(spacing: 4) {
            VStack(alignment: .leading) {
                Text("Calculator Tape").font(.headline).accessibilityAddTraits(.isHeader)
                    .accessibilityIdentifier("tape.heading")
                Text("Synthetic use").font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            undoButton
            Button(action: close) {
                Image(systemName: "xmark.circle.fill").frame(width: 44, height: 44)
            }
            .accessibilityLabel("Hide tape").accessibilityIdentifier("tape.close")
        }
        .padding(.horizontal, 12).padding(.vertical, 2)
    }

    private var comparison: some View {
        VStack(spacing: 0) {
            HStack {
                Text("Calculated")
                Spacer()
                Text(tape.calculated.map { CalculatorTape.amount($0) } ?? "—")
                    .font(.title3.bold().monospacedDigit()).accessibilityIdentifier("tape.total")
            }
            HStack(spacing: 6) {
                Button {
                    tape.begin(.stated)
                    typing = true
                } label: {
                    HStack {
                        Label("Stated", systemImage: "pencil")
                        Spacer()
                        Text(tape.stated.map { CalculatorTape.amount($0) } ?? "Unset")
                            .monospacedDigit()
                    }.frame(minHeight: 44).contentShape(Rectangle())
                }
                .buttonStyle(TapeValueStyle())
                .disabled(tape.editing).accessibilityIdentifier("tape.stated")
                if let source = tape.statedSource {
                    sourceLink(source, for: "stated total", id: "tape.source.statedJump", compact: true)
                }
            }
            Divider()
            differenceRow(compact: false).padding(.top, 7)
        }
        .frame(maxWidth: 490)
        .padding(.horizontal, 14).padding(.vertical, 9)
        .frame(maxWidth: .infinity)
        .background(accent.opacity(0.12))
    }

    private func differenceRow(compact: Bool) -> some View {
        let description = HStack(spacing: 4) {
            if let difference = tape.difference {
                Image(systemName: difference == 0 ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                    .foregroundStyle(accent).accessibilityHidden(true)
            }
            Text(status).font(compact ? .caption.bold() : .subheadline.bold())
                .fixedSize(horizontal: false, vertical: true)
        }
        let amount = Text(tape.difference.map { CalculatorTape.amount($0, signed: true) } ?? "—")
            .font(.headline.monospacedDigit())
            .lineLimit(1).minimumScaleFactor(0.65).layoutPriority(1)
            .accessibilityIdentifier("tape.delta")
        return ViewThatFits(in: .horizontal) {
            HStack(spacing: 4) {
                description
                Spacer(minLength: 0)
                amount
            }
            VStack(spacing: 0) {
                description.frame(maxWidth: .infinity, alignment: .leading)
                amount.frame(maxWidth: .infinity, alignment: .trailing)
            }
        }
    }

    private func row(_ index: Int, _ line: CalculatorTape.Line, short: Bool) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 0) {
                Button {
                    tape.begin(.edit(line.id))
                    typing = true
                } label: {
                    HStack {
                        Text("\(index + 1)").foregroundStyle(.secondary).font(.caption)
                        Text(CalculatorTape.amount(line.cents, signed: true))
                            .frame(maxWidth: .infinity, alignment: .trailing)
                        Text(CalculatorTape.amount(line.balance))
                            .frame(maxWidth: .infinity, alignment: .trailing)
                            .foregroundStyle(.primary.opacity(0.8))
                    }
                    .monospacedDigit().lineLimit(1).minimumScaleFactor(0.7)
                    .padding(.leading, 12).frame(minHeight: 48).contentShape(Rectangle())
                }
                .buttonStyle(TapeValueStyle())
                .accessibilityLabel("Edit line \(index + 1), \(CalculatorTape.amount(line.cents)), running total \(CalculatorTape.amount(line.balance))")
                .accessibilityIdentifier("tape.edit.\(index)")
                .disabled(tape.editing)
                if short, let source = line.source {
                    sourceLink(source, for: "line \(index + 1)", id: "tape.source.\(index)", compact: true)
                }
                Button(role: .destructive) { tape.remove(line.id); announceProblem() } label: {
                    Image(systemName: "minus.circle").frame(width: 44, height: 44)
                }.accessibilityLabel("Delete line \(index + 1)")
                .disabled(tape.editing)
            }
            if !short, let source = line.source {
                sourceLink(source, for: "line \(index + 1)", id: "tape.source.\(index)", compact: false)
                    .padding(.leading, 12)
            }
        }
        .background(tape.target == .edit(line.id) ? Color.teal.opacity(0.18) : Color.clear)
        .overlay(alignment: .bottom) { Divider() }
        .id(line.id)
    }

    private func sourceLink(_ source: TapeSource, for item: String, id: String, compact: Bool) -> some View {
        let page = source.pageIndex + 1
        return Button { onSource(source) } label: {
            Group {
                if compact {
                    VStack(spacing: 1) {
                        Image(systemName: "link")
                        Text("p. \(page)").font(.caption2.monospacedDigit())
                            .lineLimit(1).minimumScaleFactor(0.5)
                    }
                    .frame(width: 44)
                } else {
                    Label("Page \(page)", systemImage: "link")
                        .font(.footnote.weight(.semibold))
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .background(Color(uiColor: .tertiarySystemFill), in: Capsule())
                }
            }
            .frame(minWidth: 44, minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .hoverEffect(.highlight)
        .accessibilityLabel("Go to source for \(item), physical page \(page), \(source.text)")
        .accessibilityIdentifier(id)
    }

    private var editor: some View {
        VStack(spacing: 6) {
            if let problem = tape.problem ?? sourceProblem {
                Text(problem).font(.caption)
                    .foregroundStyle(scheme == .dark ? Color(red: 1, green: 0.52, blue: 0.5)
                                                     : Color(red: 0.7, green: 0.06, blue: 0.08))
                    .minimumScaleFactor(0.8)
                    .accessibilityIdentifier(tape.problem == nil ? "tape.source.jumpError" : "tape.problem")
            }
            HStack(spacing: 6) {
                if tape.target != .newLine {
                    Button { tape.cancel(); typing = false } label: {
                        Image(systemName: "xmark.circle").frame(width: 44, height: 44)
                    }.accessibilityLabel("Cancel edit")
                } else if !tape.input.isEmpty {
                    Button { tape.cancel() } label: {
                        Image(systemName: "xmark.circle").frame(width: 44, height: 44)
                    }.accessibilityLabel("Clear entry")
                }
                Button("±") {
                    if tape.input.hasPrefix("-") { tape.input.removeFirst() }
                    else if tape.input.hasPrefix("+") { tape.input = "-" + tape.input.dropFirst() }
                    else { tape.input = "-" + tape.input }
                    typing = true
                }.font(.title2).frame(width: 44, height: 44).accessibilityLabel("Change sign")
                TextField("0.00", text: $tape.input)
                    .textFieldStyle(.roundedBorder).multilineTextAlignment(.trailing)
                    .font(.title3.monospacedDigit()).frame(minHeight: 44)
                    .contentShape(Rectangle()).onTapGesture { typing = true }
                    // The iPad decimal popover intercepts Add after a
                    // hardware shortcut. Use the signed numeric keyboard.
                    .keyboardType(.numbersAndPunctuation).focused($typing)
                    .onSubmit(submit)
                    .accessibilityLabel("Amount").accessibilityIdentifier("tape.input")
                if Locale.current.decimalSeparator != "." {
                    Button(".") { tape.input.append(".") }
                        .frame(width: 44, height: 44).accessibilityLabel("Decimal point")
                }
                if typing {
                    Button { typing = false } label: {
                        Image(systemName: "keyboard.chevron.compact.down").frame(width: 44, height: 44)
                    }.accessibilityLabel("Dismiss keyboard").accessibilityIdentifier("tape.done")
                }
                Button(action: submit) {
                    Text(action).frame(minWidth: 44, minHeight: 34)
                }.buttonStyle(.borderedProminent).tint(Color(uiColor: .systemIndigo))
                    .accessibilityIdentifier("tape.submit")
            }
        }
        .padding(8).background(Color(uiColor: .secondarySystemBackground))
    }

    private func submit() {
        let adding = tape.target == .newLine
        tape.submit()
        announceProblem()
        if tape.problem == nil, let total = tape.calculated {
            UIAccessibility.post(notification: .announcement, argument: "Calculated \(CalculatorTape.amount(total))")
        }
        typing = adding || tape.problem != nil
    }

    private func announceProblem() {
        if let problem = tape.problem {
            UIAccessibility.post(notification: .announcement, argument: problem)
        }
    }
}
