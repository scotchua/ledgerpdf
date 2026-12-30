import XCTest

final class TapeSourceUITests: XCTestCase {
    private let app = XCUIApplication()

    private func launch(_ arguments: [String]) {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        app.launchArguments = arguments
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15))
    }

    private func tap(_ id: String) {
        let button = app.buttons[id]
        XCTAssertTrue(button.waitForExistence(timeout: 8), id)
        button.tap()
    }

    private func capture(_ name: String) {
        let item = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        item.name = name
        item.lifetime = .keepAlways
        add(item)
    }

    private func select(_ amount: String, result: Int, context: String) {
        tap("reader.find.open")
        let query = app.textFields["reader.find.query"]
        XCTAssertTrue(query.waitForExistence(timeout: 8))
        if app.buttons["reader.find.clear"].exists {
            tap("reader.find.clear")
        } else {
            query.tap()
        }
        query.typeText(amount + "\n")
        XCTAssertEqual(query.value as? String, amount)
        let row = app.buttons["reader.find.result.\(result)"]
        XCTAssertTrue(row.waitForExistence(timeout: 10))
        XCTAssertTrue(row.label.contains(context), row.label)
        row.tap()
        tap("reader.find.tape")
        let preview = app.staticTexts["tape.source.amount"]
        XCTAssertTrue(preview.waitForExistence(timeout: 6))
        XCTAssertEqual(preview.label, amount)
        XCTAssertTrue(app.staticTexts["tape.source.snippet"].label.contains(context))
    }

    private func viewport(page: Int, marks: Int, zoom: Double? = nil) -> [Double] {
        let surface = app.scrollViews["reader.scrollView"]
        let deadline = Date().addingTimeInterval(8)
        var values: [Double] = []
        repeat {
            let text = surface.value as? String ?? ""
            values = text.split(separator: " ").compactMap { Double($0) }
            if values.count == 5, values[0] == Double(page), values[4] == Double(marks),
               zoom.map({ abs($0 - values[1]) < 0.002 }) ?? true { return values }
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        } while Date() < deadline
        XCTFail("Unexpected viewport \(values), page \(page), marks \(marks)")
        return Array(repeating: .nan, count: 5)
    }

    func testDuplicateSelectionAndBackAtFitWidth() { verifyReturn(zoom: 1) }
    func testDuplicateSelectionAndBackAtDoubleWidth() { verifyReturn(zoom: 2) }

    private func verifyReturn(zoom: Double) {
        launch(["--reader-source-fixture"] + (zoom == 2 ? ["--reader-source-double"] : []))
        select("750.00", result: 2, context: "Comparative")
        capture("Check the second occurrence")
        tap("tape.source.add")
        XCTAssertTrue(app.buttons["tape.source.0"].waitForExistence(timeout: 6))
        XCTAssertEqual(app.staticTexts["tape.total"].label, "750.00")
        let tools = app.buttons["Show reader tools"]
        if tools.exists { tools.tap() }
        tap("reader.next")
        tap("Hide reader tools")
        XCTAssertTrue(tools.waitForExistence(timeout: 4))
        let start = viewport(page: 1, marks: 0, zoom: zoom)
        tap("tape.source.0")
        let landing = viewport(page: 0, marks: 1)
        // Baseline of Comparative is y=464. Reported is a different 750.00 at y=516.
        XCTAssertTrue((455...485).contains(landing[3]), "Wrong duplicate \(landing)")
        capture("Linked source highlighted")
        let back = app.buttons["reader.back"]
        XCTAssertTrue(back.isHittable)
        XCTAssertGreaterThanOrEqual(back.frame.width, 44)
        XCTAssertGreaterThanOrEqual(back.frame.height, 44)
        back.tap()
        let restored = viewport(page: 1, marks: 0, zoom: zoom)
        for axis in 2...3 { XCTAssertEqual(restored[axis], start[axis], accuracy: 0.5) }
        XCTAssertEqual(app.staticTexts["tape.total"].label, "750.00")
        tap("tape.source.0")
        let beforeInspector: [Double]
        if zoom == 1 {
            tap("tape.close")
            beforeInspector = viewport(page: 0, marks: 0)
            XCTAssertTrue(app.staticTexts["reader.find.count"].label.contains("No selection"))
            tap("reader.find.reopen")
            XCTAssertTrue(app.buttons["reader.find.result.1"].waitForExistence(timeout: 5))
        } else {
            beforeInspector = viewport(page: 0, marks: 1)
            tap("reader.outline.open")
            XCTAssertTrue(app.buttons["reader.outline.close"].waitForExistence(timeout: 5))
        }
        let afterInspector = viewport(page: 0, marks: 0, zoom: beforeInspector[1])
        for axis in 2...3 {
            XCTAssertEqual(afterInspector[axis], beforeInspector[axis], accuracy: 0.5)
        }
    }

    func testLinkedTotalEditAndUndo() {
        launch(["--reader-source-fixture"])
        select("600.00", result: 1, context: "Sales")
        tap("tape.source.add")
        select("400.00", result: 2, context: "Cash")
        tap("tape.source.add")
        select("750.00", result: 1, context: "Reported")
        tap("tape.source.stated")
        XCTAssertTrue(app.buttons["tape.source.statedJump"].waitForExistence(timeout: 6))
        XCTAssertEqual(app.staticTexts["tape.total"].label, "1000.00")
        XCTAssertEqual(app.staticTexts["tape.delta"].label, "+250.00")
        capture("Linked lines and stated total")
        tap("tape.source.1")
        _ = viewport(page: 1, marks: 1)
        tap("tape.source.statedJump")
        _ = viewport(page: 0, marks: 1)
        tap("tape.edit.0")
        let field = app.textFields["tape.input"]
        XCTAssertEqual(field.value as? String, "600.00")
        tap("Change sign")
        tap("tape.submit")
        XCTAssertTrue(app.buttons["tape.source.0"].waitForNonExistence(timeout: 5))
        XCTAssertEqual(app.staticTexts["tape.total"].label, "-200.00")
        XCTAssertTrue(app.buttons["tape.source.1"].exists)
        tap("tape.undo")
        XCTAssertTrue(app.buttons["tape.source.0"].exists)
        XCTAssertEqual(app.staticTexts["tape.delta"].label, "+250.00")
    }

    func testLinkedDrawerAndPendingEntry() {
        launch(["--reader-source-fixture", "--reader-matrix", "--matrix-large"])
        select("750.00", result: 1, context: "Reported")
        tap("tape.source.stated")
        select("600.00", result: 1, context: "Sales")
        tap("tape.source.add")
        tap("matrix.375")
        let input = app.textFields["tape.input"]
        input.tap()
        input.typeText("4.2")
        let stated = app.buttons["tape.source.statedJump"]
        XCTAssertTrue(stated.isHittable)
        XCTAssertGreaterThanOrEqual(stated.frame.width, 44)
        XCTAssertGreaterThanOrEqual(stated.frame.height, 44)
        XCTAssertEqual(app.staticTexts["tape.delta"].label, "-150.00")
        XCTAssertEqual(app.staticTexts["tape.total"].label, "600.00")
        XCTAssertTrue(app.buttons["tape.stated"].label.contains("750.00"))
        let line = app.buttons["tape.source.0"]
        XCTAssertTrue(line.isEnabled && line.isHittable)
        XCTAssertGreaterThanOrEqual(line.frame.height, 44)
        XCTAssertGreaterThanOrEqual(line.frame.minY, stated.frame.maxY - 1)
        XCTAssertLessThanOrEqual(line.frame.maxY, input.frame.minY + 1)
        XCTAssertGreaterThan(app.scrollViews["reader.scrollView"].frame.height, 60)
        capture("Linked drawer with pending input")
        line.tap()
        XCTAssertEqual(input.value as? String, "4.2")
        stated.tap()
        XCTAssertEqual(input.value as? String, "4.2")
        XCTAssertEqual(app.staticTexts["tape.delta"].label, "-150.00")
        tap("matrix.1210")
        tap("reader.find.open")
        tap("reader.find.result.1")
        tap("reader.find.tape")
        let error = app.staticTexts["reader.find.error"]
        XCTAssertTrue(error.waitForExistence(timeout: 5))
        XCTAssertTrue(error.label.contains("pending"))
        tap("reader.find.close")
        tap("reader.tape")
        XCTAssertEqual(input.value as? String, "4.2")
        tap("matrix.375")
        tap("Clear entry")
        input.tap()
        input.typeText("1234567.89")
        tap("tape.submit")
        XCTAssertEqual(app.staticTexts["tape.total"].label, "1235167.89")
        XCTAssertEqual(app.staticTexts["tape.delta"].label, "+1234417.89")
        XCTAssertTrue(stated.isHittable)
        capture("Linked large variance at 375")
    }

    func testBalancedScratchTapeDoesNotClearSavedFinding() {
        launch(["--reader-footing-fixture"])
        tap("reader.tape")
        tap("tape.stated")
        let input = app.textFields["tape.input"]
        input.tap()
        input.typeText("200.00\n")
        input.tap()
        input.typeText("100.00\n")
        input.typeText("100.00\n")
        XCTAssertEqual(app.staticTexts["tape.delta"].label, "0.00")
        XCTAssertFalse(app.buttons["tape.source.0"].exists)
        tap("tape.close")
        tap("reader.footing.open")
        let finding = app.buttons["reader.footing.row.fx_1"]
        XCTAssertTrue(finding.waitForExistence(timeout: 10))
        XCTAssertTrue(finding.label.contains("$250.00"))
        XCTAssertFalse(app.staticTexts["reader.footing.clean"].exists)
        capture("Saved exception remains outstanding")
    }
}
