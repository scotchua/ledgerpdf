import XCTest

final class BinderUITests: XCTestCase {
    private let app = XCUIApplication()

    override func setUpWithError() throws {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
    }

    func testPreparerAndReviewerCompleteReturnResolveSignAndReopenCycle() {
        launch()
        enterTapeAmount("125.50")
        openBinder()
        tap("binder.create")
        expectStatus(signed: 0, open: 0)
        assertPage(1)
        enterText(for: "binder.attach", "Supply detail")
        expectContaining(element("binder.tape.0"), text: "Supply detail")
        expectContaining(element("binder.tape.0"), text: "125.50")
        tap("binder.close")
        tap("tape.undo")
        expectLabel(element("tape.total"), "—")
        enterTapeAmount("124.50")
        openBinder()
        enterText(for: "binder.attach", "Service detail")
        expectContaining(element("binder.tape.0"), text: "125.50")
        expectContaining(element("binder.tape.1"), text: "Service detail")
        expectContaining(element("binder.tape.1"), text: "124.50")
        tap("binder.mark")
        enterText(for: "binder.comment", "Agreed to the synthetic invoice.")
        expectContaining(element("binder.note.0"), text: "Agreed to the synthetic invoice.")
        expectStatus(signed: 0, open: 0)
        requireUnavailable("binder.sign")

        setRole("Reviewer")
        enterText(for: "binder.raise", "Check supply evidence")
        expectStatus(signed: 0, open: 1)
        tap("binder.page.next")
        assertPage(2)
        enterText(for: "binder.raise", "Check second page evidence")
        expectStatus(signed: 0, open: 2)
        tap("binder.queue")
        expectQueue(preparer: 2, reviewer: 0, resolved: 0)
        expectContaining(element("binder.finding.0"), text: "Check supply evidence")
        expectContaining(element("binder.finding.1"), text: "Check second page evidence")

        setRole("Preparer")
        requireUnavailable("binder.resolve.0")
        enterText(for: "binder.correct.0", "Attached the first source.")
        expectQueue(preparer: 1, reviewer: 1, resolved: 0)
        expectStatus(signed: 0, open: 2)
        setRole("Reviewer")
        enterText(for: "binder.return.0", "Identify the second source.")
        expectQueue(preparer: 2, reviewer: 0, resolved: 0)
        expectStatus(signed: 0, open: 2)
        setRole("Preparer")
        enterText(for: "binder.correct.0", "Attached both sources.")
        expectQueue(preparer: 1, reviewer: 1, resolved: 0)
        setRole("Reviewer")
        enterText(for: "binder.resolve.0", "Verified both sources.")
        expectQueue(preparer: 1, reviewer: 0, resolved: 1)
        expectStatus(signed: 0, open: 1)
        tap("binder.pages")
        assertPage(2)
        requireUnavailable("binder.sign")
        tap("binder.page.previous")
        assertPage(1)
        tap("binder.sign")
        expectStatus(signed: 1, open: 1)
        capture("Wide binder · one signed page and one open finding")

        tap("binder.queue")
        setRole("Preparer")
        enterText(for: "binder.correct.1", "Rechecked the second page.")
        expectQueue(preparer: 0, reviewer: 1, resolved: 1)
        expectStatus(signed: 1, open: 1)
        setRole("Reviewer")
        enterText(for: "binder.resolve.1", "Verified the second page.")
        expectQueue(preparer: 0, reviewer: 0, resolved: 2)
        expectStatus(signed: 1, open: 0)
        tap("binder.pages")
        for page in 2...4 {
            tap("binder.page.next")
            assertPage(page)
            tap("binder.sign")
            expectStatus(signed: page, open: 0)
        }
        capture("Wide binder · four signed pages and no open findings")

        tap("binder.queue")
        enterText(for: "binder.reopen.0", "Check the replacement evidence.")
        expectQueue(preparer: 1, reviewer: 0, resolved: 1)
        expectStatus(signed: 3, open: 1)
        setRole("Preparer")
        enterText(for: "binder.correct.0", "Updated the support.")
        expectQueue(preparer: 0, reviewer: 1, resolved: 1)
        setRole("Reviewer")
        enterText(for: "binder.resolve.0", "Verified the update.")
        expectQueue(preparer: 0, reviewer: 0, resolved: 2)
        expectStatus(signed: 3, open: 0)
        tap("binder.pages")
        for page in [3, 2, 1] {
            tap("binder.page.previous")
            assertPage(page)
        }
        tap("binder.sign")
        expectStatus(signed: 4, open: 0)
        setRole("Preparer")
        tap("binder.mark")
        expectStatus(signed: 3, open: 0)
        tap("binder.history")
        expectVisibleText(containing: "Check the replacement evidence.")
        expectVisibleText(containing: "Verified the update.")
        expectVisibleText(containing: "Agreed to the synthetic invoice.")
    }

    func testRollForwardRequiresConfirmationAndKeepsTheOpenFinding() {
        launch()
        openBinder()
        tap("binder.create")
        enterText(for: "binder.comment", "Prior period note")
        setRole("Reviewer")
        tap("binder.sign")
        tap("binder.page.next")
        enterText(for: "binder.raise", "Carry this check forward")
        expectStatus(signed: 1, open: 1)
        tap("binder.page.previous")
        assertPage(1)
        setRole("Preparer")

        tap("binder.roll")
        XCTAssertTrue(element("binder.confirmRoll").waitForExistence(timeout: 8))
        tap("binder.confirmRoll")
        expectStatus(signed: 0, open: 1)
        tap("binder.queue")
        expectQueue(preparer: 1, reviewer: 0, resolved: 0)
        expectContaining(element("binder.finding.0"), text: "Carry this check forward")
        tap("binder.history")
        expectVisibleText(containing: "Prior period note")
        capture("Roll-forward · prior history and current review required")
    }

    func testLegacyImportPreservesAttributionWithoutCurrentSignoffs() {
        launch()
        openBinder()
        tap("binder.legacy")
        expectStatus(signed: 0, open: 1)
        assertPage(1)
        expectContaining(element("binder.note.0"), text: "Prior note")
        tap("binder.queue")
        expectQueue(preparer: 1, reviewer: 0, resolved: 0)
        expectContaining(element("binder.finding.0"), text: "Check balance")
        tap("binder.history")
        expectVisibleText(containing: "Legacy P")
        expectVisibleText(containing: "Legacy R")
        capture("Synthetic legacy import · historical attribution only")
    }

    func testSameNameReplacementProtectsBinderWithoutAnyTapeWork() {
        launch(fixture: "--reader-tape-fixture", pages: 1)
        expectLabel(element("reader.filename"), "Statement.pdf")
        openBinder()
        tap("binder.create")
        enterText(for: "binder.comment", "This note belongs to the original PDF.")
        setRole("Reviewer")
        tap("binder.sign")
        expectStatus(signed: 1, pages: 1, open: 0)
        tap("binder.close")

        tap("gate.failed")
        expectContaining(element("reader.message"), text: "could not be found")
        expectLabel(element("reader.position"), "Page 1 of 1")
        openBinder()
        expectStatus(signed: 1, pages: 1, open: 0)
        expectContaining(element("binder.note.0"), text: "This note belongs to the original PDF.")
        tap("binder.close")

        tap("gate.replace")
        XCTAssertTrue(app.buttons["Keep current PDF"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts.containing(NSPredicate(format: "label CONTAINS[c] %@",
                                                               "permanently discard this window’s binder")).firstMatch.exists)
        app.buttons["Keep current PDF"].tap()
        expectLabel(element("reader.position"), "Page 1 of 1")
        openBinder()
        expectStatus(signed: 1, pages: 1, open: 0)
        expectContaining(element("binder.role"), text: "Reviewer")
        expectContaining(element("binder.note.0"), text: "This note belongs to the original PDF.")
        tap("binder.close")

        tap("gate.replace")
        let discard = app.buttons["Discard and open"]
        XCTAssertTrue(discard.waitForExistence(timeout: 10))
        discard.tap()
        expectLabel(element("reader.position"), "Page 1 of 2")
        expectLabel(element("reader.filename"), "Statement.pdf")
        openBinder()
        XCTAssertTrue(element("binder.create").waitForExistence(timeout: 8))
        tap("binder.create")
        expectStatus(signed: 0, pages: 2, open: 0)
        expectContaining(element("binder.role"), text: "Preparer")
        XCTAssertFalse(element("binder.note.0").exists)

        app.terminate()
        launch(fixture: "--reader-tape-fixture", pages: 1)
        openBinder()
        XCTAssertTrue(element("binder.create").waitForExistence(timeout: 8))
        XCTAssertFalse(element("binder.status").exists)
    }

    func testCompactLargeTextKeyboardAndPageJump() {
        launch(extra: ["--reader-binder-compact"])
        let entry = app.buttons["reader.binder"]
        XCTAssertTrue(entry.waitForExistence(timeout: 8))
        XCTAssertTrue(entry.isEnabled)
        app.typeKey("b", modifierFlags: [.command, .shift])
        assertDisclosure()
        tap("binder.create")
        expectStatus(signed: 0, open: 0)
        let disclosure = element("binder.disclosure")
        let done = element("binder.close")
        XCTAssertTrue(app.frame.contains(disclosure.frame))
        XCTAssertLessThanOrEqual(disclosure.frame.width, 375)
        XCTAssertGreaterThan(disclosure.frame.height, 44)
        XCTAssertTrue(app.frame.contains(done.frame))
        XCTAssertGreaterThanOrEqual(done.frame.height, 44)
        capture("375-point binder with extra-large text and simulation disclosure")
        tap("binder.page.next")
        assertPage(2)
        tap("binder.jump")
        expectLabel(element("reader.position"), "Page 2 of 4")
        XCTAssertTrue(disclosure.waitForNonExistence(timeout: 8))
        openBinder()
        assertPage(2)
    }

    private func launch(fixture: String = "--reader-source-fixture", pages: Int = 4, extra: [String] = []) {
        app.launchArguments = [fixture, "--reader-binder-gates"] + extra
        app.launch()
        expectLabel(element("reader.position"), "Page 1 of \(pages)", timeout: 20)
    }

    private func openBinder() {
        tap("reader.binder")
        assertDisclosure()
    }

    private func assertDisclosure() {
        let disclosure = element("binder.disclosure")
        expectContaining(disclosure, text: "simulat")
        expectContaining(disclosure, text: "this window")
    }

    private func assertPage(_ page: Int) {
        expectLabel(element("binder.pageLabel"), "Page \(page) of 4")
    }

    private func expectStatus(signed: Int, pages: Int = 4, open: Int,
                              file: StaticString = #filePath, line: UInt = #line) {
        expectLabel(element("binder.status"), "\(signed) of \(pages) signed · \(open) open", file: file, line: line)
        expectLabel(element("binder.clean"), signed == pages && open == 0 ? "Review complete" : "Review needed",
                    file: file, line: line)
    }

    private func expectQueue(preparer: Int, reviewer: Int, resolved: Int,
                             file: StaticString = #filePath, line: UInt = #line) {
        expectLabel(element("binder.counts"), "Preparer \(preparer) · Reviewer \(reviewer) · Resolved \(resolved)",
                    file: file, line: line)
    }

    private func setRole(_ role: String, file: StaticString = #filePath, line: UInt = #line) {
        tap("binder.role", file: file, line: line)
        expectContaining(element("binder.role"), text: role, file: file, line: line)
    }

    private func enterTapeAmount(_ amount: String) {
        if !element("tape.input").exists { tap("reader.tape") }
        let field = app.textFields["tape.input"]
        XCTAssertTrue(field.waitForExistence(timeout: 8))
        field.tap()
        field.typeText(amount)
        tap("tape.submit")
        expectLabel(element("tape.total"), amount)
        let done = element("tape.done")
        if done.exists && done.isHittable { done.tap() }
    }

    private func enterText(for action: String, _ text: String,
                           file: StaticString = #filePath, line: UInt = #line) {
        tap(action, file: file, line: line)
        let field = element("binder.text")
        XCTAssertTrue(field.waitForExistence(timeout: 8), action, file: file, line: line)
        field.tap()
        field.typeText(text)
        tap("binder.commit", file: file, line: line)
        XCTAssertTrue(field.waitForNonExistence(timeout: 8), action, file: file, line: line)
    }

    private func requireUnavailable(_ identifier: String, file: StaticString = #filePath, line: UInt = #line) {
        let button = app.buttons[identifier].firstMatch
        XCTAssertTrue(!button.exists || !button.isEnabled, "\(identifier) is available", file: file, line: line)
    }

    private func element(_ identifier: String) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: identifier).firstMatch
    }

    private func tap(_ identifier: String, file: StaticString = #filePath, line: UInt = #line) {
        let button = app.buttons[identifier].firstMatch
        XCTAssertTrue(button.waitForExistence(timeout: 8), identifier, file: file, line: line)
        reveal(button)
        XCTAssertTrue(button.isHittable, identifier, file: file, line: line)
        XCTAssertTrue(button.isEnabled, identifier, file: file, line: line)
        button.tap()
    }

    private func reveal(_ element: XCUIElement) {
        let scroll = app.scrollViews["binder.scroll"].firstMatch
        guard !element.isHittable, scroll.exists, scroll.isHittable else { return }
        // SwiftUI can create a control in the hierarchy before it scrolls into view.
        // Use its frame to choose a direction, with bounded gestures for a missing frame.
        for _ in 0..<5 where !element.isHittable {
            let bounds = scroll.frame
            let target = element.frame
            let distance = target.midY - bounds.midY
            if target.isEmpty || abs(distance) > 2 * bounds.height {
                if !target.isEmpty && distance < 0 { scroll.swipeDown() }
                else { scroll.swipeUp() }
                continue
            }
            // A full flick can skip past a short history row in both directions.
            // Drag toward the center and stop without inertial scrolling.
            let offset = min(0.38, max(-0.38, distance / (2 * max(1, bounds.height))))
            let start = scroll.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5 + offset))
            let end = scroll.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5 - offset))
            start.press(forDuration: 0.08, thenDragTo: end, withVelocity: .fast, thenHoldForDuration: 0.2)
        }
    }

    private func expectLabel(_ target: XCUIElement, _ label: String, timeout: TimeInterval = 8,
                             file: StaticString = #filePath, line: UInt = #line) {
        let predicate = NSPredicate(format: "exists == true AND label == %@", label)
        let expectation = XCTNSPredicateExpectation(predicate: predicate, object: target)
        XCTAssertEqual(XCTWaiter.wait(for: [expectation], timeout: timeout), .completed,
                       "Expected \(label), observed \(target.exists ? target.label : "missing")",
                       file: file, line: line)
    }

    private func expectContaining(_ target: XCUIElement, text: String,
                                  file: StaticString = #filePath, line: UInt = #line) {
        let predicate = NSPredicate(format: "exists == true AND label CONTAINS[c] %@", text)
        let expectation = XCTNSPredicateExpectation(predicate: predicate, object: target)
        XCTAssertEqual(XCTWaiter.wait(for: [expectation], timeout: 8), .completed,
                       "Expected \(text) in \(target.exists ? target.label : "missing")", file: file, line: line)
    }

    private func expectVisibleText(containing text: String, file: StaticString = #filePath, line: UInt = #line) {
        let predicate = NSPredicate(format: "label CONTAINS[c] %@", text)
        let target = app.staticTexts.containing(predicate).firstMatch
        XCTAssertTrue(target.waitForExistence(timeout: 8), text, file: file, line: line)
        reveal(target)
        XCTAssertTrue(target.isHittable, text, file: file, line: line)
    }

    private func capture(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
