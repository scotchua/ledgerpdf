import Foundation

@main enum TapeVerifier {
    static func main() {
        typealias Tape = CalculatorTape
        for value in [Int64.min, -123, -1, 0, 1, 120, Int64.max] {
            precondition(Tape.parse(Tape.amount(value, signed: true)) == value)
        }
        for invalid in ["", "-", "1.", ".1", "1.005", "1,000", " 1", "1e2", "1.2.3", "92233720368547758.08", "-92233720368547758.09"] {
            precondition(Tape.parse(invalid) == nil)
        }
        var t = Tape()
        func enter(_ text: String) { t.input = text; t.submit() }
        precondition(t.calculated == nil && t.difference == nil)
        enter("")
        precondition(t.problem != nil)
        t.begin(.stated)
        precondition(t.target == .stated && t.input.isEmpty && t.problem == nil)
        t.cancel()
        t.begin(.stated); enter("0")
        precondition(t.difference == nil && t.stated == 0)
        enter("0.10"); enter("+0.2")
        precondition(t.difference == 30)
        enter("-0.31")
        precondition(t.calculated == -1 && t.difference == -1)
        t.begin(.stated); enter("")
        precondition(t.stated == nil && t.difference == nil)
        t = Tape()
        enter("125.50"); enter("125.50"); t.begin(.stated); enter("250")
        precondition(t.difference == 100)
        t.begin(.edit(t.lines[1].id)); enter("1.005")
        precondition(t.difference == 100 && t.problem != nil && t.input == "1.005")
        t.input = "1.005"
        precondition(t.problem != nil)
        enter("124.50")
        precondition(t.difference == 0)
        t.undo()
        precondition(t.difference == 100)
        t.remove(t.lines[0].id)
        precondition(t.difference == -12450)
        t = Tape()
        enter(Tape.amount(.max)); enter("0.01")
        precondition(t.problem != nil && t.lines.count == 1)
        t.cancel(); t.begin(.stated); enter("-0.01")
        precondition(t.problem != nil && t.stated == nil)
        t.cancel(); enter("-1"); enter("1"); t.remove(t.lines[1].id)
        precondition(t.problem != nil && t.lines.count == 3)
        t.begin(.edit(t.lines[1].id)); enter("0")
        precondition(t.problem != nil && t.lines.map(\.cents) == [Int64.max, -100, 100])
        precondition(t.lines.map(\.balance) == [Int64.max, Int64.max - 100, Int64.max])
        t = Tape()
        t.input = "-"
        precondition(t.hasWork && t.calculated == nil)
        t.cancel()
        precondition(!t.hasWork)
        enter(Tape.amount(.min)); enter("-0.01")
        precondition(t.problem != nil && t.calculated == .min)
        t.cancel(); t.begin(.stated); enter("0.01")
        precondition(t.problem != nil && t.difference == nil)
        t = Tape()
        for n in 1...25 { enter(String(n)) }
        for _ in 1...20 { t.undo() }
        precondition(!t.canUndo && t.calculated == 1500)
        t.begin(.edit(t.lines[0].id)); enter("-5")
        precondition(t.lines.map(\.balance) == [-500, -300, 0, 400, 900])
        print("Tape verifier passed")
    }
}
