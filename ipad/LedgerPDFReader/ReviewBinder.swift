import Foundation

/// A simulated review of immutable PDF evidence within one reader window.
struct ReviewBinder: Equatable {
    enum Role: String, CaseIterable {
        case preparer, reviewer

        var title: String {
            self == .preparer ? "Preparer" : "Reviewer"
        }
    }

    struct Document: Equatable {
        let session: UUID
        let digest: String
        let labels: [String]
    }

    struct Page: Identifiable, Equatable {
        let id: UUID
        let index: Int
        let label: String
        fileprivate(set) var marked = false
        fileprivate(set) var comments: [Comment] = []
        fileprivate(set) var tapes: [Snapshot] = []
        fileprivate var evidenceRevision = 0
        fileprivate var signOff: SignOff?

        var calculated: Int64? { try? ReviewBinder.checkedTotal(tapes) }
    }

    struct Comment: Identifiable, Equatable {
        let id: UUID
        let text: String
        let author: String
    }

    struct Snapshot: Identifiable, Equatable {
        let id: UUID
        let name: String
        let tape: CalculatorTape
    }

    enum State: String {
        case assigned, submitted, returned, resolved
    }

    struct Finding: Identifiable, Equatable {
        let id: UUID
        let pageID: UUID
        let text: String
        fileprivate(set) var state: State

        var assignee: Role? {
            switch state {
            case .assigned, .returned: return .preparer
            case .submitted: return .reviewer
            case .resolved: return nil
            }
        }
    }

    struct Event: Identifiable, Equatable {
        enum Kind: String {
            case create, role, mark, comment, editComment, addTape, replaceTape, removeTape
            case raise, correct, sendBack, resolve, reopen, sign, rollForward
            case legacySign, legacyComment, legacyFinding
        }

        let id: UUID
        let kind: Kind
        let revision: Int
        let documentSession: UUID
        let documentDigest: String
        let author: String
        let text: String
        let pageID: UUID?
        let findingID: UUID?
        let itemID: UUID?
    }

    fileprivate struct SignOff: Equatable {
        let session: UUID
        let digest: String
        let pageID: UUID
        let evidenceRevision: Int
    }

    enum Action {
        case role(Role)
        case mark(UUID, Bool)
        case comment(UUID, String)
        case editComment(UUID, UUID, String)
        case addTape(UUID, String, CalculatorTape)
        case replaceTape(UUID, UUID, CalculatorTape)
        case removeTape(UUID, UUID)
        case raise(UUID, String)
        case correct(UUID, String)
        case sendBack(UUID, String)
        case resolve(UUID, String)
        case reopen(UUID, String)
        case sign(UUID)
    }

    enum ReviewError: LocalizedError {
        case invalidDocument, stale, wrongRole, missingPage, missingItem, noChange
        case blankText, invalidTransition, openFindings, invalidTape, unverifiedEvidence
        case duplicateName, totalOverflow, invalidMapping, invalidImport, pendingReview

        var errorDescription: String? {
            switch self {
            case .invalidDocument: return "This PDF could not be verified for a review binder."
            case .stale: return "The review or PDF changed. Reopen the action using the current binder."
            case .wrongRole: return "The current simulated role cannot perform this action."
            case .missingPage: return "This page is unavailable in the current PDF."
            case .missingItem: return "This item is no longer available."
            case .noChange: return "There are no changes to apply."
            case .blankText: return "Enter a name, comment, or reason to continue."
            case .invalidTransition: return "The finding is not ready for this action."
            case .openFindings: return "Resolve the open findings on this page before signing off."
            case .invalidTape: return "Finish or clear the tape entry and check its amounts before taking a snapshot."
            case .unverifiedEvidence: return "The linked evidence could not be verified for this PDF."
            case .duplicateName: return "A snapshot with this name already exists on this page."
            case .totalOverflow: return "The snapshot totals are outside the supported range."
            case .pendingReview: return "Ask the reviewer to return or resolve submitted corrections before starting a new period."
            case .invalidMapping: return "Confirm a one-to-one page mapping to roll the binder forward."
            case .invalidImport: return "This synthetic review fixture cannot be imported for the current PDF."
            }
        }
    }

    private(set) var document: Document
    private(set) var pages: [Page]
    private(set) var findings: [Finding] = []
    private(set) var history: [Event] = []
    private(set) var role: Role = .preparer
    private(set) var revision = 0
    private var issuedPageIDs: Set<UUID> = []

    var unresolvedCount: Int { findings.filter { $0.state != .resolved }.count }
    var signedCount: Int { pages.filter(isCurrentSignOff).count }
    var isClean: Bool {
        !pages.isEmpty && pages.count == document.labels.count &&
            unresolvedCount == 0 && signedCount == pages.count
    }

    init(document: Document) throws {
        guard Self.valid(document) else { throw ReviewError.invalidDocument }
        self.document = document
        var issuedIDs: Set<UUID> = []
        pages = document.labels.enumerated().map { index, label in
            Page(id: Self.newPageID(in: &issuedIDs), index: index, label: label)
        }
        issuedPageIDs = issuedIDs
        record(.create, by: role.title, text: "Opened a review binder.")
    }

    func isSigned(_ pageID: UUID) -> Bool {
        pages.first { $0.id == pageID }.map(isCurrentSignOff) ?? false
    }

    func queue(_ role: Role) -> [Finding] {
        findings.filter { $0.assignee == role }
    }

    mutating func apply(_ action: Action, revision: Int, actor: Role, session: UUID,
                        verify: (TapeSource) -> Bool = { _ in false }) throws {
        try guardCurrent(revision: revision, actor: actor, session: session)
        var next = self
        next.revision += 1
        try next.perform(action, by: actor, verify: verify)
        self = next
    }

    mutating func rollForward(to document: Document, mapping: [UUID: Int], revision: Int,
                              actor: Role, session: UUID) throws {
        try guardCurrent(revision: revision, actor: actor, session: session)
        guard actor == .preparer else { throw ReviewError.wrongRole }
        guard Self.valid(document) else { throw ReviewError.invalidDocument }

        guard !findings.contains(where: { $0.state == .submitted }) else { throw ReviewError.pendingReview }
        let previousByID = Dictionary(uniqueKeysWithValues: pages.map { ($0.id, $0) })
        guard !mapping.isEmpty, Set(mapping.values).count == mapping.count,
              mapping.allSatisfy({ id, index in
                  guard let old = previousByID[id],
                        document.labels.indices.contains(index) else { return false }
                  return document.digest != self.document.digest || old.index == index
              }),
              document.digest != self.document.digest ||
                (document.labels == self.document.labels && mapping.count == pages.count),
              document.session != self.document.session || document.digest == self.document.digest else {
            throw ReviewError.invalidMapping
        }

        let idByIndex = Dictionary(uniqueKeysWithValues: mapping.map { ($0.value, $0.key) })
        var next = self
        var issued = issuedPageIDs
        next.document = document
        next.pages = document.labels.enumerated().map { index, label in
            Page(id: idByIndex[index] ?? Self.newPageID(in: &issued), index: index, label: label)
        }
        next.issuedPageIDs = issued
        next.revision += 1
        next.record(.rollForward, by: actor.title, text: "Rolled forward with a confirmed page mapping.")
        self = next
    }

    private static func valid(_ document: Document) -> Bool {
        !document.labels.isEmpty && document.digest.utf8.count == 64 &&
            document.digest.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
    }

    private static func newPageID(in issued: inout Set<UUID>) -> UUID {
        while true {
            let id = UUID()
            if issued.insert(id).inserted { return id }
        }
    }

    private func guardCurrent(revision: Int, actor: Role, session: UUID) throws {
        guard revision == self.revision, revision < Int.max, actor == role,
              session == document.session else { throw ReviewError.stale }
    }

    private func pageIndex(_ id: UUID) throws -> Int {
        guard let index = pages.firstIndex(where: { $0.id == id }) else { throw ReviewError.missingPage }
        return index
    }

    private static func requiredText(_ text: String) throws -> String {
        let normalized = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty else { throw ReviewError.blankText }
        return normalized
    }

    private func isCurrentSignOff(_ page: Page) -> Bool {
        page.signOff == signOff(for: page) && !hasOpenFindings(on: page.id)
    }

    private func signOff(for page: Page) -> SignOff {
        SignOff(session: document.session, digest: document.digest, pageID: page.id,
                evidenceRevision: page.evidenceRevision)
    }

    private func hasOpenFindings(on pageID: UUID) -> Bool {
        findings.contains { $0.pageID == pageID && $0.state != .resolved }
    }

    private mutating func invalidateEvidence(on index: Int) {
        pages[index].evidenceRevision = revision
        pages[index].signOff = nil
    }

    private mutating func record(_ kind: Event.Kind, by author: String, text: String,
                                 pageID: UUID? = nil, findingID: UUID? = nil, itemID: UUID? = nil) {
        history.append(Event(id: UUID(), kind: kind, revision: revision,
                             documentSession: document.session, documentDigest: document.digest,
                             author: author, text: text, pageID: pageID, findingID: findingID,
                             itemID: itemID))
    }

    private mutating func perform(_ action: Action, by actor: Role, verify: (TapeSource) -> Bool) throws {
        switch action {
        case let .role(next):
            guard actor != next else { throw ReviewError.noChange }
            role = next
            record(.role, by: actor.title, text: "Switched to \(next.title).")
        case let .mark(pageID, marked):
            guard actor == .preparer else { throw ReviewError.wrongRole }
            let index = try pageIndex(pageID)
            guard pages[index].marked != marked else { throw ReviewError.noChange }
            pages[index].marked = marked
            invalidateEvidence(on: index)
            record(.mark, by: actor.title, text: marked ? "Marked page." : "Cleared page mark.", pageID: pageID)
        case let .comment(pageID, text):
            guard actor == .preparer else { throw ReviewError.wrongRole }
            let index = try pageIndex(pageID)
            let comment = Comment(id: UUID(), text: try Self.requiredText(text), author: actor.title)
            pages[index].comments.append(comment)
            invalidateEvidence(on: index)
            record(.comment, by: actor.title, text: comment.text, pageID: pageID, itemID: comment.id)
        case let .editComment(pageID, commentID, text):
            guard actor == .preparer else { throw ReviewError.wrongRole }
            let index = try pageIndex(pageID)
            guard let position = pages[index].comments.firstIndex(where: { $0.id == commentID }) else {
                throw ReviewError.missingItem
            }
            let old = pages[index].comments[position]
            guard old.author == actor.title else { throw ReviewError.wrongRole }
            let text = try Self.requiredText(text)
            guard old.text != text else { throw ReviewError.noChange }
            pages[index].comments[position] = Comment(id: old.id, text: text, author: old.author)
            invalidateEvidence(on: index)
            record(.editComment, by: actor.title, text: text, pageID: pageID, itemID: commentID)
        case .addTape, .replaceTape, .removeTape:
            guard actor == .preparer else { throw ReviewError.wrongRole }
            try editTapes(action, by: actor, verify: verify)
        case let .raise(pageID, text):
            guard actor == .reviewer else { throw ReviewError.wrongRole }
            let index = try pageIndex(pageID)
            let finding = Finding(id: UUID(), pageID: pageID, text: try Self.requiredText(text), state: .assigned)
            findings.append(finding)
            invalidateEvidence(on: index)
            record(.raise, by: actor.title, text: finding.text, pageID: pageID, findingID: finding.id)
        case let .correct(id, text):
            guard actor == .preparer else { throw ReviewError.wrongRole }
            try changeFinding(id, from: [.assigned, .returned], to: .submitted, kind: .correct, by: actor, text: text)
        case let .sendBack(id, text):
            guard actor == .reviewer else { throw ReviewError.wrongRole }
            try changeFinding(id, from: [.submitted], to: .returned, kind: .sendBack, by: actor, text: text)
        case let .resolve(id, text):
            guard actor == .reviewer else { throw ReviewError.wrongRole }
            try changeFinding(id, from: [.submitted], to: .resolved, kind: .resolve, by: actor, text: text)
        case let .reopen(id, text):
            guard actor == .reviewer else { throw ReviewError.wrongRole }
            try changeFinding(id, from: [.resolved], to: .assigned, kind: .reopen, by: actor, text: text)
        case let .sign(pageID):
            guard actor == .reviewer else { throw ReviewError.wrongRole }
            let index = try pageIndex(pageID)
            guard !hasOpenFindings(on: pageID) else { throw ReviewError.openFindings }
            guard !isCurrentSignOff(pages[index]) else { throw ReviewError.noChange }
            for snapshot in pages[index].tapes {
                try verifySources(in: snapshot.tape, verify: verify)
            }
            pages[index].signOff = signOff(for: pages[index])
            record(.sign, by: actor.title, text: "Signed off this page.", pageID: pageID)
        }
    }

    private mutating func changeFinding(_ id: UUID, from allowed: Set<State>, to state: State, kind: Event.Kind,
                                        by actor: Role, text: String) throws {
        guard let index = findings.firstIndex(where: { $0.id == id }) else { throw ReviewError.missingItem }
        let current = findings[index]
        guard pages.contains(where: { $0.id == current.pageID }) else { throw ReviewError.missingPage }
        guard allowed.contains(current.state) else { throw ReviewError.invalidTransition }
        let reason = try Self.requiredText(text)
        findings[index].state = state
        if kind == .reopen, let page = pages.firstIndex(where: { $0.id == current.pageID }) {
            invalidateEvidence(on: page)
        }
        record(kind, by: actor.title, text: reason, pageID: current.pageID, findingID: id)
    }

    private mutating func editTapes(_ action: Action, by actor: Role, verify: (TapeSource) -> Bool) throws {
        let page: Int
        let snapshot: Snapshot
        let kind: Event.Kind
        switch action {
        case let .addTape(pageID, name, tape):
            page = try pageIndex(pageID)
            let name = try Self.requiredText(name)
            guard !pages[page].tapes.contains(where: { $0.name == name }) else { throw ReviewError.duplicateName }
            snapshot = Snapshot(id: UUID(), name: name, tape: try capture(tape, verify: verify))
            pages[page].tapes.append(snapshot)
            kind = .addTape
        case let .replaceTape(pageID, id, tape):
            page = try pageIndex(pageID)
            guard let position = pages[page].tapes.firstIndex(where: { $0.id == id }) else {
                throw ReviewError.missingItem
            }
            let previous = pages[page].tapes[position]
            snapshot = Snapshot(id: id, name: previous.name, tape: try capture(tape, verify: verify))
            guard previous != snapshot else { throw ReviewError.noChange }
            pages[page].tapes[position] = snapshot
            kind = .replaceTape
        case let .removeTape(pageID, id):
            page = try pageIndex(pageID)
            guard let position = pages[page].tapes.firstIndex(where: { $0.id == id }) else {
                throw ReviewError.missingItem
            }
            snapshot = pages[page].tapes.remove(at: position)
            kind = .removeTape
        default:
            throw ReviewError.invalidTransition
        }
        _ = try Self.checkedTotal(pages[page].tapes)
        invalidateEvidence(on: page)
        record(kind, by: actor.title, text: snapshot.name, pageID: pages[page].id, itemID: snapshot.id)
    }

    private func capture(_ tape: CalculatorTape, verify: (TapeSource) -> Bool) throws -> CalculatorTape {
        try verifySources(in: tape, verify: verify)
        guard let snapshot = tape.committedForReview() else { throw ReviewError.invalidTape }
        return snapshot
    }

    private func verifySources(in tape: CalculatorTape, verify: (TapeSource) -> Bool) throws {
        guard tape.matchesSourceBinding(sessionID: document.session, digest: document.digest) else {
            throw ReviewError.unverifiedEvidence
        }
        var sources = tape.lines.compactMap(\.source)
        if let stated = tape.statedSource { sources.append(stated) }
        for source in sources {
            guard source.sessionID == document.session, source.digest == document.digest,
                  document.labels.indices.contains(source.pageIndex), verify(source) else {
                throw ReviewError.unverifiedEvidence
            }
        }
    }

    private static func checkedTotal(_ tapes: [Snapshot]) throws -> Int64? {
        guard !tapes.isEmpty else { return nil }
        var subtotal: Int64 = 0
        for snapshot in tapes {
            guard let cents = snapshot.tape.calculated else { throw ReviewError.invalidTape }
            let (updated, overflow) = subtotal.addingReportingOverflow(cents)
            guard !overflow else { throw ReviewError.totalOverflow }
            subtotal = updated
        }
        return subtotal
    }
}

extension ReviewBinder {
    private struct LegacyEntry: Hashable {
        enum Kind: String { case sign, comment, finding }

        let kind: Kind
        let page: Int
        let author: String
        let text: String
    }

    /// Reads the frozen synthetic review schema. Historical approvals stay in the event list.
    static func importLegacy(_ data: Data, document: Document) throws -> Self {
        guard data.count <= 512 * 1024, String(data: data, encoding: .utf8) != nil,
              let package = try? StrictJSONParser.parse(Array(data)).root,
              let object = package.objectValue,
              object.hasOnlyKeys(["version", "digest", "count", "entries"]),
              object.value("version")?.intValue == 1,
              object.value("digest")?.stringValue == document.digest,
              object.value("count")?.intValue == Int64(document.labels.count),
              let entries = object.value("entries")?.arrayValue,
              Self.valid(document) else {
            throw ReviewError.invalidImport
        }

        var binder = try Self(document: document)
        var seen: Set<LegacyEntry> = []
        for value in entries {
            guard let entry = value.objectValue,
                  entry.hasOnlyKeys(["kind", "page", "author", "text"]),
                  let rawKind = entry.value("kind")?.stringValue, let kind = LegacyEntry.Kind(rawValue: rawKind),
                  let rawPage = entry.value("page")?.intValue, let index = Int(exactly: rawPage),
                  binder.pages.indices.contains(index),
                  let author = entry.value("author")?.stringValue, author == (kind == .comment ? "Legacy P" : "Legacy R"),
                  let rawText = entry.value("text")?.stringValue, let text = try? Self.requiredText(rawText),
                  seen.insert(LegacyEntry(kind: kind, page: index, author: author, text: text)).inserted else {
                throw ReviewError.invalidImport
            }
            binder.revision += 1
            let pageID = binder.pages[index].id
            switch kind {
            case .sign:
                binder.record(.legacySign, by: author, text: text, pageID: pageID)
            case .comment:
                let comment = Comment(id: UUID(), text: text, author: author)
                binder.pages[index].comments.append(comment)
                binder.record(.legacyComment, by: author, text: text, pageID: pageID, itemID: comment.id)
            case .finding:
                let finding = Finding(id: UUID(), pageID: pageID, text: text, state: .assigned)
                binder.findings.append(finding)
                binder.record(.legacyFinding, by: author, text: text, pageID: pageID, findingID: finding.id)
            }
        }
        return binder
    }
}
