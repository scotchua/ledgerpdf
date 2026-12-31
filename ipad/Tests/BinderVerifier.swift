import CoreGraphics
import Foundation

private typealias Binder = ReviewBinder

private struct CheckFailure: Error, CustomStringConvertible {
    let description: String
}

private func require(_ condition: @autoclosure () -> Bool, _ message: String) throws {
    if !condition() { throw CheckFailure(description: message) }
}

private func present<Value>(_ value: Value?, _ message: String) throws -> Value {
    guard let value else { throw CheckFailure(description: message) }
    return value
}

private func deny(_ description: String, _ action: () throws -> Void) throws {
    do {
        try action()
    } catch {
        return
    }
    throw CheckFailure(description: "\(description): unexpectedly succeeded")
}

private struct Counts: Equatable {
    let unresolved: Int
    let preparer: Int
    let reviewer: Int
    let resolved: Int
    let signed: Int
    let orphanedOpen: Int
    let clean: Bool

    init(_ binder: Binder) {
        let pageIDs = Set(binder.pages.map(\.id))
        unresolved = binder.unresolvedCount
        preparer = binder.queue(.preparer).count
        reviewer = binder.queue(.reviewer).count
        resolved = binder.findings.filter { $0.state == .resolved }.count
        signed = binder.signedCount
        orphanedOpen = binder.findings.filter { $0.state != .resolved && !pageIDs.contains($0.pageID) }.count
        clean = binder.isClean
    }

    init(_ columns: [Substring]) throws {
        let counts = columns[3...8].compactMap { Int($0) }
        guard counts.count == 6, counts.allSatisfy({ $0 >= 0 }), let clean = Bool(String(columns[9])) else {
            throw CheckFailure(description: "Invalid count or clean flag for fixture step \(columns[0])")
        }
        unresolved = counts[0]
        preparer = counts[1]
        reviewer = counts[2]
        resolved = counts[3]
        signed = counts[4]
        orphanedOpen = counts[5]
        self.clean = clean
    }
}

private struct Preset {
    let id: String
    let role: Binder.Role
    let action: String
    let counts: Counts

    static func load(_ url: URL) throws -> [Self] {
        let lines = try String(contentsOf: url, encoding: .utf8).split(whereSeparator: \.isNewline)
        try require(lines.first == "id,actor,action,unresolved,withPreparer,withReviewer,resolved,validSignoffs,orphanedOpen,clean",
                    "Unexpected preset header")
        let presets = try lines.dropFirst().map { line in
            let columns = line.split(separator: ",", omittingEmptySubsequences: false)
            guard columns.count == 10, columns[1] == "P" || columns[1] == "R" else {
                throw CheckFailure(description: "Invalid preset row \(line)")
            }
            return Self(id: String(columns[0]), role: columns[1] == "P" ? .preparer : .reviewer,
                        action: String(columns[2]), counts: try Counts(columns))
        }
        let ids = (1...22).map { String(format: "%02d", $0) } + ["12a", "12b"]
        try require(presets.map(\.id) == ids, "Missing, duplicate or reordered preset checkpoints")
        return presets
    }
}

private let evidence = Binder.Document(
    session: UUID(uuidString: "AEFCF5AC-6211-4F58-B8FF-94B47AA17001")!,
    digest: "2385c9e52611173e2b3745c2187b6a9a11b1d49cc20b35a930605a6b86ed4728",
    labels: ["Cover", "Support", "", "Support"]
)

private let replacement = Binder.Document(
    session: UUID(uuidString: "AEFCF5AC-6211-4F58-B8FF-94B47AA17002")!,
    digest: "731d89802ad4be3eb3a584382b680fe6d25cca73437710dcdbae8ae22ada05fb",
    labels: ["Support", "Cover", "", "Support"]
)

private func author(_ role: Binder.Role) -> String {
    role == .preparer ? "Preparer" : "Reviewer"
}

private func changeRole(_ binder: inout Binder, to role: Binder.Role) throws {
    guard binder.role != role else { return }
    let revision = binder.revision
    try binder.apply(.role(role), revision: revision, actor: binder.role, session: binder.document.session)
    try require(binder.role == role && binder.revision > revision, "Role change must advance the revision")
}

private func expectedKind(_ action: Binder.Action) -> Binder.Event.Kind {
    switch action {
    case .role: return .role
    case .mark: return .mark
    case .comment: return .comment
    case .editComment: return .editComment
    case .addTape: return .addTape
    case .replaceTape: return .replaceTape
    case .removeTape: return .removeTape
    case .raise: return .raise
    case .correct: return .correct
    case .sendBack: return .sendBack
    case .resolve: return .resolve
    case .reopen: return .reopen
    case .sign: return .sign
    }
}

private func commit(_ binder: inout Binder, _ action: Binder.Action, pageID: UUID,
                    note: String? = nil, verify: (TapeSource) -> Bool = { _ in false }) throws {
    let old = binder
    try binder.apply(action, revision: old.revision, actor: old.role, session: old.document.session, verify: verify)
    try require(binder.revision > old.revision, "A committed action did not advance the binder revision")
    try require(Array(binder.history.prefix(old.history.count)) == old.history, "Committed action overwrote prior history")
    let appended = binder.history.dropFirst(old.history.count)
    let attributed = appended.filter {
        $0.author == author(old.role) && $0.pageID == pageID && $0.kind == expectedKind(action)
            && $0.revision == binder.revision
    }
    try require(!attributed.isEmpty, "Missing action attribution for the original logical page")
    if let note {
        try require(attributed.contains { $0.text.contains(note) }, "History omitted the recorded action text")
    }
}

private func unchanged(_ before: Binder, _ after: Binder, _ description: String) throws {
    try require(before == after && before.revision == after.revision && before.history == after.history
                && before.document == after.document && before.role == after.role && Counts(before) == Counts(after),
                "\(description): changed live state")
}

private func refuse(_ action: Binder.Action, in binder: Binder, _ description: String,
                    revision: Int? = nil, actor: Binder.Role? = nil, session: UUID? = nil,
                    verify: (TapeSource) -> Bool = { _ in false }) throws {
    var candidate = binder
    try deny(description) {
        try candidate.apply(action, revision: revision ?? binder.revision, actor: actor ?? binder.role,
                            session: session ?? binder.document.session, verify: verify)
    }
    try unchanged(binder, candidate, description)
}

private func noop(_ action: Binder.Action, in binder: Binder, _ description: String) throws {
    var candidate = binder
    do {
        try candidate.apply(action, revision: binder.revision, actor: binder.role, session: binder.document.session)
    } catch {
        try unchanged(binder, candidate, description)
        return
    }
    try unchanged(binder, candidate, description)
}

private func makeTape(_ rows: [Int64], stated: Int64? = nil) throws -> CalculatorTape {
    var tape = CalculatorTape()
    if let stated {
        tape.begin(.stated)
        tape.input = CalculatorTape.amount(stated)
        tape.submit()
        try require(tape.problem == nil && tape.stated == stated, "Invalid synthetic stated control")
    }
    for value in rows {
        tape.input = CalculatorTape.amount(value)
        tape.submit()
        try require(tape.problem == nil && tape.lines.last?.cents == value, "Invalid synthetic row control")
    }
    return tape
}

private struct Script {
    var binder: Binder
    let pageA: UUID
    let pageB: UUID
    let pageC: UUID
    let pageD: UUID
    var findingA: UUID?
    var findingB: UUID?
    var forkAt12: Binder?
    var states: [String: Binder] = [:]

    init() throws {
        binder = try Binder(document: evidence)
        try require(binder.pages.count == 4, "The preset requires four physical pages")
        (pageA, pageB, pageC, pageD) = (binder.pages[0].id, binder.pages[1].id, binder.pages[2].id, binder.pages[3].id)
        try require(Set(binder.pages.map(\.id)).count == 4 && binder.pages.map(\.index) == [0, 1, 2, 3]
                    && binder.pages.map(\.label) == evidence.labels, "Physical ordinals, duplicate labels or page identities changed")
        try require(binder.role == .preparer && binder.document == evidence, "Unexpected initial role or source")
    }

    mutating func run(_ step: Preset) throws {
        // The final two fixtures branch from the original state with F2 still open.
        if step.id == "12a" { binder = try present(forkAt12, "Missing roll-forward starting state") }
        try changeRole(&binder, to: step.role)

        switch step.action {
        case "importABCD": break
        case "addTape12550toA":
            try commit(&binder, .addTape(pageA, "Purchase A", makeTape([12_550])), pageID: pageA)
        case "addTape12450toA":
            try commit(&binder, .addTape(pageA, "Purchase B", makeTape([12_450])), pageID: pageA)
            try checkInitialTapes()
        case "markA":
            try commit(&binder, .mark(pageA, true), pageID: pageA)
            try require(binder.pages[0].marked && binder.pages.dropFirst().allSatisfy { !$0.marked }, "Mark attached to the wrong page")
        case "commentA":
            try commit(&binder, .comment(pageA, "Initial evidence note"), pageID: pageA, note: "Initial evidence note")
            let comment = try present(binder.pages[0].comments.first, "Missing preparer comment")
            try require(comment.author == "Preparer" && comment.text == "Initial evidence note", "Comment was misattributed or altered")
        case "raiseF1onA":
            findingA = try raise(pageA, text: "Explain the first amount")
        case "raiseF2onB":
            findingB = try raise(pageB, text: "Verify the supporting page")
        case "submitCorrectionF1":
            try findingAction(on: pageA, Binder.Action.correct, note: "First correction", state: .submitted, assignee: .reviewer)
        case "returnF1":
            try findingAction(on: pageA, Binder.Action.sendBack, note: "Show work for the remaining difference", state: .returned, assignee: .preparer)
        case "resubmitF1":
            try findingAction(on: pageA, Binder.Action.correct, note: "Second correction", state: .submitted, assignee: .reviewer)
        case "resolveF1":
            try findingAction(on: pageA, Binder.Action.resolve, note: "Second correction verified", state: .resolved, assignee: nil)
        case "signA", "resignA":
            try commit(&binder, .sign(pageA), pageID: pageA)
            try require(binder.isSigned(pageA), "Expected a valid sign-off for A")
        case "submitCorrectionF2":
            try findingAction(on: pageB, Binder.Action.correct, note: "Attached the support", state: .submitted, assignee: .reviewer)
        case "resolveF2":
            try findingAction(on: pageB, Binder.Action.resolve, note: "Support verified", state: .resolved, assignee: nil)
        case "signB": try commit(&binder, .sign(pageB), pageID: pageB)
        case "signC": try commit(&binder, .sign(pageC), pageID: pageC)
        case "signD": try commit(&binder, .sign(pageD), pageID: pageD)
        case "reopenF1":
            try findingAction(on: pageA, Binder.Action.reopen, note: "New evidence requires review", state: .assigned, assignee: .preparer)
            try require(!binder.isSigned(pageA) && [pageB, pageC, pageD].allSatisfy(binder.isSigned),
                        "Reopening failed to invalidate exactly A's sign-off")
        case "correctReopenedF1":
            try findingAction(on: pageA, Binder.Action.correct, note: "Checked the new evidence", state: .submitted, assignee: .reviewer)
        case "resolveF1again":
            try findingAction(on: pageA, Binder.Action.resolve, note: "New evidence verified", state: .resolved, assignee: nil)
        case "changeTapeA":
            let tapeID = try present(binder.pages[0].tapes.first?.id, "Missing tape for replacement")
            try commit(&binder, .replaceTape(pageA, tapeID, makeTape([12_551])), pageID: pageA)
            try require(binder.pages[0].tapes.first?.id == tapeID && binder.pages[0].tapes.first?.tape.calculated == 12_551,
                        "Explicit replacement changed tape identity or lost cents")
            try require(!binder.isSigned(pageA) && [pageB, pageC, pageD].allSatisfy(binder.isSigned),
                        "Tape replacement invalidated the wrong page")
        case "from12rollDACE": try roll()
        case "signAllDACE":
            for page in binder.pages {
                try commit(&binder, .sign(page.id), pageID: page.id)
            }
            try checkOrphan()
        default: throw CheckFailure(description: "Unknown preset action \(step.action)")
        }

        try require(binder.role == step.role, "Wrong actor at step \(step.id)")
        let counts = Counts(binder)
        try require(counts == step.counts, "Step \(step.id) \(step.action): observed \(counts), expected \(step.counts)")
        try checkQueues()
        if step.id == "12" { forkAt12 = binder }
        states[step.id] = binder
    }

    private func checkInitialTapes() throws {
        let snapshots = binder.pages[0].tapes
        try require(snapshots.map(\.name) == ["Purchase A", "Purchase B"], "Snapshots are not separately identifiable")
        try require(Set(snapshots.map(\.id)).count == 2, "Snapshots share an identifier")
        let amounts = snapshots.compactMap { $0.tape.calculated }
        try require(amounts == [12_550, 12_450] && amounts.reduce(0, +) == 25_000, "Expected exact 25000 cents across the two snapshots")
        try require(snapshots.allSatisfy { !$0.tape.canUndo && !$0.tape.editing && $0.tape.stated == nil && $0.tape.difference == nil },
                    "A snapshot retained working state or converted an unknown stated amount to zero")
    }

    private mutating func raise(_ pageID: UUID, text: String) throws -> UUID {
        let existing = Set(binder.findings.map(\.id))
        try commit(&binder, .raise(pageID, text), pageID: pageID, note: text)
        let added = binder.findings.filter { !existing.contains($0.id) }
        try require(added.count == 1, "Raising an issue did not create exactly one logical finding")
        let finding = added[0]
        try require(finding.pageID == pageID && finding.text == text && finding.state == .assigned && finding.assignee == .preparer,
                    "New finding has incorrect attribution, state or target")
        try require(binder.history.last?.findingID == finding.id, "Assignment event lost its finding ID")
        return finding.id
    }

    private mutating func findingAction(on pageID: UUID, _ action: (UUID, String) -> Binder.Action,
                                        note: String, state: Binder.State, assignee: Binder.Role?) throws {
        let id = try present(pageID == pageA ? findingA : findingB, "Missing logical finding")
        let original = try present(binder.findings.first { $0.id == id }, "Missing original finding")
        let command = action(id, note)
        try commit(&binder, command, pageID: pageID, note: note)
        let finding = try present(binder.findings.first { $0.id == id }, "Action replaced the logical finding")
        try require(finding.pageID == pageID && finding.state == state && finding.assignee == assignee
                    && finding.text == original.text,
                    "Finding was moved or routed to the wrong queue")
        try require(binder.history.last?.findingID == id, "Finding action was recorded against a different issue")
    }

    private mutating func roll() throws {
        let prior = binder
        try binder.rollForward(to: replacement, mapping: [pageD: 0, pageA: 1, pageC: 2],
                               revision: prior.revision, actor: prior.role, session: prior.document.session)
        try require(binder.revision > prior.revision && binder.document == replacement, "Roll-forward refused the approved source revision")
        try require(Array(binder.history.prefix(prior.history.count)) == prior.history, "Roll-forward detached the prior history")
        try require(binder.history.last?.kind == .rollForward && binder.history.last?.author == "Preparer"
                    && binder.history.last?.revision == binder.revision, "Roll-forward omitted attribution")
        try require(binder.pages.count == 4 && binder.pages.map(\.index) == [0, 1, 2, 3]
                    && binder.pages.map(\.label) == replacement.labels, "New physical labels or ordinals are wrong")
        let ids = binder.pages.map(\.id)
        try require(Array(ids.prefix(3)) == [pageD, pageA, pageC] && !Set(prior.pages.map(\.id)).contains(ids[3]),
                    "Explicit mapping lost identity or reused a removed page ID")
        try require(binder.signedCount == 0 && binder.pages.allSatisfy { !binder.isSigned($0.id) },
                    "Roll-forward copied a sign-off to a new revision")
        try require(binder.pages.allSatisfy { $0.tapes.isEmpty && $0.comments.isEmpty && !$0.marked },
                    "Unverified evidence was silently carried to the new source")
        try checkOrphan()
    }

    private func checkOrphan() throws {
        let id = try present(findingB, "Missing original orphaned finding")
        let finding = try present(binder.findings.first { $0.id == id }, "Roll-forward erased an outstanding finding")
        try require(finding.pageID == pageB && finding.assignee == .preparer && finding.state == .assigned,
                    "Orphan was retargeted, signed around or resolved")
        try require(!binder.pages.contains { $0.id == finding.pageID }
                    && binder.queue(.preparer).map(\.id) == [id] && !binder.isClean,
                    "A removed target became navigable or falsely clean")
    }

    private func checkQueues() throws {
        try require(Set(binder.findings.map(\.id)).count == binder.findings.count, "Finding IDs are duplicated")
        try require(Set(binder.history.map(\.id)).count == binder.history.count, "History IDs are duplicated")
        try require(binder.pages.filter { binder.isSigned($0.id) }.count == binder.signedCount,
                    "Signature count disagrees with page state")
        for role in Binder.Role.allCases {
            let expected = binder.findings.filter { $0.assignee == role && $0.state != .resolved }
            let actual = binder.queue(role)
            try require(Set(actual.map(\.id)) == Set(expected.map(\.id)) && actual.count == expected.count,
                        "Queue membership differs from the findings")
        }
        try require(binder.findings.allSatisfy { ($0.assignee == nil) == ($0.state == .resolved) },
                    "A finding without an assignee is still outstanding")
    }
}

private func verifyReviewRefusals(_ script: Script) throws {
    let pageA = script.pageA
    let pageB = script.pageB
    let pageD = script.pageD
    let f1 = try present(script.findingA, "Missing F1 in completed preset")
    let f2 = try present(script.findingB, "Missing F2 in completed preset")
    let at07 = try present(script.states["07"], "Missing two findings")
    let at08 = try present(script.states["08"], "Missing a submitted finding")
    let at12 = try present(script.states["12"], "Missing a signed A")
    let at16 = try present(script.states["16"], "Missing unsigned D")
    let at17 = try present(script.states["17"], "Missing signed binder")
    let blank = " \n\t "

    var preparer = at07
    try changeRole(&preparer, to: .preparer)
    try refuse(.resolve(f1, "Premature resolution"), in: preparer, "Preparer resolved an unsubmitted finding")
    try refuse(.correct(f1, blank), in: preparer, "Whitespace correction")
    try refuse(.sendBack(f1, "Wrong role"), in: at08, "Preparer returned a submitted finding")
    try refuse(.sign(pageB), in: at12, "Sign-off bypassed assigned F2")

    var reviewer = at08
    try changeRole(&reviewer, to: .reviewer)
    try refuse(.sendBack(f1, blank), in: reviewer, "Whitespace return")
    try refuse(.resolve(f1, blank), in: reviewer, "Whitespace resolution")
    try refuse(.resolve(f2, "Premature resolution"), in: reviewer, "Reviewer skipped submission")
    try refuse(.raise(pageA, blank), in: reviewer, "Whitespace finding")
    try refuse(.reopen(f1, blank), in: at17, "Whitespace reopening")

    preparer = at16
    try changeRole(&preparer, to: .preparer)
    try refuse(.sign(pageD), in: preparer, "Preparer signed the binder")
    preparer = at17
    try changeRole(&preparer, to: .preparer)
    try refuse(.reopen(f1, "Wrong role"), in: preparer, "Preparer reopened a finding")

    preparer = at07
    try changeRole(&preparer, to: .preparer)
    try commit(&preparer, .mark(pageA, false), pageID: pageA)
    try require(Counts(preparer) == Counts(at07) && preparer.findings == at07.findings,
                "Editing evidence silently resolved or retargeted a finding")

    // Even if the caller claims the prior actor, a role change consumes the old revision.
    let requestRevision = reviewer.revision
    var roleChanged = reviewer
    try changeRole(&roleChanged, to: .preparer)
    try refuse(.sendBack(f1, "Delayed return"), in: roleChanged, "Delayed command after role change",
               revision: requestRevision, actor: .reviewer)
    try refuse(.sendBack(f1, "Wrong actor"), in: reviewer, "Command with forged actor", actor: .preparer)

    var competingCommit = reviewer
    try commit(&competingCommit, .raise(pageA, "Concurrent finding"), pageID: pageA,
               note: "Concurrent finding")
    try refuse(.sendBack(f1, "Late return"), in: competingCommit, "Stale same-role command",
               revision: requestRevision)
    try require(competingCommit.unresolvedCount == 3, "The concurrent commit was lost")
}

private func checkOnlyAUnsigned(_ binder: Binder, _ script: Script, _ description: String) throws {
    try require(binder.signedCount == 3 && !binder.isSigned(script.pageA)
                && [script.pageB, script.pageC, script.pageD].allSatisfy(binder.isSigned)
                && binder.unresolvedCount == 0 && !binder.isClean, description)
}

private func verifyEvidenceEdits(_ script: Script) throws {
    let pageA = script.pageA
    var initial = try present(script.states["17"], "Missing signed starting state")
    try changeRole(&initial, to: .preparer)
    let comment = try present(initial.pages[0].comments.first, "Missing comment to edit")
    let snapshot = try present(initial.pages[0].tapes.first, "Missing snapshot to edit")
    let edits: [(Binder.Action, String?)] = [
        (.mark(pageA, false), nil),
        (.editComment(pageA, comment.id, "Edited evidence note"), "Edited evidence note"),
        (.comment(pageA, "Another evidence note"), "Another evidence note"),
        (.replaceTape(pageA, snapshot.id, try makeTape([1_000])), nil),
        (.removeTape(pageA, snapshot.id), nil)
    ]
    for (index, edit) in edits.enumerated() {
        var candidate = initial
        try commit(&candidate, edit.0, pageID: pageA, note: edit.1)
        try checkOnlyAUnsigned(candidate, script, "Evidence edit \(index + 1) changed the wrong sign-off")
        try require(candidate.findings == initial.findings, "Evidence edit \(index + 1) silently changed a finding")
    }
    try noop(.mark(pageA, true), in: initial, "Unchanged mark")
    try noop(.editComment(pageA, comment.id, comment.text), in: initial, "Unchanged comment")
    try noop(.replaceTape(pageA, snapshot.id, snapshot.tape), in: initial, "Unchanged tape")

    var live = snapshot.tape
    live.input = "2.50"
    try refuse(.replaceTape(pageA, snapshot.id, live), in: initial, "Unfinished scratch entry")
    live.cancel()
    live.begin(.stated)
    try refuse(.replaceTape(pageA, snapshot.id, live), in: initial, "Unfinished blank stated entry")
    live.cancel()
    live.input = "-25.51"
    live.submit()
    try require(live.calculated == 9_999 && live.canUndo, "Scratch edit did not fork the committed snapshot")
    let beforeUndo = initial
    live.undo()
    try require(live.calculated == 12_550, "Scratch Undo did not recover its earlier amount")
    try unchanged(beforeUndo, initial, "Undo in the scratch tape")
    try refuse(.replaceTape(pageA, snapshot.id, makeTape([])), in: initial, "Unknown calculated total")
    let statedOnly = try makeTape([], stated: 0)
    try refuse(.replaceTape(pageA, snapshot.id, statedOnly), in: initial, "Stated-only tape")
    try require(initial.pages[0].tapes.first?.tape.calculated == 12_550 && initial.signedCount == 4,
                "Editing an independent scratch tape changed committed evidence")

    live.input = "-25.51"
    live.submit()
    live.input = "2.50"
    let data = try live.encodeDraft(digest: evidence.digest, sessionID: evidence.session) { _ in
        throw CheckFailure(description: "No linked sources in the draft control")
    }
    let restored = try CalculatorTape.decodeDraft(data, digest: evidence.digest, sessionID: evidence.session) { _ in
        throw CheckFailure(description: "No linked sources in the draft control")
    }
    try require(restored.calculated == 9_999 && restored.input == "2.50" && restored.canUndo,
                "Stage 4B draft did not independently restore its own tape state")
    try require(initial.pages[0].tapes.first?.tape.calculated == 12_550 && initial.signedCount == 4,
                "Stage 4B draft codec changed binder evidence or approval")
}

private func source(_ document: Binder.Document, page: Int, offset: Int, cents: Int64) -> TapeSource {
    let amount = CalculatorTape.amount(cents)
    return TapeSource(sessionID: document.session, digest: document.digest, pageIndex: page,
                      range: NSRange(location: offset, length: amount.utf16.count),
                      matchID: "synthetic-\(page)-\(offset)", cents: cents,
                      text: amount, snippet: "Synthetic amount \(amount)",
                      crop: CGRect(x: 0, y: 0, width: 600, height: 800), rotation: 0,
                      rect: CGRect(x: 0.25, y: 0.5, width: 0.25, height: 0.05))
}

private func linkedTape(_ sources: [TapeSource], stated: TapeSource? = nil) throws -> CalculatorTape {
    var tape = CalculatorTape()
    for item in sources {
        try require(tape.addConfirmed(item, asStated: false), "Could not create a synthetic linked tape control")
    }
    if let stated {
        try require(tape.addConfirmed(stated, asStated: true), "Could not link a synthetic stated control")
    }
    return tape
}

private func verifyArithmeticAndSources(_ script: Script) throws {
    let pageA = script.pageA
    var signed = try present(script.states["17"], "Missing signed starting state")
    try changeRole(&signed, to: .preparer)
    var signedWithLinks = signed
    let first = source(evidence, page: 0, offset: 4, cents: 12_550)
    let otherOccurrence = source(evidence, page: 0, offset: 36, cents: 12_550)
    let secondPage = source(evidence, page: 1, offset: 4, cents: 12_450)
    let stated = source(evidence, page: 0, offset: 54, cents: 25_000)
    let good = try linkedTape([first, secondPage], stated: stated)
    let trusted = [first, otherOccurrence, secondPage, stated]
    let verify: (TapeSource) -> Bool = { trusted.contains($0) }
    try refuse(.addTape(pageA, "Unverified", good), in: signed, "Default verification accepted links")
    try refuse(.addTape(pageA, "Missing second page", good), in: signed, "Partially verified cross-page tape",
               verify: { $0 != secondPage })
    try refuse(.addTape(pageA, "Missing stated", good), in: signed, "Unverified stated reference",
               verify: { $0 != stated })
    try refuse(.addTape(pageA, "Foreign session", linkedTape([source(replacement, page: 0, offset: 4, cents: 12_550)])),
               in: signed, "Foreign source despite favorable callback", verify: { _ in true })
    let sameBytes = Binder.Document(session: replacement.session, digest: evidence.digest, labels: evidence.labels)
    let wrongDigest = Binder.Document(session: evidence.session, digest: replacement.digest, labels: evidence.labels)
    let malformedBindings = [source(sameBytes, page: 0, offset: 4, cents: 12_550),
                             source(wrongDigest, page: 0, offset: 4, cents: 12_550),
                             source(evidence, page: 4, offset: 4, cents: 12_550)]
    for (index, item) in malformedBindings.enumerated() {
        let forgedTape = try linkedTape([item])
        try refuse(.addTape(pageA, "Wrong binding", forgedTape), in: signed,
                   "Document/source boundary \(index + 1)", verify: { _ in true })
    }

    let tapeID = try present(signed.pages[0].tapes.first?.id, "Missing original snapshot")
    try commit(&signedWithLinks, .replaceTape(pageA, tapeID, good), pageID: pageA, verify: verify)
    try checkOnlyAUnsigned(signedWithLinks, script, "Link replacement invalidated the wrong approval")
    let checked = try present(signedWithLinks.pages[0].tapes.first?.tape, "Linked snapshot disappeared")
    try require(checked.lines.compactMap(\.source) == [first, secondPage] && checked.statedSource == stated
                && checked.calculated == 25_000 && checked.difference == 0 && !checked.canUndo,
                "Linked snapshot lost exact evidence or copied undo history")
    try changeRole(&signedWithLinks, to: .reviewer)
    try refuse(.sign(pageA), in: signedWithLinks, "Sign-off without current link verification")
    try refuse(.sign(pageA), in: signedWithLinks, "Sign-off while one dependency is unavailable",
               verify: { $0 != secondPage })
    try commit(&signedWithLinks, .sign(pageA), pageID: pageA, verify: verify)
    try require(signedWithLinks.isClean, "Verified linked tape could not be signed")
    try changeRole(&signedWithLinks, to: .preparer)
    let equalAmount = try linkedTape([otherOccurrence, secondPage], stated: stated)
    try commit(&signedWithLinks, .replaceTape(pageA, tapeID, equalAmount), pageID: pageA, verify: verify)
    try checkOnlyAUnsigned(signedWithLinks, script, "Changing only source evidence preserved a stale sign-off")
    try require(signedWithLinks.pages[0].tapes.first?.tape.lines.first?.source == otherOccurrence,
                "Equal-amount replacement kept the earlier occurrence")

    var arithmetic = try Binder(document: evidence)
    let id = arithmetic.pages[0].id
    try require(arithmetic.pages[0].calculated == nil, "Empty sum became zero")
    try commit(&arithmetic, .addTape(id, "Negative", makeTape([-12_550])), pageID: id)
    try commit(&arithmetic, .addTape(id, "Zero", makeTape([0], stated: 0)), pageID: id)
    let snapshots = arithmetic.pages[0].tapes
    try require(snapshots[0].tape.calculated == -12_550 && snapshots[0].tape.difference == nil
                && snapshots[1].tape.calculated == 0 && snapshots[1].tape.stated == 0 && snapshots[1].tape.difference == 0
                && arithmetic.pages[0].calculated == -12_550, "Signed, zero or unknown amounts lost exact meaning")
    try refuse(.addTape(id, "Negative", makeTape([1])), in: arithmetic, "Duplicate name overwrote a snapshot")
    try refuse(.replaceTape(id, UUID(), makeTape([1])), in: arithmetic, "Unknown snapshot replacement")
    var pendingOverflow = try makeTape([Int64.max])
    pendingOverflow.input = "0.01"
    pendingOverflow.submit()
    try require(pendingOverflow.problem != nil && pendingOverflow.calculated == Int64.max, "Overflow control is invalid")
    try refuse(.addTape(id, "Overflowed input", pendingOverflow), in: arithmetic, "Overflowed tape")

    for (limit, overflow) in [(Int64.max, Int64(1)), (Int64.min, Int64(-1))] {
        var boundary = try Binder(document: evidence)
        let pageID = boundary.pages[0].id
        try commit(&boundary, .addTape(pageID, "Endpoint", makeTape([limit])), pageID: pageID)
        try require(boundary.pages[0].calculated == limit, "Signed range endpoint was rejected or rounded")
        try refuse(.addTape(pageID, "Overflow", makeTape([overflow])), in: boundary, "Page aggregate overflow")
        try commit(&boundary, .addTape(pageID, "Zero", makeTape([0])), pageID: pageID)
        let zero = try present(boundary.pages[0].tapes.last?.id, "Missing zero snapshot")
        try refuse(.replaceTape(pageID, zero, makeTape([overflow])), in: boundary, "Replacement aggregate overflow")
    }
}

private func legacy(_ entries: String, version: Int = 1, digest: String = evidence.digest, count: Int = 4) -> Data {
    Data("""
    {"version":\(version),"digest":"\(digest)","count":\(count),"entries":[\(entries)]}
    """.utf8)
}

private func verifyImport(_ script: Script) throws {
    let sign = #"{"kind":"sign","page":0,"author":"Legacy R","text":"Checked"}"#
    let note = #"{"kind":"comment","page":0,"author":"Legacy P","text":"Prior note"}"#
    let issue = #"{"kind":"finding","page":1,"author":"Legacy R","text":"Check balance"}"#
    let entries = [sign, note, issue].joined(separator: ",")
    let imported = try Binder.importLegacy(legacy(entries), document: evidence)
    try require(imported.document == evidence && imported.pages.map(\.index) == [0, 1, 2, 3],
                "Historical import lost physical identity")
    try require(imported.history.contains { $0.kind == .legacySign && $0.author == "Legacy R" && $0.pageID == imported.pages[0].id
                && $0.text.contains("Checked") }, "Historical signature lost attribution or evidence")
    try require(imported.history.contains { $0.kind == .legacyFinding && $0.author == "Legacy R" && $0.pageID == imported.pages[1].id
                && $0.text.contains("Check balance") }, "Historical finding lost attribution")
    let comment = try present(imported.pages[0].comments.first, "Legacy comment disappeared")
    try require(comment.author == "Legacy P" && comment.text == "Prior note", "Legacy comment was misattributed")
    try require(imported.signedCount == 0 && imported.pages.allSatisfy { !imported.isSigned($0.id) } && !imported.isClean,
                "Historical signature became current approval")
    let queue = imported.queue(.preparer)
    try require(imported.unresolvedCount == 1 && queue.count == 1 && imported.queue(.reviewer).isEmpty
                && queue[0].pageID == imported.pages[1].id && queue[0].text == "Check balance",
                "Historical finding was not preserved as outstanding")

    var corrupt = legacy(entries)
    let textRange = try present(corrupt.range(of: Data("Prior note".utf8)), "Missing text corruption target")
    corrupt[textRange.lowerBound] = 0xff
    let bad: [(String, Data)] = [
        ("Invalid UTF-8 inside comment", corrupt),
        ("Malformed JSON", Data("{".utf8)),
        ("Missing source", legacy(entries, digest: "")),
        ("Wrong digest", legacy(entries, digest: replacement.digest)),
        ("Wrong count", legacy(entries, count: 3)),
        ("Newer schema", legacy(entries, version: 2)),
        ("Duplicate entry", legacy(entries + "," + issue)),
        ("Invalid ordinal", legacy(issue.replacingOccurrences(of: "\"page\":1", with: "\"page\":4"))),
        ("Negative ordinal", legacy(issue.replacingOccurrences(of: "\"page\":1", with: "\"page\":-1"))),
        ("Unknown kind", legacy(issue.replacingOccurrences(of: "\"finding\"", with: "\"unknown\""))),
        ("Unknown author", legacy(issue.replacingOccurrences(of: "Legacy R", with: "Reviewer"))),
        ("Blank author", legacy(issue.replacingOccurrences(of: "Legacy R", with: " "))),
        ("Blank comment", legacy(note.replacingOccurrences(of: "Prior note", with: " "))),
        ("Fractional ordinal", legacy(issue.replacingOccurrences(of: "\"page\":1", with: "\"page\":1.0"))),
        ("Unknown signed state", legacy(sign.replacingOccurrences(of: "\"text\"", with: "\"approved\":true,\"text\""))),
        ("Duplicate key",
         legacy(issue.replacingOccurrences(of: "\"page\":1", with: #""page":0,"pa\u0067e":1"#))),
        ("Missing expected count", Data("{\"version\":1,\"digest\":\"\(evidence.digest)\",\"entries\":[]}".utf8))
    ]
    let signed = try present(script.states["17"], "Missing signed import control")
    for (description, data) in bad {
        var active = signed
        try deny(description) { active = try Binder.importLegacy(data, document: evidence) }
        try unchanged(signed, active, description)
    }
    try deny("Correct legacy payload for wrong current PDF") {
        _ = try Binder.importLegacy(legacy(entries), document: replacement)
    }
    try deny("Empty physical binder") {
        _ = try Binder(document: .init(session: evidence.session, digest: evidence.digest, labels: []))
    }
    try deny("Missing current source digest") {
        _ = try Binder(document: .init(session: evidence.session, digest: "", labels: evidence.labels))
    }
}

private func verifyRevisionsAndIsolation(_ script: Script) throws {
    var original = try present(script.states["12"], "Missing mapping control")
    try changeRole(&original, to: .preparer)
    let valid = [script.pageD: 0, script.pageA: 1, script.pageC: 2]
    let invalid: [(String, [UUID: Int])] = [
        ("No confirmed mapping", [:]),
        ("Ambiguous many-to-one mapping", [script.pageA: 0, script.pageD: 0]),
        ("Unknown prior page", [UUID(): 0]),
        ("Invalid destination ordinal", [script.pageA: 4]),
        ("Negative destination ordinal", [script.pageA: -1])
    ]
    for (description, mapping) in invalid {
        var candidate = original
        try deny(description) {
            try candidate.rollForward(to: replacement, mapping: mapping, revision: original.revision,
                                      actor: .preparer, session: evidence.session)
        }
        try unchanged(original, candidate, description)
    }
    var stale = original
    try deny("Stale roll-forward revision") {
        try stale.rollForward(to: replacement, mapping: valid, revision: original.revision - 1,
                              actor: .preparer, session: evidence.session)
    }
    let wrongSession = Binder.Document(session: evidence.session, digest: replacement.digest, labels: replacement.labels)
    try deny("Reusing an immutable session for different bytes") {
        try stale.rollForward(to: wrongSession, mapping: valid, revision: original.revision,
                              actor: .preparer, session: evidence.session)
    }
    try deny("Moving existing page ordinals while retaining the same immutable bytes") {
        try stale.rollForward(to: evidence, mapping: valid, revision: original.revision,
                              actor: .preparer, session: evidence.session)
    }
    try unchanged(original, stale, "Rejected roll-forward")

    var newPeriod = original
    let unchangedOrdinals = Dictionary(uniqueKeysWithValues: original.pages.map { ($0.id, $0.index) })
    try newPeriod.rollForward(to: evidence, mapping: unchangedOrdinals, revision: original.revision,
                              actor: .preparer, session: evidence.session)
    try require(newPeriod.document == original.document && newPeriod.revision > original.revision
                && newPeriod.pages.map(\.id) == original.pages.map(\.id) && newPeriod.signedCount == 0
                && newPeriod.findings == original.findings && !newPeriod.isClean,
                "Same-document roll-forward did not preserve physical identity and finding state")

    var next = try present(script.states["12a"], "Missing post-roll state")
    try refuse(.mark(script.pageA, true), in: next, "Command from replaced PDF session",
               session: evidence.session)
    try refuse(.mark(script.pageB, true), in: next, "Removed page is not a valid target")
    let missing = try present(next.findings.first { $0.pageID == script.pageB }, "Expected removed target")
    try refuse(.correct(missing.id, "No evidence"), in: next, "Correcting an orphaned finding")
    let submitted = try present(script.states["08"], "Missing submitted finding")
    var pending = submitted
    for (document, mapping) in [(evidence, unchangedOrdinals), (replacement, valid)] {
        try deny("Carrying a submitted correction into a different review period") {
            try pending.rollForward(to: document, mapping: mapping, revision: submitted.revision,
                                    actor: .preparer, session: evidence.session)
        }
        try unchanged(submitted, pending, "Rejected pending correction roll-forward")
    }
    let onceRemoved = script.pageB
    try deny("Reattach an orphan with an existing historical page ID") {
        try next.rollForward(to: replacement, mapping: [onceRemoved: 3], revision: next.revision,
                             actor: .preparer, session: replacement.session)
    }

    let originalAfterRoll = try present(script.states["12a"], "Missing post-roll isolation control")
    try unchanged(originalAfterRoll, next, "Attempted reuse of historical ID")
    let sameBytesSecondWindow = Binder.Document(session: UUID(), digest: evidence.digest, labels: evidence.labels)
    var second = try Binder(document: sameBytesSecondWindow)
    let first = try present(script.states["17"], "Missing signed window control")
    try require(second.role == .preparer && second.signedCount == 0 && second.findings.isEmpty && !second.isClean
                && Set(second.pages.map(\.id)).isDisjoint(with: first.pages.map(\.id)),
                "New window inherited counts or page identities")
    let secondPage = second.pages[0].id
    try refuse(.mark(secondPage, true), in: second, "Wrong window writes even when bytes match", session: evidence.session)
    try refuse(.mark(first.pages[0].id, true), in: second, "Other window's page ID attached to same bytes")
    try commit(&second, .mark(secondPage, true), pageID: secondPage)
    try require(first.role == .reviewer && first.isClean && first.signedCount == 4 && second.signedCount == 0,
                "Independent role/action changed the other window")
}

@main
private struct BinderVerifier {
    static func main() {
        do {
            try verify()
        } catch {
            FileHandle.standardError.write(Data("FAIL BinderVerifier \(error)\n".utf8))
            exit(1)
        }
    }

    private static func verify() throws {
        guard CommandLine.arguments.count == 2 else {
            throw CheckFailure(description: "Usage: BinderVerifier /path/to/expected.csv")
        }
        let presets = try Preset.load(URL(fileURLWithPath: CommandLine.arguments[1]))
        var script = try Script()
        for step in presets {
            do {
                try script.run(step)
            } catch {
                throw CheckFailure(description: "Checkpoint \(step.id) \(step.action): \(error)")
            }
        }
        print("PASS BinderVerifier \(presets.count) frozen queue and sign-off checkpoints")
        try verifyReviewRefusals(script)
        try verifyEvidenceEdits(script)
        print("PASS BinderVerifier review permissions, reasons, stale commands and evidence invalidation")
        try verifyArithmeticAndSources(script)
        print("PASS BinderVerifier signed cents, unknown amounts, overflow, snapshot isolation and source verification")
        try verifyImport(script)
        try verifyRevisionsAndIsolation(script)
        print("PASS BinderVerifier historical import, explicit roll-forward, orphaned findings and window isolation")
    }
}
