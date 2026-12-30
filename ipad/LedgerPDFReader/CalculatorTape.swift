import Foundation

/// A single window's scratch work. No persistence or PDF attachment.
struct CalculatorTape {
    struct Line: Identifiable, Equatable {
        let id = UUID()
        var cents: Int64
        var balance: Int64 = 0
    }

    enum Target: Equatable {
        case newLine, edit(UUID), stated
    }

    private struct Ledger: Equatable {
        var lines: [Line] = []
        var stated: Int64?
        var difference: Int64?
    }

    private var ledger = Ledger()
    private var history: [Ledger] = []
    var lines: [Line] { ledger.lines }
    var calculated: Int64? { lines.last?.balance }
    var stated: Int64? { ledger.stated }
    var difference: Int64? { ledger.difference }
    var canUndo: Bool { !history.isEmpty }
    private(set) var target = Target.newLine
    // UIKit can write the same string back when ending editing.
    var input = "" { didSet { if oldValue != input { problem = nil } } }
    private(set) var problem: String?
    var hasWork: Bool { !lines.isEmpty || stated != nil || !input.isEmpty || canUndo }
    var editing: Bool { target != .newLine || !input.isEmpty }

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
        } else {
            guard let value = Self.parse(input) else {
                problem = "Invalid amount. Use a format like -12.30."
                return
            }
            switch target {
            case .newLine: next.lines.append(Line(cents: value))
            case .stated: next.stated = value
            case .edit(let id):
                guard let i = lines.firstIndex(where: { $0.id == id }) else { return }
                next.lines[i].cents = value
            }
        }
        commit(next)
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
    private mutating func commit(_ candidate: Ledger) {
        var next = candidate
        var sum: Int64 = 0
        for i in next.lines.indices {
            let (result, overflow) = sum.addingReportingOverflow(next.lines[i].cents)
            guard !overflow else { problem = "Running total out of range. Tape unchanged."; return }
            sum = result
            next.lines[i].balance = sum
        }
        next.difference = nil
        if let stated = next.stated, !next.lines.isEmpty {
            let (result, overflow) = sum.subtractingReportingOverflow(stated)
            guard !overflow else { problem = "Difference out of range. Tape unchanged."; return }
            next.difference = result
        }
        guard next != ledger else { cancel(); return }
        if history.count == 20 { history.removeFirst() }
        history.append(ledger)
        ledger = next
        cancel()
    }
}
