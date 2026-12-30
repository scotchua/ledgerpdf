import XCTest

/// A fresh reader for each appearance and type size. The debug controls
/// constrain the live view and seed two amounts through CalculatorTape.
final class ReaderLayoutUITests: XCTestCase {
    func testLightDefault() { exercise(dark: false, large: false) }
    func testLightLarge() { exercise(dark: false, large: true) }
    func testDarkDefault() { exercise(dark: true, large: false) }
    func testDarkLarge() { exercise(dark: true, large: true) }

    private func exercise(dark: Bool, large: Bool) {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-tape-gates", "--reader-matrix"]
        if dark { app.launchArguments.append("--matrix-dark") }
        if large { app.launchArguments.append("--matrix-large") }
        app.launch()
        XCTAssertTrue(app.buttons["reader.tape"].waitForExistence(timeout: 20))
        XCTAssertGreaterThanOrEqual(app.frame.width, 1210,
            "Layout acceptance requires a landscape simulator at least 1210 points wide.")
        let field = app.textFields["tape.input"]
        let submit = app.buttons["tape.submit"]
        let done = app.buttons["tape.done"]
        let total = app.staticTexts["tape.total"]
        let delta = app.staticTexts["tape.delta"]
        let stated = app.buttons["tape.stated"]
        let problem = app.staticTexts["tape.problem"]
        let canvas = app.scrollViews["reader.scrollView"]
        let keyboard = app.keyboards.firstMatch
        func dismiss() {
            XCTAssertTrue(done.isHittable)
            done.tap()
            XCTAssertTrue(keyboard.waitForNonExistence(timeout: 5))
        }
        func check(_ width: Int, _ open: Bool) {
            XCTAssertTrue(stated.label.contains("250.00"), stated.label)
            XCTAssertEqual(keyboard.exists, open)
            if open { XCTAssertGreaterThan(keyboard.frame.height, 100) }
            let page = canvas.frame
            XCTAssertGreaterThan(page.height, 60)
            let entry = field.frame
            XCTAssertTrue(submit.isHittable)
            XCTAssertTrue(field.isHittable)
            if width < 900 {
                XCTAssertEqual(page.width, CGFloat(width), accuracy: 1)
                XCTAssertLessThanOrEqual(page.maxY, total.frame.minY)
            } else {
                XCTAssertLessThanOrEqual(page.maxX, entry.minX)
                XCTAssertEqual(page.width, max(CGFloat(width) - 420, CGFloat(width) * 0.61), accuracy: 1)
            }
            for control in [stated, app.buttons["tape.close"], app.buttons["tape.undo"], submit] {
                XCTAssertGreaterThanOrEqual(control.frame.width, 44)
                XCTAssertGreaterThanOrEqual(control.frame.height, 44)
            }
            let top = open ? keyboard.frame.minY : app.frame.maxY
            for item in [field, total, stated, delta, submit] {
                XCTAssertTrue(app.frame.contains(item.frame))
                XCTAssertLessThanOrEqual(item.frame.maxY, top + 1)
            }
            XCTAssertFalse(entry.intersects(submit.frame))
            XCTAssertFalse(total.frame.intersects(delta.frame))
        }
        if large && !dark {
            // XCTest labels can retain all digits even when SwiftUI visually
            // truncates a number. Keep both keyboard states for visual review.
            for width in [375, 900] {
                app.buttons["matrix.\(width)"].tap()
                for (entry, expected) in [("249.00", "+124.50"), ("1234567.89", "+1234443.39")] {
                    app.buttons["matrix.seed"].tap()
                    field.tap()
                    field.typeText(entry)
                    submit.tap()
                    for open in [true, false] {
                        if !open { dismiss() }
                        // A tall drawer can expand when the keyboard closes.
                        // Identify the comparison layout independently of its status.
                        let compact = app.staticTexts["Total"].exists
                        XCTAssertNotEqual(compact, app.staticTexts["Calculated"].exists)
                        let title = width == 375 && compact ? "Above" : "Calculated exceeds stated"
                        let status = app.staticTexts[title]
                        XCTAssertTrue(status.waitForExistence(timeout: 5))
                        XCTAssertEqual(delta.label, expected)
                        XCTAssertFalse(status.frame.intersects(delta.frame))
                        XCTAssertLessThan(delta.frame.height, 36, "The signed amount must fit on a single line")
                        check(width, open)
                        let shot = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
                        let state = open ? "open" : "closed"
                        shot.name = "Positive-\(width)-\(state)-\(expected.replacingOccurrences(of: ".", with: "_"))"
                        shot.lifetime = .keepAlways
                        add(shot)
                    }
                }
            }
        }
        for width in [375, 520, 834, 899, 900, 1210] {
            app.buttons["matrix.\(width)"].tap()
            for invalid in [true, false] {
                for open in [true, false] {
                    let name = "\(width)pt • \(open ? "keyboard" : "closed") • \(invalid ? "invalid" : "valid")"
                    XCTContext.runActivity(named: name) { activity in
                        app.buttons["matrix.seed"].tap()
                        XCTAssertEqual(total.label, "125.50")
                        XCTAssertEqual(delta.label, "-124.50")
                        field.tap()
                        field.typeText(invalid ? "1.005" : "124.50")
                        XCTAssertTrue(keyboard.waitForExistence(timeout: 5))
                        let deadline = Date().addingTimeInterval(6)
                        while keyboard.frame.height <= 100 && Date() < deadline {
                            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
                        }
                        XCTAssertGreaterThan(keyboard.frame.height, 100)
                        if !open { dismiss() }
                        check(width, open)
                        submit.tap()
                        if !open && done.exists { dismiss() }
                        check(width, open)
                        XCTAssertEqual(total.label, invalid ? "125.50" : "250.00")
                        XCTAssertEqual(delta.label, invalid ? "-124.50" : "0.00")
                        XCTAssertEqual(problem.exists, invalid)
                        if invalid {
                            XCTAssertEqual(field.value as? String, "1.005")
                            XCTAssertLessThanOrEqual(problem.frame.maxY, field.frame.minY)
                            XCTAssertTrue(app.frame.contains(problem.frame))
                        }
                        if invalid {
                            let line = app.buttons["tape.edit.0"]
                            XCTAssertTrue(line.exists)
                            XCTAssertGreaterThanOrEqual(line.frame.height, 44)
                            XCTAssertGreaterThanOrEqual(line.frame.minY, total.frame.maxY - 1)
                            XCTAssertLessThanOrEqual(line.frame.maxY, problem.frame.minY + 1)
                        }
                        if open && invalid {
                            let shot = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
                            shot.name = name
                            shot.lifetime = .keepAlways
                            activity.add(shot)
                        }
                        if open { dismiss() }
                        XCTAssertEqual(problem.exists, invalid)
                        XCTAssertEqual(delta.label, invalid ? "-124.50" : "0.00")
                    }
                }
            }
        }
    }
}
