import XCTest

final class DraftHeaderUITests: XCTestCase {
    func testSavedDraftWithBackAndLargeTextSurvivesEveryWidth() {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-source-fixture", "--reader-matrix", "--matrix-large", "--reader-draft-gates"]
        app.launch()

        func tap(_ id: String) {
            let button = app.buttons[id]
            XCTAssertTrue(button.waitForExistence(timeout: 14), id)
            XCTAssertTrue(button.wait(for: \.isEnabled, toEqual: true, timeout: 8), id)
            button.tap()
        }
        tap("reader.find.open")
        let field = app.textFields["reader.find.query"]
        XCTAssertTrue(field.waitForExistence(timeout: 8))
        field.tap()
        field.typeText("750.00\n")
        tap("reader.find.result.2")
        tap("reader.find.tape")
        tap("tape.source.add")
        tap("tape.drafts")
        tap("draft.save")
        XCTAssertTrue(app.buttons["draft.resume.0"].waitForExistence(timeout: 10))
        tap("draft.close")
        tap("Show reader tools")
        tap("reader.next")
        tap("Hide reader tools")
        tap("tape.source.0")
        XCTAssertTrue(app.buttons["reader.back"].waitForExistence(timeout: 8))

        for width in [375, 520, 834, 899, 900, 1210] {
            tap("matrix.\(width)")
            let canvas = app.scrollViews["reader.scrollView"]
            let filename = app.staticTexts["reader.filename"]
            let position = app.staticTexts["reader.position"]
            let controls = ["reader.back", "reader.tape", "tape.drafts", "Show reader tools"].map { app.buttons[$0] }
            let left = canvas.frame.minX
            let right = left + CGFloat(width)
            XCTAssertEqual(app.buttons["tape.drafts"].value as? String, "Saved drafts available")
            XCTAssertEqual(app.staticTexts["tape.total"].label, "750.00")
            XCTAssertGreaterThan(filename.frame.width, 62)
            XCTAssertGreaterThan(position.frame.width, 85)
            var frames: [CGRect] = []
            for element in [filename, position] + controls {
                let frame = element.frame
                XCTAssertTrue(element.isHittable, element.label)
                XCTAssertGreaterThanOrEqual(frame.minX, left - 1)
                XCTAssertLessThanOrEqual(frame.maxX, right + 1)
                if element.elementType == .button {
                    XCTAssertGreaterThanOrEqual(frame.width, 44)
                    XCTAssertGreaterThanOrEqual(frame.height, 44)
                }
                XCTAssertFalse(frames.contains { $0.intersects(frame.insetBy(dx: 1, dy: 1)) }, element.label)
                frames.append(frame)
            }
            if width == 375 || width == 834 {
                let item = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
                item.name = "Saved draft and source Back at \(width) points"
                item.lifetime = .keepAlways
                add(item)
            }
        }
        tap("reader.back")
        tap("tape.drafts")
        tap("draft.discard.0")
        tap("draft.confirm.discard")
        XCTAssertTrue(app.staticTexts["draft.empty"].waitForExistence(timeout: 8))
    }
}
