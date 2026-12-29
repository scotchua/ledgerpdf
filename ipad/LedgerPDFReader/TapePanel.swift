import SwiftUI

struct TapePanel: View {
    @Binding var tape: CalculatorTape
    let onEntry: () -> Void
    let close: () -> Void
    @FocusState private var typing: Bool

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
            // Keep ordinary entry stable during keyboard transitions. Only
            // reserve extra space when the validation message needs it.
            let short = bounds.size.height < (tape.problem == nil ? 234 : 300)
            VStack(spacing: 0) {
                if !short {
                    header
                    comparison
                } else {
                    compactComparison
                }
                ScrollViewReader { proxy in
                    ScrollView {
                        VStack(spacing: 0) {
                            HStack {
                                Text("LINE")
                                Text("AMOUNT").frame(maxWidth: .infinity, alignment: .trailing)
                                Text("RUNNING").frame(maxWidth: .infinity, alignment: .trailing)
                            }
                            .font(.caption.bold()).foregroundStyle(.secondary)
                            .padding(.leading, 12).padding(.trailing, 44).padding(.vertical, 10)
                            if tape.lines.isEmpty {
                                Text("Enter an amount below. Use ± for a deduction.")
                                    .font(.subheadline).foregroundStyle(.secondary).padding()
                            }
                            ForEach(Array(tape.lines.enumerated()), id: \.element.id) { index, line in
                                row(index, line)
                            }
                        }.frame(maxWidth: 520)
                    }
                    .scrollDismissesKeyboard(.interactively)
                    .onChange(of: tape.lines.count) { old, count in
                        if count > old, let id = tape.lines.last?.id { proxy.scrollTo(id, anchor: .bottom) }
                    }
                }
                Divider()
                editor
            }
        }
        .background(Color(uiColor: .secondarySystemGroupedBackground))
        .onChange(of: typing) { _, active in if active { onEntry() } }
    }

    // Keep all three figures together above the keyboard even when there is
    // only room for one line of controls and the editor.
    private var compactComparison: some View {
        HStack(spacing: 4) {
            compactFigure("Calculated", tape.calculated, id: "tape.total")
            Button {
                tape.begin(.stated)
                typing = true
            } label: {
                compactFigure("Stated", tape.stated, id: "tape.stated.value")
                    .contentShape(Rectangle())
            }
            .disabled(tape.editing)
            .accessibilityIdentifier("tape.stated")
            VStack(spacing: 1) {
                HStack(spacing: 3) {
                    if let difference = tape.difference {
                        Image(systemName: difference == 0 ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                            .foregroundStyle(accent).accessibilityHidden(true)
                    }
                    Text(compactStatus).font(.caption)
                }
                Text(tape.difference.map { CalculatorTape.amount($0, signed: true) } ?? "—")
                    .font(.subheadline.bold().monospacedDigit())
                    .accessibilityIdentifier("tape.delta")
            }
            .frame(maxWidth: .infinity)
            undoButton
            Button(action: close) {
                Image(systemName: "xmark.circle.fill").frame(width: 44, height: 44)
            }.accessibilityLabel("Hide tape").accessibilityIdentifier("tape.close")
        }
        .padding(.horizontal, 6)
        .background(accent.opacity(0.12))
    }

    private var compactStatus: String {
        guard let delta = tape.difference else { return "Difference" }
        return delta == 0 ? "Balanced" : delta > 0 ? "Above" : "Below"
    }

    private func compactFigure(_ title: String, _ cents: Int64?, id: String) -> some View {
        VStack(spacing: 1) {
            Text(title).font(.caption)
            Text(cents.map { CalculatorTape.amount($0) } ?? (id == "tape.total" ? "—" : "Unset"))
                .font(.subheadline.bold().monospacedDigit()).accessibilityIdentifier(id)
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
                Text("Session only · Synthetic use").font(.caption).foregroundStyle(.secondary)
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
            .disabled(tape.editing).accessibilityIdentifier("tape.stated")
            Divider()
            HStack {
                if let difference = tape.difference {
                    Image(systemName: difference == 0 ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                        .foregroundStyle(accent).accessibilityHidden(true)
                }
                Text(status).font(.subheadline.bold())
                Spacer()
                Text(tape.difference.map { CalculatorTape.amount($0, signed: true) } ?? "—")
                    .font(.headline.monospacedDigit()).accessibilityIdentifier("tape.delta")
            }.padding(.top, 7)
        }
        .frame(maxWidth: 490)
        .padding(.horizontal, 14).padding(.vertical, 9)
        .frame(maxWidth: .infinity)
        .background(accent.opacity(0.12))
    }

    private func row(_ index: Int, _ line: CalculatorTape.Line) -> some View {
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
                .monospacedDigit().padding(.leading, 12).frame(minHeight: 48).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Edit line \(index + 1), \(CalculatorTape.amount(line.cents)), running total \(CalculatorTape.amount(line.balance))")
            .accessibilityIdentifier("tape.edit.\(index)")
            Button(role: .destructive) { tape.remove(line.id); announceProblem() } label: {
                Image(systemName: "minus.circle").frame(width: 44, height: 44)
            }.accessibilityLabel("Delete line \(index + 1)")
        }
        .disabled(tape.editing)
        .background(tape.target == .edit(line.id) ? Color.teal.opacity(0.18) : Color.clear)
        .overlay(alignment: .bottom) { Divider() }
        .id(line.id)
    }

    private var editor: some View {
        VStack(spacing: 6) {
            if let problem = tape.problem {
                Text(problem).font(.caption).foregroundStyle(.red)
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
                    // The iPad decimal popover intercepts Add after a
                    // hardware shortcut. Use the signed numeric keyboard.
                    .keyboardType(.numbersAndPunctuation).focused($typing)
                    .onSubmit(submit)
                    .accessibilityLabel("Amount").accessibilityIdentifier("tape.input")
                if Locale.current.decimalSeparator != "." {
                    Button(".") { tape.input.append(".") }
                        .frame(width: 44, height: 44).accessibilityLabel("Decimal point")
                }
                if typing && tape.target == .newLine && tape.input.isEmpty {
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
