import UIKit
import XCTest

final class HighlightUITests: XCTestCase {
    private func attach(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    private func launch(_ orientation: UIDeviceOrientation = .portrait) -> XCUIApplication {
        XCUIDevice.shared.orientation = orientation
        let app = XCUIApplication()
        app.launchArguments = ["--reader-highlight-fixture"]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15),
                      app.debugDescription)
        return app
    }

    private func find(_ phrase: String, resultIndex: Int, in app: XCUIApplication) {
        app.buttons["reader.find.open"].tap()
        let query = app.textFields["reader.find.query"]
        XCTAssertTrue(query.waitForExistence(timeout: 8), app.debugDescription)
        query.tap()
        query.typeText(phrase + "\n")
        XCTAssertTrue(app.buttons["reader.find.result.\(resultIndex)"].waitForExistence(timeout: 15),
                      app.debugDescription)
    }

    private func replaceFilename(_ filename: String, in app: XCUIApplication) {
        let field = app.textFields["reader.highlight.filename"]
        XCTAssertTrue(field.waitForExistence(timeout: 10), app.debugDescription)
        // The iPad simulator exposes neither Command-A nor Select All in this
        // field. Move the caret to the end with the physical End key, clear
        // in a separate event, and confirm it is empty before typing.
        let old = field.value as? String ?? ""
        XCTAssertFalse(old.isEmpty)
        field.tap()
        field.typeText(XCUIKeyboardKey.end.rawValue)
        field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue,
                              count: old.utf16.count + 2))
        let cleared = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "value == %@ OR value == %@", "", "New PDF filename"),
            object: field)
        XCTAssertEqual(XCTWaiter.wait(for: [cleared], timeout: 8), .completed,
                       "Filename did not clear: \(field.value ?? "nil")")
        field.typeText(filename)
        let updated = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "value == %@", filename), object: field)
        XCTAssertEqual(XCTWaiter.wait(for: [updated], timeout: 8), .completed,
                       "Filename entry did not persist: \(field.value ?? "nil")")
    }

    func testCancelKeepsOriginalAndDoesNotPublish() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch()
        find("8,175.00", resultIndex: 2, in: app)
        let result = app.buttons["reader.find.result.2"]
        XCTAssertTrue(result.label.contains("Beta") && !result.label.contains("Alpha"), result.label)
        result.tap()
        let highlight = app.buttons["reader.find.highlight"]
        XCTAssertTrue(highlight.isEnabled)
        XCTAssertGreaterThanOrEqual(highlight.frame.height, 44)
        highlight.tap()
        XCTAssertTrue(app.textFields["reader.highlight.filename"].waitForExistence(timeout: 12),
                      app.debugDescription)
        attach("Highlighted-copy draft before cancel")
        let cancel = app.buttons["reader.highlight.cancel"]
        XCTAssertGreaterThanOrEqual(cancel.frame.height, 44)
        cancel.tap()
        XCTAssertFalse(app.textFields["reader.highlight.filename"].exists)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 10")
        let message = app.staticTexts["reader.message"]
        XCTAssertFalse(message.exists && message.label.contains("saved"))
    }

    func testSelectedSecondDuplicateProducesSeparateCopy() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch()
        find("8,175.00", resultIndex: 2, in: app)
        let second = app.buttons["reader.find.result.2"]
        XCTAssertTrue(second.label.contains("Beta") && !second.label.contains("Alpha"))
        second.tap()
        app.buttons["reader.find.highlight"].tap()
        let preview = app.images["reader.highlight.preview"]
        XCTAssertTrue(preview.waitForExistence(timeout: 20), app.debugDescription)
        attach("Second duplicate highlighted-copy preview")
        replaceFilename("ledgerpdf-highlight-beta.pdf", in: app)
        let save = app.buttons["reader.highlight.save"]
        XCTAssertTrue(save.isEnabled)
        XCTAssertGreaterThanOrEqual(save.frame.height, 44)
        save.tap()
        let message = app.staticTexts["reader.message"]
        XCTAssertTrue(message.waitForExistence(timeout: 20), app.debugDescription)
        XCTAssertTrue(message.label.contains("ledgerpdf-highlight-beta.pdf"), message.label)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 10")
        XCTAssertFalse(app.textFields["reader.highlight.filename"].exists)
    }

    func testRotatedDestinationAndExistingOutputRefusal() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch(.landscapeLeft)
        find("Counter 8,175.00", resultIndex: 1, in: app)
        let rotated = app.buttons["reader.find.result.1"]
        XCTAssertTrue(rotated.waitForExistence(timeout: 10))
        XCTAssertTrue(rotated.label.contains("Physical page 3") &&
                      rotated.label.contains("Counter 8,175.00"), rotated.label)
        rotated.tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 3 of 10")
        app.buttons["reader.find.highlight"].tap()
        XCTAssertTrue(app.images["reader.highlight.preview"].waitForExistence(timeout: 20),
                      app.debugDescription)
        attach("Rotated horizontal highlighted-copy preview")
        app.buttons["reader.highlight.save"].tap()
        let message = app.staticTexts["reader.message"]
        XCTAssertTrue(message.waitForExistence(timeout: 20), app.debugDescription)
        XCTAssertTrue(message.label.contains("Highlighted copy.pdf"), message.label)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 3 of 10")

        app.buttons["reader.find.highlight"].tap()
        XCTAssertTrue(app.images["reader.highlight.preview"].waitForExistence(timeout: 20))
        XCTAssertEqual(app.textFields["reader.highlight.filename"].value as? String,
                       "Highlighted copy.pdf")
        app.buttons["reader.highlight.save"].tap()
        let error = app.staticTexts["reader.highlight.error"]
        XCTAssertTrue(error.waitForExistence(timeout: 15), app.debugDescription)
        XCTAssertTrue(error.label.localizedCaseInsensitiveContains("already has that name") ||
                      error.label.localizedCaseInsensitiveContains("exists"), error.label)
        XCTAssertTrue(app.textFields["reader.highlight.filename"].exists,
                      "A refused overwrite must preserve the draft and original reader")
        app.buttons["reader.highlight.cancel"].tap()
    }
}
