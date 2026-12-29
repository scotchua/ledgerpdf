import XCTest

final class TapeGateTests: XCTestCase {
    func testConsecutiveEntryAndReplacementProtectTheCurrentDraft() {
        continueAfterFailure = false
        let app = launchReader()
        let open = app.buttons["reader.tape"]
        let close = app.buttons["tape.close"]
        let field = app.textFields["tape.input"]
        let submit = app.buttons["tape.submit"]
        let total = app.staticTexts["tape.total"]
        let position = element("reader.position", in: app)
        let message = element("reader.message", in: app)

        tap(open)
        tap(field)
        field.typeText("10.00")
        tap(submit)
        waitUntil("The first amount is included") { total.exists && total.label == "10.00" }

        // The next amount must reach the tape field without another tap to focus it.
        field.typeText("2.00")
        tap(submit)
        waitUntil("Both rows are included") { total.exists && total.label == "12.00" }
        field.typeText("3.25")
        assertDraft(field, total: total)

        tap(close)
        XCTAssertFalse(message.exists)
        tap(app.buttons["gate.failed"])
        XCTAssertTrue(message.waitForExistence(timeout: 10))
        XCTAssertEqual(position.label, "Page 1 of 1")
        capture("Failed open kept the current PDF", in: app)

        tap(open)
        assertDraft(field, total: total)
        tap(close)

        let replace = app.buttons["gate.replace"]
        let keep = app.buttons["Keep current PDF"]
        let discard = app.buttons["Discard and open"]
        tap(replace)
        XCTAssertTrue(keep.waitForExistence(timeout: 10))
        // Reader shortcuts must never stack another presentation over this alert.
        app.typeKey("l", modifierFlags: .command)
        XCTAssertTrue(keep.isHittable)
        XCTAssertTrue(discard.isHittable)
        capture("Same-name replacement asks before discarding", in: app)
        tap(keep)
        waitUntil("The replacement prompt closes") { !keep.exists }
        XCTAssertEqual(position.label, "Page 1 of 1")
        tap(open)
        assertDraft(field, total: total)
        capture("Cancelled replacement preserved the draft", in: app)

        tap(close)
        tap(replace)
        tap(discard)
        waitUntil("The second synthetic PDF is active") {
            position.exists && position.label == "Page 1 of 2"
        }
        tap(open)

        waitUntil("The replacement tape is ready") {
            field.isHittable && total.exists && total.label == "—"
        }
        XCTAssertEqual(app.staticTexts["tape.delta"].label, "—")
        XCTAssertEqual(field.placeholderValue, "0.00")
        let fieldValue = field.value as? String
        XCTAssertTrue(fieldValue == nil || fieldValue == "" || fieldValue == field.placeholderValue)
        let undo = app.buttons["tape.undo"]
        XCTAssertTrue(undo.exists)
        XCTAssertFalse(undo.isEnabled)
        capture("Same-name replacement started with an empty tape", in: app)
    }

    func testDrawerResizeAndWidthChangesKeepPendingInputUsable() {
        continueAfterFailure = false
        let app = launchReader()
        let canvas = app.scrollViews["reader.scrollView"]
        let handle = element("reader.tape.handle", in: app)
        let field = app.textFields["tape.input"]
        let submit = app.buttons["tape.submit"]

        XCUIDevice.shared.orientation = .portrait
        waitUntil("The reader finishes rotating to portrait") {
            app.frame.height > app.frame.width
        }
        // The window can report portrait before the button finishes moving.
        let toggle = app.buttons["reader.tape"]
        waitUntil("The tape control has settled in the portrait header") {
            let frame = toggle.frame
            guard app.frame.contains(frame), frame.midY < app.frame.height / 4 else { return false }
            RunLoop.current.run(until: Date().addingTimeInterval(0.6))
            return toggle.frame == frame && toggle.isHittable
        }
        print("Portrait tape button", toggle.frame, "window", app.frame)
        tap(toggle)
        waitUntil("The portrait drawer handle is usable") { handle.isHittable && canvas.exists }

        let initialHeight = canvas.frame.height
        drag(handle, verticallyBy: -130)
        waitUntil("Dragging the drawer up reduces the visible PDF height") {
            canvas.frame.height < initialHeight - 20
        }
        let expandedHeight = canvas.frame.height
        XCTAssertEqual(initialHeight - expandedHeight, 130, accuracy: 20)
        capture("Portrait tape drawer expanded", in: app)

        drag(handle, verticallyBy: 130)
        waitUntil("Dragging the drawer down restores visible PDF height") {
            canvas.frame.height > expandedHeight + 20
        }
        XCTAssertEqual(canvas.frame.height, initialHeight, accuracy: 20)
        capture("Portrait tape drawer shortened", in: app)

        tap(field)
        field.typeText("4.75")
        XCTAssertEqual(field.value as? String, "4.75")
        XCUIDevice.shared.orientation = .landscapeLeft
        waitUntil("The landscape reader and tape are usable after rotation") {
            app.frame.width > app.frame.height && field.isHittable && submit.isHittable
                && canvas.frame.width > 521 && canvas.frame.height > 60
        }
        XCTAssertEqual(field.value as? String, "4.75")
        capture("Landscape tape after rotation with pending input", in: app)

        tap(app.buttons["gate.narrow"])
        waitUntil("The narrow reader keeps the canvas and entry controls usable") {
            let frame = canvas.frame
            return frame.width > 60 && frame.width <= 521 && frame.height > 60
                && field.isHittable && submit.isHittable
        }
        XCTAssertEqual(field.value as? String, "4.75")
        for item in [app.staticTexts["tape.total"], app.buttons["tape.stated"], app.staticTexts["tape.delta"]] {
            XCTAssertTrue(item.exists)
            XCTAssertTrue(app.frame.contains(item.frame))
            XCTAssertLessThanOrEqual(item.frame.maxY, field.frame.minY)
        }
        capture("Narrow reader with pending input", in: app)

        tap(app.buttons["gate.wide"])
        waitUntil("The wide reader restores the canvas and entry controls") {
            canvas.frame.width > 521 && canvas.frame.height > 60
                && field.isHittable && submit.isHittable
        }
        XCTAssertEqual(field.value as? String, "4.75")
        capture("Restored wide reader with pending input", in: app)
    }

    private func launchReader() -> XCUIApplication {
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-tape-gates"]
        app.launch()
        let position = element("reader.position", in: app)
        XCTAssertTrue(position.waitForExistence(timeout: 20))
        waitUntil("The first synthetic PDF is active") { position.label == "Page 1 of 1" }
        return app
    }

    private func assertDraft(_ field: XCUIElement, total: XCUIElement) {
        waitUntil("The pending amount and accumulated total are present") {
            field.exists && total.exists && field.value as? String == "3.25"
                && total.label == "12.00"
        }
    }

    private func element(_ identifier: String, in app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: identifier).firstMatch
    }

    private func tap(_ element: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
        waitUntil("The control can be tapped", file: file, line: line) {
            element.exists && element.isHittable
        }
        element.tap()
    }

    private func drag(_ handle: XCUIElement, verticallyBy points: CGFloat) {
        let start = handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        let finish = start.withOffset(CGVector(dx: 0, dy: points))
        start.press(forDuration: 0.1, thenDragTo: finish)
    }

    private func waitUntil(
        _ description: String,
        file: StaticString = #filePath,
        line: UInt = #line,
        _ condition: () -> Bool
    ) {
        let deadline = Date().addingTimeInterval(10)
        while !condition() {
            if Date() >= deadline {
                XCTFail(description, file: file, line: line)
                return
            }
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        }
    }

    private func capture(_ name: String, in app: XCUIApplication) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
