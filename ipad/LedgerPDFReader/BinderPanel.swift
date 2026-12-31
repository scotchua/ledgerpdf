import SwiftUI
import PDFKit

/// One in-memory review per reader window. A tape draft never serializes this binding.
struct BinderPanel: View {
    @Binding var binder: ReviewBinder?
    let pdf: LocalPDF
    let tape: CalculatorTape
    let initialIndex: Int
    let jump: (Int) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var pageIndex = 0
    @State private var tab = SectionName.pages
    @State private var editor: Entry?
    @State private var warning: PanelWarning?

    private struct PanelWarning: Identifiable {
        let id = UUID()
        let message: String
        init(_ message: String) { self.message = message }
    }
    @State private var confirmation: Decision?

    private enum SectionName: String, CaseIterable {
        case pages = "Pages", queue = "Queue", history = "History"
    }

    private struct Entry: Identifiable {
        let id = UUID()
        let context: ReviewBinder
        let title: String
        let original: String
        let action: (String) -> ReviewBinder.Action
    }

    private enum Decision {
        case roll(ReviewBinder)
        case remove(ReviewBinder, UUID, UUID)
        case replace(ReviewBinder, UUID, UUID, CalculatorTape)
    }

    var body: some View {
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("--reader-binder-compact") {
            content.frame(maxWidth: 375).environment(\.dynamicTypeSize, .xxxLarge)
        } else { content }
        #else
        content
        #endif
    }

    private var content: some View {
        VStack(spacing: 0) {
            HStack {
                Label("Review Binder", systemImage: "books.vertical")
                    .font(.headline).accessibilityAddTraits(.isHeader)
                Spacer()
                Button { dismiss() } label: {
                    Text("Done").bold().frame(minWidth: 52, minHeight: 48)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain).foregroundStyle(.indigo)
                .keyboardShortcut(.cancelAction)
                .accessibilityIdentifier("binder.close")
            }.padding(.horizontal, 16).padding(.vertical, 6)
            Divider()
            if let notice = warning {
                HStack {
                    Label(notice.message, systemImage: "exclamationmark.triangle")
                        .font(.subheadline).accessibilityIdentifier("binder.warning")
                    Spacer()
                    Button("Dismiss") { warning = nil }.frame(minHeight: 44)
                }
                .padding(.horizontal).background(.orange.opacity(0.14))
                .id(notice.id)
                .onAppear { UIAccessibility.post(notification: .announcement, argument: notice.message) }
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text("Review simulation · Only in this window. Closing the PDF or quitting discards binder work.")
                        .font(.subheadline).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("binder.disclosure")
                    if let b = binder {
                        summary(b)
                        sections
                        switch tab {
                        case .pages:
                            if b.pages.indices.contains(pageIndex) { pageView(b, b.pages[pageIndex]) }
                        case .queue: queue(b)
                        case .history: history(b)
                        }
                    } else { introduction }
                }
                .frame(maxWidth: 620, alignment: .leading)
                .padding()
                .frame(maxWidth: .infinity)
            }
            .accessibilityIdentifier("binder.scroll")
            .background(Color(uiColor: .systemGroupedBackground))
        }
        .onAppear { pageIndex = initialIndex }
        .sheet(item: $editor) { entry in
            BinderEntryForm(title: entry.title, original: entry.original, role: entry.context.role.title) { text in
                do {
                    try commit(entry.action(text), from: entry.context)
                    editor = nil
                    return nil
                } catch { return error.localizedDescription }
            }
        }
        .alert("Confirm change", isPresented: Binding(get: { confirmation != nil },
                set: { if !$0 { confirmation = nil } }), presenting: confirmation) { decision in
            switch decision {
            case .roll(let b):
                Button("Roll Forward", role: .destructive) { roll(b) }.accessibilityIdentifier("binder.confirmRoll")
            case .replace(let b, let page, let item, let snapshot):
                Button("Replace Tape", role: .destructive) { send(.replaceTape(page, item, snapshot), b) }
            case .remove(let b, let page, let item):
                Button("Remove Tape", role: .destructive) { send(.removeTape(page, item), b) }
            }
            Button("Cancel", role: .cancel) {}
        } message: { decision in
            switch decision {
            case .roll:
                Text("Keep the same PDF and physical page order for a new review. Findings and history carry forward. This clears all sign-offs, marks, page comments and attached tapes. The live calculator stays unchanged.")
            case .replace: Text("Replace this snapshot with the current tape and invalidate this page’s sign-off? The snapshot name stays the same.")
            case .remove: Text("Remove this snapshot and invalidate this page’s sign-off? The live calculator stays unchanged.")
            }
        }
    }

    private var introduction: some View {
        VStack(alignment: .leading, spacing: 18) {
            Image(systemName: "books.vertical").font(.largeTitle).foregroundStyle(.indigo)
            Text("Review this PDF").font(.title2.bold())
            Text("Import all \(pdf.pageCount) pages. Attach calculator snapshots and notes, then switch roles to return findings or sign off individual pages.")
            Text("The original PDF stays unchanged. Saved tape drafts don’t include this review.")
                .font(.subheadline).foregroundStyle(.secondary)
            Button("Create Binder") { create(legacy: false) }
                .buttonStyle(.borderedProminent).controlSize(.large)
                .accessibilityIdentifier("binder.create")
            #if DEBUG
            if pdf.sourceSHA256 == "2385c9e52611173e2b3745c2187b6a9a11b1d49cc20b35a930605a6b86ed4728" {
                Button("Import Synthetic Review") { create(legacy: true) }
                    .frame(minHeight: 44).accessibilityIdentifier("binder.legacy")
            }
            #endif
        }.binderCard()
    }

    private func summary(_ b: ReviewBinder) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ViewThatFits(in: .horizontal) {
                HStack {
                    headline(b).fixedSize(horizontal: true, vertical: false)
                    Spacer()
                    roleButton(b).fixedSize(horizontal: true, vertical: false)
                }
                VStack(alignment: .leading) { headline(b); roleButton(b) }
            }
            ProgressView(value: Double(b.signedCount), total: Double(b.pages.count))
                .tint(b.isClean ? .teal : .indigo)
                .accessibilityHidden(true)
            Text("\(b.signedCount) of \(b.pages.count) signed · \(b.unresolvedCount) open")
                .font(.subheadline.monospacedDigit()).accessibilityIdentifier("binder.status")
        }.binderCard()
    }

    private func headline(_ b: ReviewBinder) -> some View {
        Text(b.isClean ? "Review complete" : "Review needed")
            .font(.title3.bold()).fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("binder.clean")
    }

    private func roleButton(_ b: ReviewBinder) -> some View {
        Button {
            send(.role(b.role == .preparer ? .reviewer : .preparer), b)
        } label: {
            Label(b.role.title, systemImage: "person.2").frame(minHeight: 32)
        }
        .buttonStyle(.bordered).tint(.indigo)
        .accessibilityHint("Switch simulated role").accessibilityIdentifier("binder.role")
    }

    private var sections: some View {
        HStack(spacing: 4) {
            ForEach(SectionName.allCases, id: \.self) { section in
                Button { tab = section } label: {
                    Text(section.rawValue).font(.subheadline.bold())
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(tab == section ? Color.indigo : .clear, in: RoundedRectangle(cornerRadius: 10))
                        .foregroundStyle(tab == section ? Color.white : .primary)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(tab == section ? .isSelected : [])
                .accessibilityIdentifier("binder." + section.rawValue.lowercased())
            }
        }.padding(4).background(.quaternary, in: RoundedRectangle(cornerRadius: 13))
    }

    private func pageView(_ b: ReviewBinder, _ page: ReviewBinder.Page) -> some View {
        let blocked = b.findings.filter { $0.pageID == page.id && $0.state != .resolved }.count
        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Button { if pageIndex > 0 { pageIndex -= 1 } } label: {
                        Image(systemName: "chevron.left").frame(width: 44, height: 44)
                    }.disabled(pageIndex == 0).accessibilityLabel("Previous page").accessibilityIdentifier("binder.page.previous")
                    Spacer()
                    Text("Page \(page.index + 1) of \(b.pages.count)").font(.headline)
                        .accessibilityIdentifier("binder.pageLabel")
                    Spacer()
                    Button { if pageIndex + 1 < b.pages.count { pageIndex += 1 } } label: {
                        Image(systemName: "chevron.right").frame(width: 44, height: 44)
                    }.disabled(pageIndex + 1 >= b.pages.count).accessibilityLabel("Next page").accessibilityIdentifier("binder.page.next")
                }
                Text("Label  \(ReaderPageLabel.display(page.label))").font(.footnote).foregroundStyle(.secondary)
                Label(b.isSigned(page.id) ? "Signed off" : "Awaiting sign-off", systemImage: b.isSigned(page.id) ? "checkmark.seal.fill" : "circle.dashed")
                    .font(.headline)
                if blocked > 0 { Text("Open findings on this page · \(blocked)").font(.subheadline) }
                Button("View in PDF") { jump(page.index) }.frame(minHeight: 44).accessibilityIdentifier("binder.jump")
                if b.role == .preparer {
                    adaptive {
                        Button(page.marked ? "Clear Mark" : "Mark Checked") { send(.mark(page.id, !page.marked), b) }
                            .accessibilityIdentifier("binder.mark")
                        Button("Comment") { start(b, "Add Comment") { .comment(page.id, $0) } }
                            .accessibilityIdentifier("binder.comment")
                    }
                    if b.isSigned(page.id) { Text("Editing evidence clears this sign-off.").font(.footnote) }
                } else {
                    if page.marked { Label("Checked by preparer", systemImage: "checkmark") }
                    adaptive {
                        Button("Raise Finding") { start(b, "Assign to Preparer") { .raise(page.id, $0) } }
                            .accessibilityIdentifier("binder.raise")
                        Button("Sign Off") { send(.sign(page.id), b) }
                            .disabled(blocked > 0 || b.isSigned(page.id)).accessibilityIdentifier("binder.sign")
                    }
                }
            }.binderCard()
            tapes(b, page)
            ForEach(Array(page.comments.enumerated()), id: \.element.id) { i, note in
                VStack(alignment: .leading, spacing: 6) {
                    Text(note.author).font(.caption.bold()).foregroundStyle(.secondary)
                    Text(note.text).accessibilityIdentifier("binder.note.\(i)")
                    if b.role == .preparer && note.author == b.role.title {
                        Button("Edit Comment") {
                            start(b, "Edit Comment", note.text) { .editComment(page.id, note.id, $0) }
                        }.frame(minHeight: 44)
                    }
                }.binderCard()
            }
            if b.role == .preparer {
                Button("Roll Forward on This PDF") { confirmation = .roll(b) }
                    .frame(minHeight: 44).accessibilityIdentifier("binder.roll")
            }
        }
    }

    private func tapes(_ b: ReviewBinder, _ page: ReviewBinder.Page) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("Tape snapshots").font(.headline)
                Spacer()
                if let total = page.calculated { Text(CalculatorTape.amount(total)).monospacedDigit() }
            }
            if b.role == .preparer {
                Button {
                    start(b, "Attach Current Tape") { .addTape(page.id, $0, tape) }
                } label: {
                    Label("Attach Current Tape", systemImage: "plus.circle").frame(minHeight: 44)
                }
                .disabled(tape.committedForReview() == nil)
                .accessibilityIdentifier("binder.attach")
                if let amount = tape.calculated, !tape.editing, tape.problem == nil {
                    Text("Live total  \(CalculatorTape.amount(amount))").font(.subheadline)
                } else {
                    Text("Finish a tape entry in the calculator to attach a snapshot.").font(.footnote).foregroundStyle(.secondary)
                }
            }
            ForEach(Array(page.tapes.enumerated()), id: \.element.id) { i, snapshot in
                Divider()
                let total = snapshot.tape.calculated.map { CalculatorTape.amount($0) } ?? "Unknown"
                Text("\(snapshot.name) · \(total)").font(.body.bold()).monospacedDigit()
                    .accessibilityIdentifier("binder.tape.\(i)")
                DisclosureGroup("View entries") {
                    ForEach(snapshot.tape.lines) { line in
                        VStack(alignment: .leading) {
                            Text(CalculatorTape.amount(line.cents, signed: true)).monospacedDigit()
                            if let source = line.source { sourceButton(source) }
                        }.frame(maxWidth: .infinity, alignment: .leading)
                    }
                    if let stated = snapshot.tape.stated {
                        Text("Stated  \(CalculatorTape.amount(stated))")
                        if let source = snapshot.tape.statedSource { sourceButton(source) }
                    }
                    if let delta = snapshot.tape.difference {
                        Text("Difference  \(CalculatorTape.amount(delta, signed: true))")
                    }
                    if b.role == .preparer {
                        Button("Replace with Live Tape") {
                            confirmation = .replace(b, page.id, snapshot.id, tape)
                        }.frame(minHeight: 44)
                        .disabled(tape.committedForReview() == nil)
                        Button("Remove Snapshot", role: .destructive) {
                            confirmation = .remove(b, page.id, snapshot.id)
                        }.frame(minHeight: 44)
                    }
                }
            }
        }.binderCard()
    }

    private func sourceButton(_ source: TapeSource) -> some View {
        Button("View source page \(source.pageIndex + 1)") {
            guard pdf.verifiedTapeMatch(for: source) != nil else {
                warning = PanelWarning("This source can’t be verified.")
                return
            }
            jump(source.pageIndex)
        }.frame(minHeight: 44)
    }

    private func queue(_ b: ReviewBinder) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            let resolved = b.findings.count - b.unresolvedCount
            Text("Preparer \(b.queue(.preparer).count) · Reviewer \(b.queue(.reviewer).count) · Resolved \(resolved)")
                .font(.subheadline.bold()).accessibilityIdentifier("binder.counts")
            if b.findings.isEmpty { Text("No findings yet").foregroundStyle(.secondary) }
            ForEach(Array(b.findings.enumerated()), id: \.element.id) { i, f in
                VStack(alignment: .leading, spacing: 10) {
                    Text("Finding \(i + 1) · \(f.state.rawValue.capitalized)").font(.headline)
                    Text(f.text).accessibilityIdentifier("binder.finding.\(i)")
                    if let owner = f.assignee { Label(owner.title, systemImage: "person").font(.subheadline) }
                    if let page = b.pages.first(where: { $0.id == f.pageID }) {
                        Button("Review page \(page.index + 1)") {
                            pageIndex = page.index
                            tab = .pages
                        }.frame(minHeight: 44)
                    } else {
                        Label("Page removed · Source unavailable", systemImage: "exclamationmark.triangle")
                    }
                    if let latest = b.history.last(where: { $0.findingID == f.id }), latest.text != f.text {
                        Text("\(latest.author) · \(latest.text)").font(.subheadline).foregroundStyle(.secondary)
                    }
                    if b.pages.contains(where: { $0.id == f.pageID }) {
                        if f.assignee == .preparer && b.role == .preparer {
                            Button("Submit Correction") { start(b, "Submit Correction") { .correct(f.id, $0) } }
                                .buttonStyle(.bordered).controlSize(.large).accessibilityIdentifier("binder.correct.\(i)")
                        } else if b.role == .reviewer && f.state == .submitted {
                            adaptive {
                                Button("Return") { start(b, "Return to Preparer") { .sendBack(f.id, $0) } }
                                    .accessibilityIdentifier("binder.return.\(i)")
                                Button("Resolve") { start(b, "Resolve Finding") { .resolve(f.id, $0) } }
                                    .accessibilityIdentifier("binder.resolve.\(i)")
                            }
                        } else if b.role == .reviewer && f.state == .resolved {
                            Button("Reopen") { start(b, "Reopen Finding") { .reopen(f.id, $0) } }
                                .frame(minHeight: 44).accessibilityIdentifier("binder.reopen.\(i)")
                        }
                    }
                }.binderCard()
            }
        }
    }

    private func history(_ b: ReviewBinder) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(b.history.enumerated().reversed()), id: \.element.id) { i, event in
                VStack(alignment: .leading, spacing: 5) {
                    Text("#\(i + 1) · \(event.author) · \(event.kind.title)").font(.subheadline.bold()).foregroundStyle(.indigo)
                    if let id = event.findingID, let number = b.findings.firstIndex(where: { $0.id == id }) {
                        Text("Finding \(number + 1)").font(.caption.bold())
                    }
                    Text(event.text).accessibilityIdentifier("binder.event.\(i)")
                    if let id = event.pageID {
                        let label = b.pages.first { $0.id == id }.map { "Page \($0.index + 1)" } ?? "Removed page"
                        Text(label).font(.footnote).foregroundStyle(.secondary)
                    }
                }.binderCard()
            }
        }
    }

    private func adaptive<C: View>(@ViewBuilder _ actions: () -> C) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack { actions() }.fixedSize(horizontal: true, vertical: false)
            VStack(alignment: .leading) { actions() }
        }.buttonStyle(.bordered).controlSize(.large)
    }

    private func create(legacy: Bool) {
        guard binder == nil else { return }
        var labels = [String]()
        for index in 0..<pdf.pageCount {
            guard let label = pdf.document.page(at: index)?.label ?? pdf.page(at: index)?.label else {
                warning = PanelWarning("Page information is unavailable.")
                return
            }
            labels.append(label)
        }
        let document = ReviewBinder.Document(session: pdf.tapeSessionID, digest: pdf.sourceSHA256, labels: labels)
        do {
            if legacy {
                #if DEBUG
                let sample = """
                {"version":1,"digest":"2385c9e52611173e2b3745c2187b6a9a11b1d49cc20b35a930605a6b86ed4728","count":4,
                 "entries":[{"kind":"sign","page":0,"author":"Legacy R","text":"Checked"},
                 {"kind":"comment","page":0,"author":"Legacy P","text":"Prior note"},
                 {"kind":"finding","page":1,"author":"Legacy R","text":"Check balance"}]}
                """
                binder = try ReviewBinder.importLegacy(Data(sample.utf8), document: document)
                #endif
            } else { binder = try ReviewBinder(document: document) }
        } catch { warning = PanelWarning(error.localizedDescription) }
    }

    private func start(_ b: ReviewBinder, _ title: String, _ original: String = "",
                       action: @escaping (String) -> ReviewBinder.Action) {
        editor = Entry(context: b, title: title, original: original, action: action)
    }

    private func commit(_ action: ReviewBinder.Action, from b: ReviewBinder) throws {
        guard var current = binder, current.document.digest == pdf.sourceSHA256 else {
            throw ReviewBinder.ReviewError.stale
        }
        try current.apply(action, revision: b.revision, actor: b.role, session: pdf.tapeSessionID) {
            pdf.verifiedTapeMatch(for: $0) != nil
        }
        binder = current
        warning = nil
    }

    private func send(_ action: ReviewBinder.Action, _ b: ReviewBinder) {
        do { try commit(action, from: b) } catch { warning = PanelWarning(error.localizedDescription) }
    }

    private func roll(_ b: ReviewBinder) {
        guard var current = binder, current.document == b.document, b.document.digest == pdf.sourceSHA256 else {
            warning = PanelWarning(ReviewBinder.ReviewError.stale.localizedDescription)
            return
        }
        do {
            let mapping = Dictionary(uniqueKeysWithValues: b.pages.map { ($0.id, $0.index) })
            try current.rollForward(to: b.document, mapping: mapping, revision: b.revision,
                                    actor: b.role, session: pdf.tapeSessionID)
            binder = current
            warning = nil
        } catch { warning = PanelWarning(error.localizedDescription) }
    }
}

private extension View {
    func binderCard() -> some View {
        frame(maxWidth: .infinity, alignment: .leading).padding(16)
            .background(Color(uiColor: .secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 16))
    }
}

private struct BinderEntryForm: View {
    let title: String
    let original: String
    let role: String
    let submit: (String) -> String?
    @State private var value = ""
    @State private var problem: String?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField(title.contains("Tape") || title.contains("Snapshot") ? "Tape name" : "Enter details",
                              text: $value, axis: .vertical)
                        .lineLimit(2...6)
                        .accessibilityIdentifier("binder.text")
                    if let problem { Text(problem).foregroundStyle(.red) }
                } header: { Text("Simulated \(role)") }
            }
            .onAppear { value = original }
            .navigationTitle(title).navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Confirm") {
                        problem = submit(value)
                        if let problem {
                            UIAccessibility.post(notification: .announcement, argument: problem)
                        }
                    }
                        .keyboardShortcut(.defaultAction)
                        .disabled(value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        .accessibilityIdentifier("binder.commit")
                }
            }
        }
        .interactiveDismissDisabled(value != original)
    }
}

private extension ReviewBinder.Event.Kind {
    var title: String {
        switch self {
        case .create: return "Created review"
        case .role: return "Changed role"
        case .mark: return "Updated mark"
        case .comment: return "Added comment"
        case .editComment: return "Edited comment"
        case .addTape: return "Attached tape"
        case .replaceTape: return "Replaced tape"
        case .removeTape: return "Removed tape"
        case .raise: return "Assigned to preparer"
        case .correct: return "Submitted correction"
        case .sendBack: return "Returned to preparer"
        case .resolve: return "Resolved"
        case .reopen: return "Reopened"
        case .sign: return "Signed off"
        case .rollForward: return "Started new period"
        case .legacySign: return "Historical sign-off only"
        case .legacyComment: return "Imported comment"
        case .legacyFinding: return "Imported finding"
        }
    }
}
