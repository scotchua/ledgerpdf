import XCTest

/// Seed the isolated simulator with make_tape_statement.swift as Statement.pdf.
final class TapeUITests: XCTestCase {
    func testContinuousEntryAndWidthBoundary() {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-tape-gates"]
        app.launch()
        XCTAssertTrue(app.buttons["reader.tape"].waitForExistence(timeout: 20))
        app.buttons["reader.tape"].tap()
        let canvas = app.scrollViews["reader.scrollView"]
        let field = app.textFields["tape.input"]
        let add = app.buttons["tape.submit"]
        let delta = app.staticTexts["tape.delta"]
        app.buttons["tape.stated"].tap()
        field.typeText("11")
        add.tap()
        field.tap()
        for _ in 1...10 {
            field.typeText("1")
            add.tap()
        }
        XCTAssertEqual(delta.label, "-1.00")
        XCTAssertTrue(app.staticTexts["Calculated below stated"].exists)
        app.buttons["gate.narrow"].tap()
        XCTAssertTrue(app.staticTexts["Below"].waitForExistence(timeout: 5))
        XCTAssertEqual(delta.label, "-1.00")
        XCTAssertTrue(app.buttons["tape.stated"].isHittable)
        for (status, amount) in [("Balanced", "0.00"), ("Above", "+1.00")] {
            field.typeText("1")
            add.tap()
            XCTAssertTrue(app.staticTexts[status].exists)
            XCTAssertEqual(delta.label, amount)
        }
        app.buttons["tape.undo"].tap()
        app.buttons["tape.undo"].tap()
        XCTAssertEqual(delta.label, "-1.00")
        app.buttons["gate.wide"].tap()
        app.buttons["tape.done"].tap()
        // The simulator starts fingers ~14 pt apart. A 2x synthesis ended at
        // 28 pt without activating the recognizer. Use a larger physical span.
        XCTAssertTrue(app.keyboards.firstMatch.waitForNonExistence(timeout: 5))
        print("Before pinch", canvas.frame, canvas.value as Any)
        canvas.pinch(withScale: 6, velocity: 3)
        let before = Double(canvas.value as? String ?? "") ?? 0
        print("After pinch", canvas.frame, before)
        XCTAssertGreaterThan(before, 1.2)
        app.buttons["gate.899"].tap()
        XCTAssertLessThanOrEqual(canvas.frame.maxY, field.frame.minY)
        XCTAssertTrue(app.descendants(matching: .any)["reader.tape.handle"].exists)
        app.buttons["gate.900"].tap()
        XCTAssertLessThanOrEqual(canvas.frame.maxX, field.frame.minX)
        XCTAssertFalse(app.descendants(matching: .any)["reader.tape.handle"].exists)
        app.buttons["gate.wide"].tap()
        XCTAssertEqual(Double(canvas.value as? String ?? "") ?? 0, before, accuracy: 0.05)
        XCTAssertEqual(delta.label, "-1.00")
    }

    func testReconcile() {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-tape-fixture"]
        app.launch()
        let open = app.buttons["reader.tape"]
        XCTAssertTrue(open.waitForExistence(timeout: 20))
        open.tap()
        let field = app.textFields["tape.input"]
        let submit = app.buttons["tape.submit"]
        let delta = app.staticTexts["tape.delta"]
        func capture(_ title: String) {
            let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
            attachment.name = title
            attachment.lifetime = .keepAlways
            add(attachment)
        }
        func enter(_ amount: String) {
            field.tap()
            field.typeText(amount)
            XCTAssertTrue(submit.isHittable)
            if amount == "250" { capture("Keyboard entry") }
            submit.tap()
        }
        app.buttons["tape.stated"].tap()
        enter("250")
        enter("125.50")
        enter("125.50")
        XCTAssertEqual(delta.label, "+1.00")
        app.buttons["tape.close"].tap()
        open.tap()
        XCTAssertEqual(delta.label, "+1.00")
        capture("Wide discrepancy")
        app.buttons["tape.edit.1"].tap()
        field.coordinate(withNormalizedOffset: CGVector(dx: 0.97, dy: 0.5)).tap()
        field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 6) + "124.50")
        submit.tap()
        XCTAssertEqual(delta.label, "0.00")
        XCTAssertTrue(app.staticTexts["Balanced"].exists)
        capture("Wide balanced")
        app.buttons["tape.undo"].tap()
        XCUIDevice.shared.orientation = .portrait
        let handle = app.descendants(matching: .any)["reader.tape.handle"]
        XCTAssertTrue(handle.waitForExistence(timeout: 8))
        let settled = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            app.frame.height > app.frame.width && handle.isHittable &&
                app.scrollViews["reader.scrollView"].frame.maxY <= field.frame.minY
        }, object: app)
        wait(for: [settled], timeout: 8)
        XCTAssertEqual(delta.label, "+1.00")
        XCTAssertGreaterThan(app.scrollViews["reader.scrollView"].frame.height, 100)
        capture("Drawer discrepancy")
    }
}
