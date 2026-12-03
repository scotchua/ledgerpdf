import UIKit
import XCTest

final class InkUITests: XCTestCase {
    private func launch(_ argument: String) -> XCUIApplication {
        XCUIDevice.shared.orientation = .portrait
        let app = XCUIApplication()
        app.launchArguments = [argument]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15),
                      app.debugDescription)
        return app
    }

    private func openInk(_ app: XCUIApplication) -> XCUIElement {
        let open = app.buttons["reader.ink.open"]
        XCTAssertTrue(open.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertGreaterThanOrEqual(open.frame.height, 44)
        open.tap()
        let panel = app.descendants(matching: .any)["reader.ink.panel"]
        XCTAssertTrue(panel.waitForExistence(timeout: 10), app.debugDescription)
        return panel
    }

    private func draw(_ surface: XCUIElement, from start: CGVector, to end: CGVector) {
        let source = surface.coordinate(withNormalizedOffset: start)
        let target = surface.coordinate(withNormalizedOffset: end)
        source.press(forDuration: 0.08, thenDragTo: target)
    }

    private func waitForDrawing(_ app: XCUIApplication) {
        let center = app.buttons["reader.ink.centerStroke"]
        XCTAssertTrue(center.waitForExistence(timeout: 10))
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"),
                                              object: center)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 15), .completed,
                       "The source eligibility check did not enable drawing")
    }

    private func attach(_ title: String) {
        let item = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        item.name = title
        item.lifetime = .keepAlways
        add(item)
    }

    private func assertCount(_ expected: Int, in app: XCUIApplication) {
        let count = app.staticTexts["reader.ink.count"]
        XCTAssertTrue(count.waitForExistence(timeout: 8), app.debugDescription)
        let feedback = app.staticTexts["reader.ink.feedback"]
        let surface = app.otherElements["reader.ink.surface"]
        if !count.label.hasPrefix("\(expected) of 24 strokes") {
            attach("Ink count mismatch, expected \(expected)")
        }
        XCTAssertTrue(count.label.hasPrefix("\(expected) of 24 strokes"),
                      "\(count.label); feedback=\(feedback.exists ? feedback.label : "none"); surface=\(surface.value ?? "none")")
    }

    private func assertDismissed(_ panel: XCUIElement, in app: XCUIApplication,
                                 at expectedPosition: String, afterCancel: Bool = true) {
        let dismissed = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == false"), object: panel)
        XCTAssertEqual(XCTWaiter.wait(for: [dismissed], timeout: 10), .completed,
                       "The ink panel did not dismiss")
        XCTAssertEqual(app.staticTexts["reader.position"].label, expectedPosition,
                       "The original reader did not return to its prior page")
        if afterCancel {
            let message = app.staticTexts["reader.message"]
            XCTAssertFalse(message.exists && message.label.localizedCaseInsensitiveContains("saved"),
                           "Cancel must not report a saved copy")
        }
    }

    func testCancelUndoClearThenSaveRotatedCopy() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-ink-fixture")
        let position = app.staticTexts["reader.position"]
        XCTAssertEqual(position.label, "Page 1 of 3")

        let firstPanel = openInk(app)
        let surface = app.otherElements["reader.ink.surface"]
        XCTAssertTrue(surface.waitForExistence(timeout: 10), app.debugDescription)
        waitForDrawing(app)
        XCTAssertFalse(app.buttons["reader.ink.save"].isEnabled)
        draw(surface, from: CGVector(dx: 0.20, dy: 0.26),
             to: CGVector(dx: 0.68, dy: 0.42))
        assertCount(1, in: app)
        let cancel = app.buttons["reader.ink.cancel"]
        XCTAssertGreaterThanOrEqual(cancel.frame.height, 44)
        cancel.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5)).tap()
        assertDismissed(firstPanel, in: app, at: "Page 1 of 3")

        app.buttons["reader.next"].tap()
        XCTAssertEqual(position.label, "Page 2 of 3")
        let panel = openInk(app)
        XCTAssertTrue(app.staticTexts["reader.ink.page"].label.contains("Physical page 2"))
        XCTAssertTrue(surface.waitForExistence(timeout: 10))
        waitForDrawing(app)
        XCTAssertGreaterThan(surface.frame.width, 200)
        let first = (CGVector(dx: 0.17, dy: 0.28), CGVector(dx: 0.68, dy: 0.43))
        let second = (CGVector(dx: 0.72, dy: 0.62), CGVector(dx: 0.32, dy: 0.78))
        draw(surface, from: first.0, to: first.1)
        assertCount(1, in: app)
        attach("Rotated ink after first drag")
        draw(surface, from: second.0, to: second.1)
        attach("Rotated ink after second drag")
        assertCount(2, in: app)
        let undo = app.buttons["reader.ink.undo"]
        let clear = app.buttons["reader.ink.clear"]
        XCTAssertGreaterThanOrEqual(undo.frame.height, 44)
        XCTAssertGreaterThanOrEqual(clear.frame.height, 44)
        undo.tap()
        assertCount(1, in: app)
        clear.tap()
        assertCount(0, in: app)
        XCTAssertFalse(app.buttons["reader.ink.preview"].isEnabled)
        XCTAssertFalse(app.buttons["reader.ink.save"].isEnabled)

        // Reopening after Clear also proves the discarded sheet has not
        // retained the earlier strokes. The fitted canvas starts in view.
        cancel.tap()
        assertDismissed(panel, in: app, at: "Page 2 of 3")
        _ = openInk(app)
        waitForDrawing(app)
        assertCount(0, in: app)
        draw(surface, from: first.0, to: first.1)
        assertCount(1, in: app)
        draw(surface, from: second.0, to: second.1)
        assertCount(2, in: app)
        let preview = app.buttons["reader.ink.preview"]
        XCTAssertGreaterThanOrEqual(preview.frame.height, 44)
        XCTAssertFalse(app.buttons["reader.ink.save"].isEnabled)
        preview.tap()
        let image = app.images["reader.ink.previewImage"]
        XCTAssertTrue(image.waitForExistence(timeout: 20), app.debugDescription)
        XCTAssertTrue(app.buttons["reader.ink.save"].isEnabled)
        attach("Rotated page actual PDF ink preview")

        // A new accessible centered stroke after preview invalidates the
        // snapshot. Undoing it also requires a fresh preview.
        app.buttons["reader.ink.centerStroke"].tap()
        assertCount(3, in: app)
        XCTAssertFalse(app.buttons["reader.ink.save"].isEnabled)
        undo.tap()
        assertCount(2, in: app)
        XCTAssertFalse(app.buttons["reader.ink.save"].isEnabled)
        preview.tap()
        XCTAssertTrue(image.waitForExistence(timeout: 20))
        XCTAssertTrue(app.buttons["reader.ink.save"].isEnabled)
        let filename = app.textFields["reader.ink.filename"]
        let outputName = "ink-ui-rotated-\(UUID().uuidString.prefix(8)).pdf"
        let old = filename.value as? String ?? ""
        filename.tap()
        filename.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue,
                                 count: old.utf16.count + 3) + outputName)
        XCTAssertEqual(filename.value as? String, outputName)
        let save = app.buttons["reader.ink.save"]
        XCTAssertGreaterThanOrEqual(save.frame.height, 44)
        save.tap()
        let message = app.staticTexts["reader.message"]
        XCTAssertTrue(message.waitForExistence(timeout: 20), app.debugDescription)
        XCTAssertTrue(message.label.contains(outputName), message.label)
        print("INK_UI_OUTPUT=\(outputName)")
        assertDismissed(panel, in: app, at: "Page 2 of 3", afterCancel: false)
    }

    func testProtectedPDFRefusesDrawingAndAccessibilityCenterCanBeCancelled() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-ink-protected-fixture")
        let panel = openInk(app)
        let error = app.staticTexts["reader.ink.error"]
        XCTAssertTrue(error.waitForExistence(timeout: 15), app.debugDescription)
        XCTAssertFalse(app.buttons["reader.ink.centerStroke"].isEnabled)
        XCTAssertFalse(app.buttons["reader.ink.preview"].isEnabled)
        XCTAssertFalse(app.buttons["reader.ink.save"].isEnabled)
        let position = app.staticTexts["reader.position"].label
        app.buttons["reader.ink.cancel"].tap()
        assertDismissed(panel, in: app, at: position)
    }

    func testAccessibleCenteredMarkPreviewAndCancel() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-ink-fixture")
        let panel = openInk(app)
        let centered = app.buttons["reader.ink.centerStroke"]
        XCTAssertTrue(centered.waitForExistence(timeout: 10))
        XCTAssertGreaterThanOrEqual(centered.frame.height, 44)
        centered.tap()
        assertCount(1, in: app)
        app.buttons["reader.ink.preview"].tap()
        XCTAssertTrue(app.images["reader.ink.previewImage"].waitForExistence(timeout: 20))
        XCTAssertTrue(app.buttons["reader.ink.save"].isEnabled)
        attach("Accessible centered blue mark in actual PDF preview")
        app.buttons["reader.ink.cancel"].tap()
        assertDismissed(panel, in: app, at: "Page 1 of 3")
    }
}
