import Foundation

/// A checked native text occurrence in exactly one open reader session.
struct TapeSource: Equatable, Sendable {
    let sessionID: UUID
    let digest: String
    let pageIndex: Int
    let range: NSRange
    let matchID: String
    let cents: Int64
    let text: String
    let snippet: String
    let crop: CGRect
    let rotation: Int
    /// Normalized top-left visual rectangle after applying the page rotation.
    let rect: CGRect

    static func == (lhs: Self, rhs: Self) -> Bool {
        func sameRectangle(_ a: CGRect, _ b: CGRect) -> Bool {
            a.origin.x == b.origin.x && a.origin.y == b.origin.y &&
                a.size.width == b.size.width && a.size.height == b.size.height
        }
        return lhs.sessionID == rhs.sessionID && lhs.digest == rhs.digest && lhs.pageIndex == rhs.pageIndex &&
            lhs.range == rhs.range && lhs.matchID == rhs.matchID && lhs.cents == rhs.cents &&
            lhs.text.utf8.elementsEqual(rhs.text.utf8) && lhs.snippet.utf8.elementsEqual(rhs.snippet.utf8) &&
            sameRectangle(lhs.crop, rhs.crop) && lhs.rotation == rhs.rotation && sameRectangle(lhs.rect, rhs.rect)
    }
}

/// A single window's scratch work. The reader decides when to save a snapshot.
struct CalculatorTape: Equatable {
    struct Line: Identifiable, Equatable {
        let id: UUID
        var cents: Int64
        var balance: Int64
        var source: TapeSource?

        init(id: UUID = UUID(), cents: Int64, balance: Int64 = 0, source: TapeSource? = nil) {
            self.id = id
            self.cents = cents
            self.balance = balance
            self.source = source
        }
    }

    enum Target: Equatable {
        case newLine, edit(UUID), stated
    }

    private struct Ledger: Equatable {
        var lines: [Line] = []
        var stated: Int64?
        var statedSource: TapeSource?
        var difference: Int64?
    }

    private struct SourceBinding: Equatable {
        let sessionID: UUID
        let digest: String
    }

    private enum Problem: String, Codable, Error {
        case invalidAmount, runningTotal, difference, unfinishedAmount, differentSession
        case invalidSourceRange, duplicateSource, confirmStatedReplacement

        var message: String {
            switch self {
            case .invalidAmount: return "Invalid amount. Use a format like -12.30."
            case .runningTotal: return "Running total out of range. Tape unchanged."
            case .difference: return "Difference out of range. Tape unchanged."
            case .unfinishedAmount: return "Finish or cancel the current amount before linking a source."
            case .differentSession: return "This source belongs to a different PDF session."
            case .invalidSourceRange: return "This source range is invalid."
            case .duplicateSource: return "This PDF occurrence is already linked on the tape."
            case .confirmStatedReplacement: return "Confirm replacement of the stated total to link this source."
            }
        }
    }

    private static let maximumHistory = 20
    private var ledger = Ledger()
    private var history: [Ledger] = []
    // An undo or edit can remove the last link, but cannot rebind this tape.
    private var sourceBinding: SourceBinding?
    var lines: [Line] { ledger.lines }
    var calculated: Int64? { lines.last?.balance }
    var stated: Int64? { ledger.stated }
    var statedSource: TapeSource? { ledger.statedSource }
    var difference: Int64? { ledger.difference }
    var canUndo: Bool { !history.isEmpty }
    private(set) var target = Target.newLine
    // UIKit can write the same string back when ending editing.
    var input = "" { didSet { if oldValue != input { issue = nil } } }
    private var issue: Problem?
    var problem: String? { issue?.message }
    var hasWork: Bool { !lines.isEmpty || stated != nil || !input.isEmpty || canUndo }
    var editing: Bool { target != .newLine || !input.isEmpty }

    // The binding outlives edits and undo, so this also covers links found only in history.
    func matchesSourceBinding(sessionID: UUID, digest: String) -> Bool {
        sourceBinding == nil || sourceBinding == SourceBinding(sessionID: sessionID, digest: digest)
    }

    /// Review snapshots capture committed evidence only. A draft continues to
    /// carry the original input, editing target and Undo history.
    func committedForReview() -> Self? {
        guard !editing, issue == nil, calculated != nil,
              case let .success(checked) = Self.recalculate(ledger) else { return nil }
        var snapshot = Self()
        snapshot.ledger = checked
        if checked.statedSource != nil || checked.lines.contains(where: { $0.source != nil }) {
            snapshot.sourceBinding = sourceBinding
        }
        return snapshot
    }

    // ASCII only. Validate before converting, including the asymmetric Int64 minimum.
    static func parse(_ text: String) -> Int64? {
        let negative = text.hasPrefix("-")
        let digits = text.dropFirst(negative || text.hasPrefix("+") ? 1 : 0)
        let parts = digits.split(separator: ".", omittingEmptySubsequences: false)
        guard (1...2).contains(parts.count), !parts[0].isEmpty,
              parts.count == 1 || (1...2).contains(parts[1].count),
              parts.allSatisfy({ $0.utf8.allSatisfy { (48...57).contains($0) } }) else { return nil }
        let fraction = parts.count == 1 ? "00" : String(parts[1]) + (parts[1].count == 1 ? "0" : "")
        return Int64((negative ? "-" : "") + parts[0] + fraction)
    }

    static func amount(_ cents: Int64, signed: Bool = false) -> String {
        let sign = cents < 0 ? "-" : (signed && cents > 0 ? "+" : "")
        let value = cents.magnitude
        return "\(sign)\(value / 100)." + (value % 100 < 10 ? "0" : "") + String(value % 100)
    }

    mutating func begin(_ destination: Target) {
        guard !editing else { return }
        switch destination {
        case .newLine: return
        case .edit(let id):
            guard let row = lines.first(where: { $0.id == id }) else { return }
            input = Self.amount(row.cents)
        case .stated: input = stated.map { Self.amount($0) } ?? ""
        }
        issue = nil
        target = destination
    }

    mutating func cancel() {
        issue = nil
        target = .newLine
        input = ""
    }

    mutating func submit() {
        var next = ledger
        if target == .stated && input.isEmpty {
            next.stated = nil
            next.statedSource = nil
        } else {
            guard let value = Self.parse(input) else {
                issue = .invalidAmount
                return
            }
            switch target {
            case .newLine: next.lines.append(Line(cents: value))
            case .stated:
                if next.stated != value { next.statedSource = nil }
                next.stated = value
            case .edit(let id):
                guard let i = lines.firstIndex(where: { $0.id == id }) else { return }
                if next.lines[i].cents != value { next.lines[i].source = nil }
                next.lines[i].cents = value
            }
        }
        commit(next)
    }

    @discardableResult
    mutating func addConfirmed(_ source: TapeSource, asStated: Bool) -> Bool {
        link(source, asStated: asStated, replacingStated: false)
    }

    /// The caller must explicitly confirm replacement of the displayed total.
    @discardableResult
    mutating func replaceStatedWithConfirmed(_ source: TapeSource) -> Bool {
        link(source, asStated: true, replacingStated: true)
    }

    private mutating func link(_ source: TapeSource, asStated: Bool, replacingStated: Bool) -> Bool {
        guard !editing else {
            issue = .unfinishedAmount
            return false
        }
        let binding = SourceBinding(sessionID: source.sessionID, digest: source.digest)
        guard sourceBinding == nil || sourceBinding == binding else {
            issue = .differentSession
            return false
        }
        let (end, overflow) = source.range.location.addingReportingOverflow(source.range.length)
        guard source.range.location >= 0, source.range.length > 0, !overflow else {
            issue = .invalidSourceRange
            return false
        }
        func overlaps(_ other: TapeSource) -> Bool {
            other.matchID == source.matchID || (other.pageIndex == source.pageIndex &&
                source.range.location < NSMaxRange(other.range) && other.range.location < end)
        }
        if lines.contains(where: { $0.source.map(overlaps) == true }) || statedSource.map(overlaps) == true {
            issue = .duplicateSource
            return false
        }
        if asStated && stated != nil && !replacingStated {
            issue = .confirmStatedReplacement
            return false
        }
        var next = ledger
        if asStated {
            next.stated = source.cents
            next.statedSource = source
        } else {
            next.lines.append(Line(cents: source.cents, source: source))
        }
        guard commit(next) else { return false }
        sourceBinding = binding
        return true
    }

    mutating func remove(_ id: UUID) {
        guard !editing else { return }
        var next = ledger
        next.lines.removeAll { $0.id == id }
        commit(next)
    }

    mutating func undo() {
        guard !editing, let previous = history.popLast() else { return }
        ledger = previous
        issue = nil
    }

    // Validate the entire proposed change first. Even a deletion can overflow a later prefix.
    @discardableResult
    private mutating func commit(_ candidate: Ledger) -> Bool {
        let next: Ledger
        switch Self.recalculate(candidate) {
        case .success(let checked): next = checked
        case .failure(let problem):
            issue = problem
            return false
        }
        if next != ledger {
            if history.count == Self.maximumHistory { history.removeFirst() }
            history.append(ledger)
            ledger = next
        }
        cancel()
        return true
    }

    private static func recalculate(_ candidate: Ledger) -> Result<Ledger, Problem> {
        var next = candidate
        var sum: Int64 = 0
        for i in next.lines.indices {
            let (result, overflow) = sum.addingReportingOverflow(next.lines[i].cents)
            guard !overflow else { return .failure(.runningTotal) }
            sum = result
            next.lines[i].balance = sum
        }
        next.difference = nil
        if let stated = next.stated, !next.lines.isEmpty {
            let (result, overflow) = sum.subtractingReportingOverflow(stated)
            guard !overflow else { return .failure(.difference) }
            next.difference = result
        }
        return .success(next)
    }
}

extension CalculatorTape {
    enum DraftError: LocalizedError {
        case unverified, sizeLimit

        var errorDescription: String? {
            switch self {
            case .unverified: return "The tape draft could not be verified for this PDF."
            case .sizeLimit: return "The tape exceeds the draft size limit."
            }
        }
    }

    /// The PDF reader owns creation and verification of these references.
    struct DraftSource: Codable, Hashable {
        let pageIndex: Int
        let location: Int
        let length: Int
        let matchID: String
        let evidenceID: String
    }

    private struct DraftLine: Codable {
        let id: UUID
        let cents: String
        let source: DraftSource?
    }

    private struct DraftLedger: Codable {
        let lines: [DraftLine]
        let stated: String?
        let statedSource: DraftSource?
    }

    private enum DraftTarget: String, Codable { case newLine, edit, stated }

    private struct Draft: Codable {
        let version: Int
        let digest: String
        let sessionID: UUID
        let sourceSessionID: UUID?
        let ledger: DraftLedger
        let history: [DraftLedger]
        let input: String
        let target: DraftTarget
        let editID: UUID?
        let problem: Problem?
    }

    private static let draftVersion = 1
    private static let draftByteLimit = 512 * 1024
    private static let draftLedgerLineLimit = 1_024
    private static let draftTotalLineLimit = 8_192
    private static let draftInputByteLimit = 4_096

    func encodeDraft(digest: String, sessionID: UUID,
                     checkedSource: (TapeSource) throws -> DraftSource) throws -> Data {
        guard matchesSourceBinding(sessionID: sessionID, digest: digest) else { throw DraftError.unverified }
        try Self.checkDraftSize(input: input, currentRows: lines.count, historyRows: history.map { $0.lines.count })

        func encodeSource(_ source: TapeSource?, cents: Int64?) throws -> DraftSource? {
            guard let source else { return nil }
            guard sourceBinding == SourceBinding(sessionID: sessionID, digest: digest),
                  source.sessionID == sessionID, source.digest == digest, source.cents == cents
            else { throw DraftError.unverified }
            return try checkedSource(source)
        }

        func encodeLedger(_ ledger: Ledger) throws -> DraftLedger {
            let rows = try ledger.lines.map { row in
                DraftLine(id: row.id, cents: String(row.cents), source: try encodeSource(row.source, cents: row.cents))
            }
            return DraftLedger(lines: rows, stated: ledger.stated.map { String($0) },
                               statedSource: try encodeSource(ledger.statedSource, cents: ledger.stated))
        }

        let destination: DraftTarget
        let editID: UUID?
        switch target {
        case .newLine: (destination, editID) = (.newLine, nil)
        case .stated: (destination, editID) = (.stated, nil)
        case .edit(let id): (destination, editID) = (.edit, id)
        }
        let draft = Draft(version: Self.draftVersion, digest: digest, sessionID: sessionID,
                          sourceSessionID: sourceBinding?.sessionID, ledger: try encodeLedger(ledger),
                          history: try history.map(encodeLedger), input: input, target: destination,
                          editID: editID, problem: issue)
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        guard let bytes = try? encoder.encode(draft) else { throw DraftError.unverified }
        guard bytes.count <= Self.draftByteLimit else { throw DraftError.sizeLimit }
        return bytes
    }

    static func decodeDraft(_ data: Data, digest: String, sessionID: UUID,
                            verifiedSource: (DraftSource) throws -> TapeSource) throws -> CalculatorTape {
        guard data.count <= draftByteLimit else { throw DraftError.sizeLimit }
        guard let draft = try? JSONDecoder().decode(Draft.self, from: data), draft.version == draftVersion,
              draft.digest == digest, draft.sourceSessionID.map({ $0 == draft.sessionID }) != false
        else { throw DraftError.unverified }
        try checkDraftSize(input: draft.input, currentRows: draft.ledger.lines.count,
                           historyRows: draft.history.map { $0.lines.count })

        func decodeCents(_ value: String) throws -> Int64 {
            // A JSON number can lose integer precision in intermediate tools.
            guard value.utf8.count <= 20, let cents = Int64(value), String(cents) == value
            else { throw DraftError.unverified }
            return cents
        }

        func decodeSource(_ reference: DraftSource?, cents: Int64?) throws -> TapeSource? {
            guard let reference else { return nil }
            guard draft.sourceSessionID != nil, let cents else { throw DraftError.unverified }
            let source = try verifiedSource(reference)
            guard source.sessionID == sessionID, source.digest == digest, source.cents == cents
            else { throw DraftError.unverified }
            return source
        }

        func decodeLedger(_ stored: DraftLedger) throws -> Ledger {
            var ids = Set<UUID>()
            let rows = try stored.lines.map { row in
                guard ids.insert(row.id).inserted else { throw DraftError.unverified }
                let cents = try decodeCents(row.cents)
                return Line(id: row.id, cents: cents, source: try decodeSource(row.source, cents: cents))
            }
            let stated = try stored.stated.map(decodeCents)
            let statedSource = try decodeSource(stored.statedSource, cents: stated)
            let sources = (rows.compactMap(\.source) + [statedSource].compactMap { $0 }).sorted {
                ($0.pageIndex, $0.range.location) < ($1.pageIndex, $1.range.location)
            }
            for (previous, next) in zip(sources, sources.dropFirst()) where previous.pageIndex == next.pageIndex {
                guard NSMaxRange(previous.range) <= next.range.location else { throw DraftError.unverified }
            }
            let candidate = Ledger(lines: rows, stated: stated, statedSource: statedSource)
            guard case .success(let checked) = recalculate(candidate) else { throw DraftError.unverified }
            return checked
        }

        let ledger = try decodeLedger(draft.ledger)
        let history = try draft.history.map(decodeLedger)
        let target: Target
        switch (draft.target, draft.editID) {
        case (.newLine, nil): target = .newLine
        case (.stated, nil): target = .stated
        case (.edit, .some(let id)) where ledger.lines.contains(where: { $0.id == id }): target = .edit(id)
        default: throw DraftError.unverified
        }

        // Publish the new session binding only after every ledger has passed.
        var tape = CalculatorTape()
        tape.ledger = ledger
        tape.history = history
        tape.target = target
        tape.input = draft.input
        tape.issue = draft.problem
        tape.sourceBinding = SourceBinding(sessionID: sessionID, digest: digest)
        return tape
    }

    private static func checkDraftSize(input: String, currentRows: Int, historyRows: [Int]) throws {
        guard input.utf8.count <= draftInputByteLimit, currentRows <= draftLedgerLineLimit,
              historyRows.count <= maximumHistory, historyRows.allSatisfy({ $0 <= draftLedgerLineLimit }),
              historyRows.reduce(currentRows, +) <= draftTotalLineLimit else { throw DraftError.sizeLimit }
    }
}
