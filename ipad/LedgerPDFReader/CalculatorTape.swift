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

/// A single window's scratch work. No persistence or PDF attachment.
struct CalculatorTape {
    struct Line: Identifiable, Equatable {
        let id = UUID()
        var cents: Int64
        var balance: Int64 = 0
        var source: TapeSource?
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
    var input = "" { didSet { if oldValue != input { problem = nil } } }
    private(set) var problem: String?
    var hasWork: Bool { !lines.isEmpty || stated != nil || !input.isEmpty || canUndo }
    var editing: Bool { target != .newLine || !input.isEmpty }

    // The binding outlives edits and undo, so this also covers links found only in history.
    func matchesSourceBinding(sessionID: UUID, digest: String) -> Bool {
        sourceBinding == nil || sourceBinding == SourceBinding(sessionID: sessionID, digest: digest)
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
        problem = nil
        target = destination
    }

    mutating func cancel() {
        problem = nil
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
                problem = "Invalid amount. Use a format like -12.30."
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
            problem = "Finish or cancel the current amount before linking a source."
            return false
        }
        let binding = SourceBinding(sessionID: source.sessionID, digest: source.digest)
        guard sourceBinding == nil || sourceBinding == binding else {
            problem = "This source belongs to a different PDF session."
            return false
        }
        let (end, overflow) = source.range.location.addingReportingOverflow(source.range.length)
        guard source.range.location >= 0, source.range.length > 0, !overflow else {
            problem = "This source range is invalid."
            return false
        }
        func overlaps(_ other: TapeSource) -> Bool {
            other.matchID == source.matchID || (other.pageIndex == source.pageIndex &&
                source.range.location < NSMaxRange(other.range) && other.range.location < end)
        }
        if lines.contains(where: { $0.source.map(overlaps) == true }) || statedSource.map(overlaps) == true {
            problem = "This PDF occurrence is already linked on the tape."
            return false
        }
        if asStated && stated != nil && !replacingStated {
            problem = "Confirm replacement of the stated total to link this source."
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
        problem = nil
    }

    // Validate the entire proposed change first. Even a deletion can overflow a later prefix.
    @discardableResult
    private mutating func commit(_ candidate: Ledger) -> Bool {
        var next = candidate
        var sum: Int64 = 0
        for i in next.lines.indices {
            let (result, overflow) = sum.addingReportingOverflow(next.lines[i].cents)
            guard !overflow else { problem = "Running total out of range. Tape unchanged."; return false }
            sum = result
            next.lines[i].balance = sum
        }
        next.difference = nil
        if let stated = next.stated, !next.lines.isEmpty {
            let (result, overflow) = sum.subtractingReportingOverflow(stated)
            guard !overflow else { problem = "Difference out of range. Tape unchanged."; return false }
            next.difference = result
        }
        if next != ledger {
            if history.count == 20 { history.removeFirst() }
            history.append(ledger)
            ledger = next
        }
        cancel()
        return true
    }
}
