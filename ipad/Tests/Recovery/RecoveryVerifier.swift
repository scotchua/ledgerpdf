import CoreGraphics
import Foundation

private typealias Lab = RecoveryLab
private typealias Windows = [String: [String?]]

private struct Corpus: Decodable {
    let documents: [String: String]
    let revisions: [String: Revision]
    let vectors: [Vector]

    struct Revision: Decodable {
        let document: String
        let complete: Bool
        let rowsCents: [Int64]
        let statedCents: Int64?
        let totalCents: Int64
        let varianceCents: Int64?
    }

    struct Vector: Decodable {
        let id: String
        let initialTick: Int
        let initialWindows: Windows
        let recoverable: [String]
        let steps: [Step]
    }

    struct Step: Decodable {
        let action: String
        let window, candidate, pause, fault, priorComplete, attemptedRevision: String?
        let tick: Int?
        let replacement: [String?]?
        let expected: [Observation]
    }

    struct Observation: Decodable {
        let status: String
        let windows: Windows
    }
}

private func tape(_ rows: [Int64], stated: Int64? = nil) -> CalculatorTape {
    var result = CalculatorTape()
    for value in rows {
        result.input = CalculatorTape.amount(value)
        result.submit()
        precondition(result.problem == nil)
    }
    if let stated {
        result.begin(.stated)
        result.input = CalculatorTape.amount(stated)
        result.submit()
        precondition(result.problem == nil)
    }
    return result
}

private func restore(_ lab: Lab, _ window: String) -> Bool {
    guard let offer = lab.offer(window), let request = lab.begin(offer),
          lab.prepare(request) else { return false }
    return lab.activate(request)
}

private func exercise(_ vector: Corpus.Vector, corpus: Corpus, trial: Int) {
    var lab = Lab(tick: vector.initialTick)
    let documents = corpus.documents.mapValues {
        Lab.Document(session: UUID(), digest: UUID().uuidString, name: $0)
    }
    let revisions = corpus.revisions.mapValues { tape($0.rowsCents, stated: $0.statedCents) }
    var offers: [String: Lab.Offer] = [:]
    var requests: [String: Lab.Request] = [:]

    func open(_ window: String, _ snapshot: [String?]) {
        lab.open(window, document: documents[snapshot[0]!]!,
                 tape: snapshot[1].map { revisions[$0]! } ?? CalculatorTape())
    }

    func matches(_ expected: Windows) -> Bool {
        guard expected.keys == vector.initialWindows.keys else { return false }
        for (key, snapshot) in expected {
            guard lab.document(key) == documents[snapshot[0]!], let live = lab.tape(key) else { return false }
            let record = snapshot[1].map { corpus.revisions[$0]! }
            guard record?.complete != false, live.lines.map(\.cents) == (record?.rowsCents ?? []),
                  live.stated == record?.statedCents, live.calculated == record?.totalCents,
                  live.difference == record?.varianceCents, live.input.isEmpty, !live.editing,
                  live.canUndo == (record != nil) else { return false }
            var sum: Int64 = 0
            for line in live.lines {
                sum += line.cents
                guard sum == line.balance else { return false }
            }
        }
        return true
    }

    // A fault vector describes what can survive. Seed only its input revision.
    let write = vector.steps.first { $0.action == "fault_and_relaunch" }
    let seeds = write.map { [$0.priorComplete].compactMap { $0 } } ?? vector.recoverable
    for name in seeds {
        let record = corpus.revisions[name]!
        let key = vector.initialWindows.first { $0.value[0] == record.document }?.key ?? "W1"
        lab.open(key, document: documents[record.document]!, tape: revisions[name]!)
        if record.complete {
            precondition(lab.save(key, expires: 120))
        } else {
            lab.stageIncomplete(key)
        }
    }
    lab = lab.relaunched()
    for (key, snapshot) in vector.initialWindows { open(key, snapshot) }
    precondition(matches(vector.initialWindows))

    for step in vector.steps {
        let key = step.window ?? "W1"
        if let tick = step.tick { lab.advance(to: tick) }
        var result = "unchanged"
        switch step.action {
        case "inspect_offer":
            offers[key] = lab.offer(key)!
        case "inspect_candidate":
            precondition(lab.hasIncomplete(key))
        case "fault_and_relaunch":
            let name = step.attemptedRevision!
            lab.open(key, document: documents[corpus.revisions[name]!.document]!, tape: revisions[name]!)
            let fault = Lab.Fault(rawValue: step.fault!)!
            let count = trial % (revisions[name]!.lines.count + 1)
            precondition(!lab.save(key, expires: 120, fault: fault, interruptAt: count))
            let expected: Lab.Progress
            switch fault {
            case .terminateBeforeStaging, .terminateAfterPublication: expected = .idle
            case .terminateAfterStaging: expected = .unchecked
            case .terminateBeforePublication: expected = .verified
            case .exhaustionBeforePublication: expected = .partialRows(count)
            case .migrationInterruptionBeforePublication: expected = .converting(count)
            }
            precondition(lab.progress(key) == expected)
            lab = lab.relaunched()
            precondition(lab.tape(key) == nil)
            for (window, snapshot) in vector.initialWindows { open(window, snapshot) }
        case "resume_after_fault":
            if lab.offer(key) == nil {
                precondition(step.candidate == nil, "Lost the last complete revision")
                result = lab.hasIncomplete(key) ? "recovery_failure" : "no_candidate"
            } else {
                precondition(restore(lab, key))
                result = "restored"
            }
        case "resume":
            if let offer = offers[key] {
                let request = lab.begin(offer)!
                precondition(lab.prepare(request) && lab.activate(request))
                result = "restored"
            } else {
                result = restore(lab, key) ? "restored" : "blocked"
            }
        case "begin_resume":
            let request = lab.begin(lab.offer(key)!)!
            requests[key] = request
            if step.pause != "during-preparation" { precondition(lab.prepare(request)) }
        case "finish_resume":
            result = lab.activate(requests[key]!) ? "restored" : "blocked"
            if step.tick == 121 { precondition(result == "blocked") }
        case "cancel":
            lab.cancel(key)
            result = "cancelled"
        case "release_pending_completion":
            if let request = requests[key] {
                precondition(!lab.prepare(request) && !lab.activate(request))
            } else {
                precondition(lab.begin(offers[key]!) == nil)
            }
        case "replace_document":
            open(key, step.replacement!)
        case "focus":
            // Read another window without rebinding the pending operation.
            precondition(lab.tape(key) != nil)
        default:
            preconditionFailure("Unsupported action: \(step.action)")
        }
        precondition(step.expected.contains { $0.status == result && matches($0.windows) },
                     "\(vector.id) / \(step.action) produced \(result) or unexpected live state")
    }
}

@main
private enum RecoveryVerifier {
    static func main() throws {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let corpus = try decoder.decode(Corpus.self, from: Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[1])))
        precondition(corpus.vectors.count == 23 && Set(corpus.vectors.map(\.id)).count == 23)
        var faults: [String: Int] = [:]
        for vector in corpus.vectors {
            let fault = vector.steps.first?.fault
            for trial in 0..<(fault == nil ? 1 : 100) {
                exercise(vector, corpus: corpus, trial: trial)
                if let fault { faults[fault, default: 0] += 1 }
            }
        }
        precondition(Set(faults.keys) == Set(Lab.Fault.allCases.map(\.rawValue)))
        precondition(faults.values.sorted() == [100, 100, 200, 200, 200, 200])
        verifyIsolation()
        print("Passed 23 vectors including 800 simulated terminations and 200 failed replacements.")
    }
}

private func verifyIsolation() {
    let a = Lab.Document(session: UUID(), digest: "synthetic-A", name: "sample.pdf")
    let b = Lab.Document(session: a.session, digest: "synthetic-B", name: a.name)
    let other = Lab.Document(session: UUID(), digest: a.digest, name: a.name)
    let lab = Lab(tick: 100)
    lab.open("fragment", document: a, tape: tape([440, -40], stated: 400))
    precondition(lab.tape("fragment")?.difference == 0)
    lab.stageIncomplete("fragment")
    lab.open("fragment", document: b, tape: CalculatorTape())
    precondition(!lab.hasIncomplete("fragment") && lab.offer("fragment") == nil)
    lab.open("fragment", document: a, tape: CalculatorTape())
    precondition(lab.hasIncomplete("fragment") && lab.offer("fragment") == nil)
    lab.discard("fragment")
    precondition(!lab.hasIncomplete("fragment"))

    let source = TapeSource(sessionID: a.session, digest: a.digest, pageIndex: 2,
                            range: NSRange(location: 11, length: 4), matchID: "example",
                            cents: 125, text: "1.25", snippet: "Sales 1.25",
                            crop: CGRect(x: 37, y: 71, width: 560, height: 710),
                            rotation: 90, rect: CGRect(x: 0.1, y: 0.2, width: 0.1, height: 0.03))
    var linked = CalculatorTape()
    precondition(linked.addConfirmed(source, asStated: false))
    let original = linked.lines[0].id
    linked.begin(.edit(original))
    linked.input = "-2.50"
    linked.submit()
    precondition(linked.lines[0].source == nil && linked.canUndo)
    linked.begin(.edit(original))
    linked.input = "1.005"
    linked.submit()
    precondition(linked.problem != nil)

    for document in [b, other] {
        lab.open("foreign", document: document, tape: linked)
        precondition(!lab.save("foreign", expires: 120), "Undo would restore a different source")
    }
    lab.open("one", document: a, tape: linked)
    precondition(lab.save("one", expires: 120))
    lab.open("two", document: a, tape: tape([Int64.min]))
    precondition(lab.offer("two") == nil && lab.save("two", expires: 120))
    for document in [b, other] {
        lab.open("one", document: document, tape: CalculatorTape())
        precondition(lab.offer("one") == nil)
    }
    lab.open("one", document: a, tape: CalculatorTape())
    let old = lab.begin(lab.offer("one")!)!
    precondition(lab.prepare(old))
    lab.open("one", document: a, tape: tape([1]))
    let later = lab.begin(lab.offer("one")!)!
    precondition(lab.prepare(later) && !lab.activate(old))
    precondition(lab.tape("one")!.calculated == 1)
    precondition(lab.activate(later) && !lab.activate(later))
    var recovered = lab.tape("one")!
    precondition(recovered.lines == linked.lines && recovered.target == .edit(original))
    precondition(recovered.input == "1.005" && recovered.problem == linked.problem)
    recovered.cancel()
    recovered.undo()
    precondition(recovered.lines.first?.source == source && recovered.calculated == 125)

    let waiting = lab.begin(lab.offer("one")!)!
    precondition(lab.prepare(waiting))
    lab.discard("one")
    precondition(!lab.activate(waiting) && lab.offer("one") == nil && !lab.hasIncomplete("one"))
    precondition(lab.tape("one")?.input == "1.005")
    let restarted = lab.relaunched()
    restarted.open("one", document: a, tape: CalculatorTape())
    restarted.open("two", document: a, tape: CalculatorTape())
    precondition(restarted.offer("one") == nil && !restarted.activate(waiting))
    precondition(restore(restarted, "two") && restarted.tape("two")?.calculated == Int64.min)
    let stale = restarted.begin(restarted.offer("two")!)!
    precondition(restarted.prepare(stale))
    precondition(restarted.save("two", expires: 120))
    precondition(!restarted.activate(stale))
    let deadline = restarted.begin(restarted.offer("two")!)!
    precondition(restarted.prepare(deadline))
    restarted.advance(to: 120)
    restarted.advance(to: 119)
    precondition(!restarted.activate(deadline) && restarted.offer("two") == nil)
    precondition(!restarted.save("two", expires: 120))
    print("Passed draft, undo, source, window, purge, stale request and deadline checks.")
}
