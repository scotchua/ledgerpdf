import Foundation

/// A serial, synthetic recovery store for tests.
final class RecoveryLab {
    struct Document: Hashable {
        let session: UUID
        let digest: String
        let name: String
    }

    fileprivate final class Stamp {}

    struct Offer {
        fileprivate let window: String
        fileprivate let stamp: Stamp
    }

    struct Request {
        fileprivate let window: String
        fileprivate let stamp: Stamp
    }

    enum Fault: String, CaseIterable {
        case terminateBeforeStaging = "terminate-before-staging"
        case terminateAfterStaging = "terminate-after-staging"
        case terminateBeforePublication = "terminate-before-publication"
        case terminateAfterPublication = "terminate-after-publication"
        case exhaustionBeforePublication = "synthetic-exhaustion-before-publication"
        case migrationInterruptionBeforePublication = "synthetic-migration-interruption-before-publication"
    }

    private struct Key: Hashable {
        let window: String
        let session: UUID
        let digest: String
    }

    private struct Snapshot {
        let stamp = Stamp()
        let tape: CalculatorTape
        let expires: Int
    }

    private enum Staging {
        case partialRows([Int64])
        case converting([String])
        case unchecked(Snapshot)
        case verified(Snapshot)
    }

    enum Progress: Equatable {
        case idle, partialRows(Int), converting(Int), unchecked, verified
    }

    private struct Slot {
        var staged: Staging?
        var published: Snapshot?
        // A truncated candidate may have a perfectly plausible total. Keep
        // it outside the published slot even when no previous revision exists.
        var incomplete: CalculatorTape?
    }

    private enum Phase {
        case offered, requested, prepared
    }

    private struct Attempt {
        let stamp = Stamp()
        let revision: Stamp
        var phase: Phase = .offered
    }

    private struct LiveWindow {
        let key: Key
        let document: Document
        var tape: CalculatorTape
        // Opening a document replaces the live window and its recovery attempt.
        var attempt: Attempt?
    }

    private var tick: Int
    private var slots: [Key: Slot] = [:]
    private var windows: [String: LiveWindow] = [:]

    init(tick: Int) {
        self.tick = tick
    }

    func advance(to tick: Int) {
        self.tick = max(self.tick, tick)
    }

    func open(_ window: String, document: Document, tape: CalculatorTape) {
        let key = Key(window: window, session: document.session, digest: document.digest)
        if let previous = windows[window]?.key {
            slots[previous]?.staged = nil
        }
        windows[window] = LiveWindow(key: key, document: document, tape: tape)
    }

    func document(_ window: String) -> Document? {
        windows[window]?.document
    }

    func tape(_ window: String) -> CalculatorTape? {
        windows[window]?.tape
    }

    func progress(_ window: String) -> Progress {
        guard let key = windows[window]?.key else { return .idle }
        switch slots[key]?.staged {
        case .partialRows(let rows): return .partialRows(rows.count)
        case .converting(let strings): return .converting(strings.count)
        case .unchecked: return .unchecked
        case .verified: return .verified
        case nil: return .idle
        }
    }

    func save(_ window: String, expires: Int, fault: Fault? = nil, interruptAt: Int = 0) -> Bool {
        guard let live = windows[window], tick < expires,
              live.tape.matchesSourceBinding(sessionID: live.key.session, digest: live.key.digest) else {
            return false
        }
        cancel(window)
        slots[live.key]?.staged = nil
        guard fault != .terminateBeforeStaging else { return false }
        let rows = live.tape.lines
        let limit = max(0, min(interruptAt, rows.count))
        if fault == .exhaustionBeforePublication {
            // A bounded sink runs out of space before the commit record.
            var written: [Int64] = []
            for row in rows.prefix(limit) { written.append(row.cents) }
            slots[live.key, default: Slot()].staged = .partialRows(written)
            return false
        }
        if fault == .migrationInterruptionBeforePublication {
            // Synthetic conversion only. Leave the previous version intact
            // while producing the new decimal representation row by row.
            var converted: [String] = []
            for row in rows.prefix(limit) { converted.append(CalculatorTape.amount(row.cents)) }
            slots[live.key, default: Slot()].staged = .converting(converted)
            return false
        }
        let snapshot = Snapshot(tape: live.tape, expires: expires)
        slots[live.key, default: Slot()].staged = .unchecked(snapshot)
        guard fault != .terminateAfterStaging,
              case .unchecked(let pending) = slots[live.key]?.staged,
              validBalances(pending.tape) else { return false }
        slots[live.key]?.staged = .verified(pending)
        guard fault != .terminateBeforePublication,
              case .verified(let staged) = slots[live.key]?.staged else { return false }
        slots[live.key] = Slot(published: staged)
        return fault == nil
    }

    private func validBalances(_ tape: CalculatorTape) -> Bool {
        var sum: Int64 = 0
        for row in tape.lines {
            let (next, overflow) = sum.addingReportingOverflow(row.cents)
            guard !overflow, next == row.balance else { return false }
            sum = next
        }
        guard let total = tape.calculated, let stated = tape.stated else {
            return tape.difference == nil
        }
        let (delta, overflow) = total.subtractingReportingOverflow(stated)
        return !overflow && tape.difference == delta
    }

    func relaunched() -> RecoveryLab {
        let fresh = RecoveryLab(tick: tick)
        for (key, slot) in slots where slot.published != nil || slot.incomplete != nil {
            fresh.slots[key] = Slot(published: slot.published, incomplete: slot.incomplete)
        }
        return fresh
    }

    func offer(_ window: String) -> Offer? {
        guard let live = windows[window], let candidate = eligibleSnapshot(for: live) else {
            return nil
        }
        let attempt = Attempt(revision: candidate.stamp)
        windows[window]?.attempt = attempt
        return Offer(window: window, stamp: attempt.stamp)
    }

    func begin(_ offer: Offer) -> Request? {
        guard validate(window: offer.window, stamp: offer.stamp, phase: .offered) != nil else {
            return nil
        }
        windows[offer.window]?.attempt?.phase = .requested
        return Request(window: offer.window, stamp: offer.stamp)
    }

    func prepare(_ request: Request) -> Bool {
        guard validate(window: request.window, stamp: request.stamp, phase: .requested) != nil else {
            return false
        }
        windows[request.window]?.attempt?.phase = .prepared
        return true
    }

    func activate(_ request: Request) -> Bool {
        guard let candidate = validate(window: request.window, stamp: request.stamp, phase: .prepared) else {
            return false
        }
        windows[request.window]?.tape = candidate.tape
        cancel(request.window)
        return true
    }

    func cancel(_ window: String) {
        windows[window]?.attempt = nil
    }

    func discard(_ window: String) {
        guard let key = windows[window]?.key else { return }
        cancel(window)
        slots.removeValue(forKey: key)
    }

    func stageIncomplete(_ window: String) {
        guard let live = windows[window],
              live.tape.matchesSourceBinding(sessionID: live.key.session, digest: live.key.digest) else { return }
        cancel(window)
        slots[live.key, default: Slot()].staged = nil
        slots[live.key]?.incomplete = live.tape
    }

    func hasIncomplete(_ window: String) -> Bool {
        guard let key = windows[window]?.key else { return false }
        return slots[key]?.incomplete != nil
    }

    private func eligibleSnapshot(for live: LiveWindow) -> Snapshot? {
        let key = live.key
        guard let candidate = slots[key]?.published, tick < candidate.expires,
              candidate.tape.matchesSourceBinding(sessionID: key.session, digest: key.digest),
              live.tape.matchesSourceBinding(sessionID: key.session, digest: key.digest) else {
            return nil
        }
        return candidate
    }

    private func validate(window: String, stamp: Stamp, phase: Phase) -> Snapshot? {
        guard let live = windows[window], let attempt = live.attempt,
              attempt.stamp === stamp, attempt.phase == phase,
              let candidate = eligibleSnapshot(for: live), candidate.stamp === attempt.revision else {
            return nil
        }
        return candidate
    }
}
