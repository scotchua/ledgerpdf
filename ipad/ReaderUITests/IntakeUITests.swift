import XCTest

final class IntakeUITests: XCTestCase {
    func testRefusedFilesPreserveTheCurrentStatementAndDraft() {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-tape-gates", "--reader-intake-gates"]
        app.launch()
        let tape = app.buttons["reader.tape"]
        let field = app.textFields["tape.input"]
        let position = app.descendants(matching: .any)["reader.position"]
        let message = app.descendants(matching: .any)["reader.message"]
        XCTAssertTrue(tape.waitForExistence(timeout: 20))
        tape.tap()
        field.tap()
        field.typeText("12.00")
        app.buttons["tape.submit"].tap()
        field.typeText("3.25")
        app.buttons["tape.close"].tap()

        for (action, refusal) in [
            ("failed", "could not be found"),
            ("Locked", "encrypted"),
            ("Oversize", "128 MiB"),
            ("Action", "unsupported document action")
        ] {
            app.buttons["gate." + action].tap()
            let expected = XCTNSPredicateExpectation(
                predicate: NSPredicate(format: "exists == true AND label CONTAINS %@", refusal),
                object: message)
            wait(for: [expected], timeout: 12)
            XCTAssertEqual(position.label, "Page 1 of 1")
            XCTAssertFalse(app.buttons["Discard and open"].exists)
            tape.tap()
            XCTAssertEqual(field.value as? String, "3.25")
            XCTAssertEqual(app.staticTexts["tape.total"].label, "12.00")
            app.buttons["tape.close"].tap()
        }
    }
}
