import XCTest

/// Exercise keyboard routing by observing where typed text actually lands.
/// Spoken and Full Keyboard Access traversal also require device checks.
final class ReaderKeyboardUITests: XCTestCase {
    func testFindShortcutFocusAndReturn() {
        let app = launch("--reader-find-fixture")
        let position = app.staticTexts["reader.position"]
        XCTAssertEqual(position.label, "Page 1 of 7")

        // Establish hardware input before focus moves into the numeric field.
        // While the keyboard changes mode, iPadOS can consume the first shortcut.
        app.typeKey(XCUIKeyboardKey.rightArrow.rawValue, modifierFlags: [])
        // The shortcut must transfer text entry from Go to Find without a tap.
        let page = app.textFields["reader.pageEntry"]
        page.tap()
        page.typeKey("a", modifierFlags: .command)
        page.typeKey("2", modifierFlags: [])
        XCTAssertEqual(page.value as? String, "2")
        let query = openFind(in: app)
        query.typeText("ninety")
        XCTAssertEqual(query.value as? String, "ninety")
        XCTAssertTrue(app.buttons["reader.find.submit"].isEnabled)
        query.typeText("\n")
        let result = app.buttons["reader.find.result.1"]
        XCTAssertTrue(result.waitForExistence(timeout: 10))
        XCTAssertTrue(result.label.contains("rotated ninety"), result.label)
        closeFind(query, in: app)

        XCTAssertTrue(page.isHittable)
        page.tap()
        app.typeKey("a", modifierFlags: .command)
        page.typeKey("4", modifierFlags: [])
        XCTAssertEqual(page.value as? String, "4")
        page.typeText("\n")
        waitUntil("Return jumps to physical page 4") { position.label == "Page 4 of 7" }
    }

    func testTapePastePreservesPrecisionAndAccessibilityOrder() {
        let app = launch("--reader-tape-gates")
        let position = app.staticTexts["reader.position"]
        let field = app.textFields["tape.input"]
        let total = app.staticTexts["tape.total"]
        let variance = app.staticTexts["tape.delta"]
        let problem = app.staticTexts["tape.problem"]

        openTape(in: app)
        app.buttons["tape.stated"].tap()
        field.typeText("250.00\n")
        waitUntil("Return saves the stated amount") { app.buttons["tape.stated"].label.contains("250.00") }
        field.tap()
        field.typeText("125.50")
        field.typeText("\n")
        waitUntil("Return commits the seed row exactly once") {
            total.label == "125.50" && variance.label == "-124.50"
        }
        XCTAssertTrue(app.buttons["tape.edit.0"].exists)
        XCTAssertFalse(app.buttons["tape.edit.1"].exists)

        copySyntheticText("1.005", in: app)
        openTape(in: app)
        paste("1.005", into: field, in: app)
        field.typeText("\n")
        XCTAssertTrue(problem.waitForExistence(timeout: 5))
        XCTAssertFalse(problem.label.isEmpty)
        XCTAssertEqual(field.value as? String, "1.005")
        XCTAssertEqual(total.label, "125.50")
        XCTAssertEqual(variance.label, "-124.50")
        XCTAssertFalse(app.buttons["tape.edit.1"].exists)
        capture("Pasted extra precision rejected without rounding")

        copySyntheticText("1,234.50", in: app)
        openTape(in: app)
        XCTAssertEqual(field.value as? String, "1.005")
        paste("1,234.50", into: field, in: app)
        for _ in 0..<2 {
            field.typeText("\n")
            XCTAssertTrue(problem.waitForExistence(timeout: 5))
            XCTAssertEqual(field.value as? String, "1,234.50")
            XCTAssertEqual(total.label, "125.50")
            XCTAssertEqual(variance.label, "-124.50")
        }
        copySyntheticText("-12.34", in: app)
        openTape(in: app)
        XCTAssertEqual(field.value as? String, "1,234.50")
        paste("-12.34", into: field, in: app)
        field.typeText("\n")
        waitUntil("Return commits the exact signed pasted amount") {
            total.label == "113.16" && variance.label == "-136.84"
        }
        XCTAssertFalse(problem.exists)
        let second = app.buttons["tape.edit.1"]
        XCTAssertTrue(second.exists)
        XCTAssertTrue(second.label.contains("-12.34"), second.label)
        XCTAssertFalse(app.buttons["tape.edit.2"].exists)
        XCTAssertEqual(position.label, "Page 1 of 1")

        let done = app.buttons["tape.done"]
        if done.exists { done.tap() }
        assertTapeOrder(in: app)
        capture("Signed paste and tape accessibility order")
    }

    // Inspect the hierarchy even if an earlier hardware key aborts the paste test.
    func testTapeAccessibilityOrderAfterTouchEntry() {
        let app = launch("--reader-tape-gates")
        app.buttons["reader.tape"].tap()
        let field = app.textFields["tape.input"]
        field.tap()
        for amount in ["125.50", "-12.34"] {
            field.typeText(amount)
            app.buttons["tape.submit"].tap()
        }
        XCTAssertEqual(app.staticTexts["tape.total"].label, "113.16")
        if app.buttons["tape.done"].exists { app.buttons["tape.done"].tap() }
        assertTapeOrder(in: app)
        capture("Touch entry accessibility order")
    }

    private func assertTapeOrder(in app: XCUIApplication) {
        let order = [
            "reader.filename", "reader.position", "tape.heading",
            "tape.total", "tape.stated", "tape.delta", "tape.edit.0", "tape.edit.1",
            "tape.input", "tape.submit"
        ]
        // A flattened XCUI query enumerates shallow siblings before nested
        // rows. Walk each accessibility container in order, including its
        // children, before proceeding to its next sibling.
        func orderedIDs(_ node: XCUIElementSnapshot) -> [String] {
            let own = order.contains(node.identifier) ? [node.identifier] : []
            return own + node.children.flatMap(orderedIDs)
        }
        guard let root = try? app.snapshot() else {
            return XCTFail("Cannot inspect the reader accessibility tree")
        }
        let actual = orderedIDs(root)
        XCTAssertEqual(actual, order,
                       "AX source, position, tape heading, comparison, rows, input and action")
    }

    private func launch(_ fixtureArgument: String) -> XCUIApplication {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = [fixtureArgument]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 20))
        return app
    }

    private func openFind(in app: XCUIApplication) -> XCUIElement {
        app.typeKey("f", modifierFlags: .command)
        let query = app.textFields["reader.find.query"]
        XCTAssertTrue(query.waitForExistence(timeout: 5))
        settleKeyboard(in: app)
        return query
    }

    private func closeFind(_ query: XCUIElement, in app: XCUIApplication) {
        // iPadOS delivers Command-period as UIKeyCommand.inputEscape.
        // Direct XCUIKeyboardKey.escape produced no press on this simulator.
        app.typeKey(".", modifierFlags: .command)
        XCTAssertTrue(query.waitForNonExistence(timeout: 5), "Escape closes Find")
    }

    private func openTape(in app: XCUIApplication) {
        app.typeKey("t", modifierFlags: [.command, .shift])
        XCTAssertTrue(app.textFields["tape.input"].waitForExistence(timeout: 5),
                      "Shift-Command-T opens the Calculator Tape")
    }

    private func copySyntheticText(_ text: String, in app: XCUIApplication) {
        let done = app.buttons["tape.done"]
        if done.exists {
            done.tap()
            XCTAssertTrue(done.waitForNonExistence(timeout: 5))
        }
        let query = openFind(in: app)
        app.typeKey("a", modifierFlags: .command)
        settleKeyboard(in: app)
        query.typeText(text)
        XCTAssertEqual(query.value as? String, text)
        app.typeKey("a", modifierFlags: .command)
        settleKeyboard(in: app)
        app.typeKey("c", modifierFlags: .command)
        settleKeyboard(in: app)
        closeFind(query, in: app)
        XCTAssertFalse(app.textFields["tape.input"].exists)
    }

    private func paste(_ text: String, into field: XCUIElement, in app: XCUIApplication) {
        field.tap()
        app.typeKey("a", modifierFlags: .command)
        app.typeKey("v", modifierFlags: .command)
        waitUntil("Command-V delivers \(text) verbatim") { field.value as? String == text }
    }

    // On iPadOS, XCTest hardware commands can temporarily replace the
    // software keyboard with a short accessory bar. Wait for the expanded
    // keyboard to stay up through the transition before sending more input.
    private func settleKeyboard(in app: XCUIApplication) {
        let keyboard = app.keyboards.firstMatch
        var since: Date?
        waitUntil("Software keyboard returns after hardware input") {
            guard keyboard.exists, keyboard.frame.height > 150 else {
                since = nil
                return false
            }
            guard let start = since else {
                since = Date()
                return false
            }
            return Date().timeIntervalSince(start) > 0.45
        }
    }

    private func waitUntil(_ detail: String, _ ready: () -> Bool) {
        let deadline = Date().addingTimeInterval(5)
        while !ready() && Date() < deadline {
            RunLoop.current.run(until: Date().addingTimeInterval(0.08))
        }
        XCTAssertTrue(ready(), detail)
    }

    private func capture(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
