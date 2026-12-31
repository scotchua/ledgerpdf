import SwiftUI
import UIKit

@MainActor
final class ReaderDrafts: ObservableObject {
    enum Decision: Equatable {
        case resume(DraftTicket)
        case discard(DraftTicket)

        var ticket: DraftTicket {
            switch self {
            case .resume(let ticket), .discard(let ticket): return ticket
            }
        }
    }

    private struct Document: Equatable {
        let session: UUID
        let digest: String
    }

    private struct Change {
        let sender: UUID
        let digest: String
        let id: UUID?
        let uncertainRevision: UUID?
    }

    private enum Operation: Equatable {
        case saving, resuming(DraftTicket), discarding
    }

    static let changeNotification = Notification.Name("LedgerPDFDraftsChanged")
    // A store response can reach one window before another window's write
    // response. Register its intent on the main actor before starting I/O.
    private static var writingTickets: Set<UUID> = []
    private static var readingTickets: [UUID: UUID] = [:]
    private let sender = UUID()
    private var document: Document?
    @Published private var active: DraftTicket?
    @Published private var activeWriteUncertain = false
    @Published private var sceneActive = true
    @Published private var protectionRevoked = false
    private var listRequest = UUID()
    private var operationRequest = UUID()
    @Published private var operation: Operation?
    #if DEBUG
    @Published private(set) var testProtectionRevoked = false
    @Published private(set) var testHoldResume = false
    @Published private(set) var heldResume: (() -> Void)?
    #endif
    #if DEBUG && targetEnvironment(simulator)
    private var didStartTestWrite: (() -> Void)?
    #endif

    @Published private var tickets: [DraftTicket] = []
    @Published private(set) var presented = false
    @Published private(set) var loading = false
    @Published private(set) var hasList = false
    @Published private(set) var notice: String?
    @Published private(set) var problem: String?
    @Published private(set) var decision: Decision?

    var busy: Bool { operation != nil }
    var writing: Bool { operation == .saving || operation == .discarding }
    var access: Bool {
        #if DEBUG
        guard !testProtectionRevoked else { return false }
        #endif
        return sceneActive && !protectionRevoked && UIApplication.shared.isProtectedDataAvailable
    }
    var visibleTickets: [DraftTicket] { tickets.filter { isCurrent($0) } }
    var updating: Bool {
        guard let active else { return false }
        return isCurrent(active) && !activeChanged
    }
    var activeChanged: Bool {
        guard let active, isCurrent(active) else { return false }
        return activeWriteUncertain || (hasList && !visibleTickets.contains(active))
    }

    func track(session: UUID, digest: String) {
        reset()
        document = Document(session: session, digest: digest)
        refresh()
    }

    func reset() {
        dismiss()
        document = nil
        active = nil
        activeWriteUncertain = false
        operation = nil
        operationRequest = UUID()
        clearList()
    }

    func open() {
        guard document != nil else { return }
        notice = nil
        problem = nil
        presented = true
        refresh()
    }

    func close() {
        guard !writing else { return }
        dismiss()
    }

    private func dismiss() {
        cancelResume()
        decision = nil
        presented = false
    }

    func sceneDidChange(active: Bool) {
        sceneActive = active
        if active { refresh() } else { suspend() }
    }

    func protectedDataChanged(available: Bool) {
        protectionRevoked = !available
        if available { refresh() } else { suspend() }
    }

    private func suspend() {
        cancelResume()
        #if DEBUG
        testHoldResume = false
        #endif
        decision = nil
        notice = nil
        problem = nil
        clearList()
    }

    func changed(_ notification: Notification) {
        guard let change = notification.object as? Change,
              change.sender != sender, change.digest == document?.digest else { return }
        if let id = change.id {
            if decision?.ticket.id == id { decision = nil }
            if case .resuming(let ticket) = operation, ticket.id == id { cancelResume() }
            if let active, active.id == id {
                notice = nil
                if change.uncertainRevision == active.revision { activeWriteUncertain = true }
            }
        }
        refresh()
    }

    func refresh() {
        if let decision, !isCurrent(decision.ticket) { self.decision = nil }
        if case .resuming(let ticket) = operation, !isCurrent(ticket) { cancelResume() }
        guard let document, access else { return }
        let request = UUID()
        listRequest = request
        loading = true
        Task {
            let result = await Self.inStore { try DraftStore.shared.list(digest: document.digest) }
            guard listRequest == request, self.document == document, access else { return }
            loading = false
            switch result {
            case .success(let tickets):
                self.tickets = tickets
                hasList = true
                if let decision, !visibleTickets.contains(decision.ticket) {
                    self.decision = nil
                    problem = "That draft changed or expired. Choose an available draft."
                }
                if case .resuming(let ticket) = operation, !visibleTickets.contains(ticket) {
                    cancelResume()
                    problem = "That draft changed or expired. Choose an available draft."
                }
            case .failure:
                clearList()
                cancelResume()
                decision = nil
                if presented { problem = "Couldn’t check saved drafts. Close Drafts and try again." }
            }
        }
    }

    func ask(_ decision: Decision) {
        guard usable(decision.ticket) else { return }
        self.decision = decision
        problem = nil
        notice = nil
    }

    func cancelDecision() { decision = nil }

    func save(_ tape: CalculatorTape, for pdf: LocalPDF, updatingExisting: Bool) {
        guard access, presented, !busy, !loading, hasList, decision == nil,
              let document, document.session == pdf.tapeSessionID else { return }
        guard updatingExisting == updating else {
            problem = activeChanged ? "The active draft changed. Choose Save as New Draft to keep this tape."
                : "Choose the current save action to continue."
            refresh()
            return
        }
        let replacing = updatingExisting ? active : nil
        let data: Data
        do { data = try pdf.draftData(for: tape) }
        catch {
            problem = "Couldn’t prepare this tape for saving. Your live tape is still available."
            return
        }
        if let replacing, !isCurrent(replacing) {
            expiredSave()
            return
        }
        write(.saving, document: document, ticket: replacing) {
            try DraftStore.shared.save(data, digest: document.digest, replacing: replacing)
        }
    }

    private func expiredSave() {
        problem = "The saved draft expired. Choose Save Draft to start a new snapshot."
        refresh()
    }

    func discard(_ ticket: DraftTicket) {
        guard usable(ticket), decision == .discard(ticket), let document else { return }
        write(.discarding, document: document, ticket: ticket) {
            try DraftStore.shared.discard(ticket, digest: document.digest)
            return nil
        }
    }

    private func write(_ operation: Operation, document: Document, ticket: DraftTicket?,
                       action: @escaping @Sendable () throws -> DraftTicket?) {
        if let ticket {
            guard Self.writingTickets.insert(ticket.id).inserted else {
                problem = "Another window is updating this draft. Try again when it finishes."
                return
            }
            Self.readingTickets = Self.readingTickets.filter { $0.value != ticket.id }
        }
        let discarding = operation == .discarding
        let request = begin(operation)
        #if DEBUG && targetEnvironment(simulator)
        didStartTestWrite?()
        #endif
        Task {
            let result = await Self.inStore(action)
            if let ticket { Self.writingTickets.remove(ticket.id) }
            let change: Change
            switch result {
            case .success(let saved):
                change = Change(sender: sender, digest: document.digest, id: saved?.id ?? ticket?.id, uncertainRevision: nil)
            case .failure:
                change = Change(sender: sender, digest: document.digest, id: ticket?.id, uncertainRevision: ticket?.revision)
            }
            NotificationCenter.default.post(name: Self.changeNotification, object: change)
            guard operationRequest == request, self.document == document else { return }
            self.operation = nil
            switch result {
            case .success(let saved):
                if let saved {
                    active = saved
                    activeWriteUncertain = false
                }
                if discarding, active?.id == ticket?.id {
                    active = nil
                    activeWriteUncertain = false
                }
                if access {
                    notice = discarding ? "Saved draft discarded. Live tape kept."
                        : "Snapshot saved on this iPad."
                }
            case .failure:
                if let ticket, active == ticket { activeWriteUncertain = true }
                if access {
                    problem = discarding
                        ? "Couldn’t confirm that draft was discarded. Check the available drafts before trying again."
                        : "Couldn’t confirm that this snapshot was saved. Check the available drafts before trying again."
                }
            }
            refresh()
        }
    }

    func resume(_ ticket: DraftTicket, for pdf: LocalPDF, replace: @escaping (CalculatorTape) -> Void) {
        guard usable(ticket), decision == nil || decision == .resume(ticket),
              let document, document.session == pdf.tapeSessionID else { return }
        let request = begin(.resuming(ticket))
        Self.readingTickets[request] = ticket.id
        Task {
            let result = await Self.inStore { try DraftStore.shared.load(ticket, digest: document.digest) }
            guard canActivate(ticket, document: document, request: request) else { return }
            do {
                let candidate = try pdf.restoredTape(from: result.get())
                // Decoding can take time. Recheck the revision after PDFKit
                // validates the links, then check the deadline again on delivery.
                let latest = await Self.inStore { try DraftStore.shared.list(digest: document.digest) }
                guard canActivate(ticket, document: document, request: request) else { return }
                guard try latest.get().contains(ticket) else {
                    resumeFailed()
                    return
                }
                let finish = {
                    guard self.canActivate(ticket, document: document, request: request) else { return }
                    self.active = ticket
                    self.activeWriteUncertain = false
                    Self.readingTickets.removeValue(forKey: request)
                    self.operation = nil
                    replace(candidate)
                    self.dismiss()
                }
                #if DEBUG
                if testHoldResume {
                    heldResume = finish
                    return
                }
                #endif
                finish()
            } catch {
                resumeFailed()
            }
        }
    }

    private func canActivate(_ ticket: DraftTicket, document: Document, request: UUID) -> Bool {
        guard operationRequest == request, self.document == document, presented else { return false }
        guard access, isCurrent(ticket), visibleTickets.contains(ticket),
              Self.readingTickets[request] == ticket.id, !Self.writingTickets.contains(ticket.id) else {
            resumeFailed()
            return false
        }
        return true
    }

    private func resumeFailed() {
        cancelResume()
        if access { problem = "Couldn’t resume that draft. Your live tape is still available." }
        refresh()
    }

    private func begin(_ operation: Operation) -> UUID {
        decision = nil
        problem = nil
        notice = nil
        self.operation = operation
        operationRequest = UUID()
        return operationRequest
    }

    private func cancelResume() {
        guard case .resuming = operation else { return }
        Self.readingTickets.removeValue(forKey: operationRequest)
        operation = nil
        operationRequest = UUID()
        #if DEBUG
        heldResume = nil
        testHoldResume = false
        #endif
    }

    private func clearList() {
        listRequest = UUID()
        tickets = []
        loading = false
        hasList = false
    }

    private func usable(_ ticket: DraftTicket) -> Bool {
        guard access, presented, !busy, !loading else { return false }
        guard visibleTickets.contains(ticket), !Self.writingTickets.contains(ticket.id) else {
            decision = nil
            problem = "That draft changed or expired. Choose an available draft."
            refresh()
            return false
        }
        return true
    }

    private func isCurrent(_ ticket: DraftTicket) -> Bool {
        let now = Date()
        return now >= ticket.created && now < ticket.expires
    }

    private nonisolated static func inStore<Value: Sendable>(
        _ operation: @escaping @Sendable () throws -> Value
    ) async -> Result<Value, Error> {
        await Task.detached(priority: .userInitiated) { Result(catching: operation) }.value
    }

    #if DEBUG
    func toggleProtectionForTest() {
        testProtectionRevoked.toggle()
        if testProtectionRevoked { suspend() } else { refresh() }
    }

    func holdResumeForTest() { testHoldResume = true }

    func releaseResumeForTest() {
        let release = heldResume
        heldResume = nil
        testHoldResume = false
        release?()
    }
    #endif

    #if DEBUG && targetEnvironment(simulator)
    func matchesCompetingFixture(_ pdf: LocalPDF) -> Bool {
        document?.digest == pdf.sourceSHA256 && document?.session != pdf.tapeSessionID
    }

    func applyCompetingUpdate(_ tape: CalculatorTape, for pdf: LocalPDF, onWriteStart: @escaping () -> Void) {
        didStartTestWrite = onWriteStart
        defer { didStartTestWrite = nil }
        save(tape, for: pdf, updatingExisting: true)
    }
    #endif
}

#if DEBUG && targetEnvironment(simulator)
/// An independent reader coordinator and immutable session sharing the same
/// synthetic PDF. Its writes exercise the real store and notification path.
private struct DraftCompetitionProbe: View {
    @ObservedObject var primary: ReaderDrafts
    @StateObject private var secondary = ReaderDrafts()
    @State private var pdf: LocalPDF?
    @State private var original: DraftTicket?
    @State private var amended: CalculatorTape?
    @State private var triedHeldResume = false
    @State private var fixtureFailed = false

    var body: some View {
        VStack(alignment: .leading) {
            if pdf == nil {
                Button("Open second draft session", action: openFixture)
                    .accessibilityIdentifier("draft.test.competition.open")
            } else {
                Button("Resume original in second session", action: prepareUpdate)
                    .disabled(secondary.loading || secondary.busy || secondary.visibleTickets.isEmpty || amended != nil)
                    .accessibilityIdentifier("draft.test.competition.prepare")
                if let pdf, let amended {
                    Button("Update from second session") {
                        secondary.applyCompetingUpdate(amended, for: pdf) {
                            triedHeldResume = primary.heldResume != nil
                            primary.releaseResumeForTest()
                        }
                    }
                    .disabled(secondary.loading || secondary.busy || !secondary.updating || primary.heldResume == nil)
                    .accessibilityIdentifier("draft.test.competition.update")
                }
                Button("Discard from second session", action: discardOriginal)
                    .disabled(secondary.loading || secondary.busy || secondary.visibleTickets.isEmpty)
                    .accessibilityIdentifier("draft.test.competition.discard")
            }
            Text(status).accessibilityIdentifier("draft.test.competition.status")
        }
        .buttonStyle(.bordered)
    }

    private func openFixture() {
        let documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        guard let opened = try? LocalPDF.open(url: documents.appendingPathComponent("Statement.pdf")),
              primary.matchesCompetingFixture(opened) else {
            fixtureFailed = true
            return
        }
        pdf = opened
        secondary.track(session: opened.tapeSessionID, digest: opened.sourceSHA256)
        secondary.open()
    }

    private func prepareUpdate() {
        guard let pdf, let ticket = secondary.visibleTickets.first else { return }
        original = ticket
        secondary.resume(ticket, for: pdf) { tape in
            var next = tape
            next.input = "7.00"
            next.submit()
            amended = next
            // Resume closes the secondary panel after delivering its tape.
            Task { secondary.open() }
        }
    }

    private func discardOriginal() {
        guard let ticket = secondary.visibleTickets.first else { return }
        original = ticket
        secondary.ask(.discard(ticket))
        secondary.discard(ticket)
    }

    private var status: String {
        if fixtureFailed { return "Second fixture unavailable" }
        guard let original else { return "Waiting for second session" }
        guard !secondary.loading, !secondary.busy else { return "Changing original draft" }
        guard let revised = secondary.visibleTickets.first(where: { $0.id == original.id }) else {
            return "Original discarded"
        }
        guard triedHeldResume, revised.revision != original.revision else { return "Original available in second session" }
        guard revised.created == original.created, revised.expires == original.expires else {
            return "Original deadline changed"
        }
        if let new = primary.visibleTickets.first(where: { $0.id != original.id }) {
            return new.created > original.created && new.expires == new.created.addingTimeInterval(86_400)
                ? "Both deadlines verified" : "New deadline invalid"
        }
        return "Original deadline verified"
    }
}
#endif

struct DraftPanel: View {
    @ObservedObject var drafts: ReaderDrafts
    let hasLiveWork: Bool
    let onSave: (Bool) -> Void
    let onResume: (DraftTicket) -> Void
    @AccessibilityFocusState private var checkingDecision: Bool

    var body: some View {
        NavigationStack {
            ScrollViewReader { scroll in
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        Label("On this iPad only", systemImage: "lock.shield")
                            .font(.headline)
                            .foregroundStyle(.indigo)
                        Text("Save a snapshot of this tape, including pending input and Undo. Later edits stay unsaved until you update the draft.")
                        Text("Synthetic use only. Drafts are excluded from backups and expire 24 hours after the first save. Updating won’t extend that deadline. The app removes expired drafts when it can run unlocked.")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)

                        if !drafts.access {
                            Text("Unlock this iPad to use drafts.").accessibilityIdentifier("draft.unavailable")
                        } else {
                            availableDrafts
                        }
                        #if DEBUG
                        if ProcessInfo.processInfo.arguments.contains("--reader-draft-revocation") {
                            testingControls
                        }
                        #endif
                        #if DEBUG && targetEnvironment(simulator)
                        if ProcessInfo.processInfo.arguments.contains("--reader-draft-competition") {
                            DraftCompetitionProbe(primary: drafts)
                        }
                        #endif
                    }
                    .padding()
                    .frame(maxWidth: 560, alignment: .leading)
                    .frame(maxWidth: .infinity)
                }
                .onChange(of: drafts.decision) { _, next in
                    if next != nil {
                        scroll.scrollTo("confirmation", anchor: .top)
                        checkingDecision = true
                    }
                }
            }
            .navigationTitle("Tape Drafts")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(drafts.busy && !drafts.writing ? "Cancel Resume" : "Done", action: drafts.close)
                        .frame(minHeight: 44)
                        .keyboardShortcut(.escape, modifiers: [])
                        .disabled(drafts.writing)
                        .accessibilityIdentifier("draft.close")
                }
            }
        }
        .presentationDetents([.large])
        .interactiveDismissDisabled(drafts.writing)
    }

    private var availableDrafts: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let decision = drafts.decision {
                confirmation(decision).id("confirmation")
            } else {
                let updating = drafts.updating
                Button { onSave(updating) } label: {
                    Text(updating ? "Update Saved Draft" : drafts.activeChanged ? "Save as New Draft" : "Save Draft")
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderedProminent)
                .disabled(!hasLiveWork || drafts.loading || !drafts.hasList || drafts.busy)
                .accessibilityIdentifier("draft.save")
            }
            if let problem = drafts.problem {
                Text(problem).foregroundStyle(.primary)
                    .accessibilityIdentifier("draft.problem")
            }
            if let notice = drafts.notice {
                Text(notice).accessibilityIdentifier("draft.status")
            }
            if drafts.activeChanged {
                Text("The active draft changed or became unavailable. Save your live tape as a new snapshot with its own 24-hour deadline. Any earlier snapshot stays as it is.")
                    .foregroundStyle(.secondary)
                    .accessibilityIdentifier("draft.conflict")
            }
            if drafts.busy || drafts.loading {
                ProgressView(drafts.writing ? "Updating saved drafts…" : drafts.busy ? "Checking the saved tape…" : "Checking for saved drafts…")
                    .accessibilityIdentifier("draft.progress")
            }
            Text("For this PDF").font(.headline).accessibilityAddTraits(.isHeader)
            if drafts.hasList, drafts.visibleTickets.isEmpty {
                Text("No available drafts").foregroundStyle(.secondary).accessibilityIdentifier("draft.empty")
            }
            ForEach(Array(drafts.visibleTickets.enumerated()), id: \.element.id) { index, ticket in
                card(ticket, index: index)
            }
        }
    }

    private func confirmation(_ decision: ReaderDrafts.Decision) -> some View {
        let resuming = decision == .resume(decision.ticket)
        return VStack(alignment: .leading, spacing: 8) {
            Text(resuming ? "Replace your live tape?" : "Discard this saved draft?")
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
                .accessibilityFocused($checkingDecision)
                .accessibilityIdentifier("draft.confirm.title")
            Text(resuming
                 ? "Resuming this snapshot replaces your live entries, pending input, and Undo history."
                 : "Discard removes this saved snapshot and its Undo history. Your live tape stays available.")
            Text(identity(decision.ticket))
                .font(.footnote)
                .foregroundStyle(.secondary)
            ViewThatFits(in: .horizontal) {
                HStack { confirmAction(decision); cancelConfirmation }
                VStack(alignment: .leading) { confirmAction(decision); cancelConfirmation }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(.quaternary, in: RoundedRectangle(cornerRadius: 12))
    }

    private func confirmAction(_ decision: ReaderDrafts.Decision) -> some View {
        Button(role: .destructive) {
            switch decision {
            case .resume(let ticket): onResume(ticket)
            case .discard(let ticket): drafts.discard(ticket)
            }
        } label: {
            Text(decision == .resume(decision.ticket) ? "Replace Live Tape" : "Discard Saved Draft")
                .frame(minHeight: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.bordered)
        .disabled(drafts.loading || drafts.busy)
        .accessibilityIdentifier(decision == .resume(decision.ticket) ? "draft.confirm.resume" : "draft.confirm.discard")
    }

    private var cancelConfirmation: some View {
        Button(action: drafts.cancelDecision) {
            Text("Cancel").frame(minHeight: 44).contentShape(Rectangle())
        }
        .buttonStyle(.bordered)
        .accessibilityIdentifier("draft.confirm.cancel")
    }

    private func card(_ ticket: DraftTicket, index: Int) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(identity(ticket)).fontWeight(.semibold)
            Text("Expires \(ticket.expires.formatted(date: .abbreviated, time: .shortened))")
                .font(.footnote).foregroundStyle(.secondary)
            ViewThatFits(in: .horizontal) {
                HStack { resumeButton(ticket, index: index); discardButton(ticket, index: index) }
                VStack(alignment: .leading) { resumeButton(ticket, index: index); discardButton(ticket, index: index) }
            }
            .disabled(drafts.loading || drafts.busy || drafts.decision != nil)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(Color(uiColor: .secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 12))
        .accessibilityElement(children: .contain)
    }

    private func identity(_ ticket: DraftTicket) -> String {
        let created = ticket.created.formatted(date: .abbreviated, time: .shortened)
        return "\(created) · \(ticket.id.uuidString.prefix(8))"
    }

    private func resumeButton(_ ticket: DraftTicket, index: Int) -> some View {
        Button {
            if hasLiveWork { drafts.ask(.resume(ticket)) } else { onResume(ticket) }
        } label: {
            Text("Resume").frame(minHeight: 44).contentShape(Rectangle())
        }
        .buttonStyle(.bordered)
        .accessibilityHint("Open the snapshot saved \(identity(ticket))")
        .accessibilityIdentifier("draft.resume.\(index)")
    }

    private func discardButton(_ ticket: DraftTicket, index: Int) -> some View {
        Button(role: .destructive) { drafts.ask(.discard(ticket)) } label: {
            Text("Discard").frame(minHeight: 44).contentShape(Rectangle())
        }
        .buttonStyle(.bordered)
        .accessibilityHint("Discard the snapshot saved \(identity(ticket))")
        .accessibilityIdentifier("draft.discard.\(index)")
    }

    #if DEBUG
    private var testingControls: some View {
        VStack(alignment: .leading) {
            if drafts.heldResume != nil {
                Button("Release held resume", action: drafts.releaseResumeForTest)
                    .accessibilityIdentifier("draft.test.release")
            } else if !drafts.testHoldResume && !drafts.testProtectionRevoked {
                Button("Hold next resume", action: drafts.holdResumeForTest)
                    .accessibilityIdentifier("draft.test.hold")
            }
            Button(drafts.testProtectionRevoked ? "Restore availability" : "Revoke availability",
                   action: drafts.toggleProtectionForTest)
                .accessibilityIdentifier(drafts.testProtectionRevoked ? "draft.test.unlock" : "draft.test.revoke")
        }
        .buttonStyle(.bordered)
    }
    #endif
}
