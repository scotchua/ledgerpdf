import UIKit
import XCTest

final class NoteUITests: XCTestCase {
    private func expectGone(_ element: XCUIElement) {
        let dismissal = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == false"), object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [dismissal], timeout: 5), .completed)
    }

    private func attach(_ name: String) {
        let item = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        item.name = name
        item.lifetime = .keepAlways
        add(item)
    }

    func testDraftCancelThenRotatedPannedUnicodeNoteCopy() throws {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .portrait
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = XCUIApplication()
        app.launchArguments = ["--reader-note-fixture"]
        app.launch()
        let position = app.staticTexts["reader.position"]
        XCTAssertTrue(position.waitForExistence(timeout: 15), app.debugDescription)
        XCTAssertEqual(position.label, "Page 1 of 3")

        app.buttons["reader.note.arm"].tap()
        let pageTarget = app.buttons["reader.note.pageTarget"]
        XCTAssertTrue(pageTarget.waitForExistence(timeout: 8), app.debugDescription)
        pageTarget.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        let firstEditor = app.textViews["reader.note.text"]
        XCTAssertTrue(firstEditor.waitForExistence(timeout: 8), app.debugDescription)
        firstEditor.tap()
        firstEditor.typeText("   ")
        XCTAssertFalse(app.buttons["reader.note.preview"].isEnabled,
                       "Whitespace alone is not a note draft")
        let cancel = app.buttons["reader.note.cancel"]
        // The software keyboard can appear after XCTest has already delivered
        // the text. iPadOS then moves the whole sheet, including this button.
        let keyboard = app.keyboards.firstMatch
        let raised = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            keyboard.exists && keyboard.frame.height > 160
        }, object: nil)
        // A hardware keyboard leaves just the accessory strip.
        _ = XCTWaiter.wait(for: [raised], timeout: 4)
        var previousFrame = CGRect.null
        let stable = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            let frame = cancel.frame
            defer { previousFrame = frame }
            return !frame.isEmpty && frame.equalTo(previousFrame) && cancel.isHittable
        }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [stable], timeout: 8), .completed)
        XCTAssertGreaterThanOrEqual(cancel.frame.height, 44)
        cancel.coordinate(withNormalizedOffset: CGVector(dx: 0.92, dy: 0.5)).tap()
        expectGone(app.textViews["reader.note.text"])

        app.buttons["reader.note.arm"].tap()
        let placeVisibleCenter = app.buttons["reader.note.placeVisibleCenter"]
        XCTAssertTrue(placeVisibleCenter.waitForExistence(timeout: 8))
        XCTAssertGreaterThanOrEqual(placeVisibleCenter.frame.height, 44)
        placeVisibleCenter.tap()
        XCTAssertTrue(app.staticTexts["reader.note.location"].waitForExistence(timeout: 8),
                      "VoiceOver and keyboard users need a real visible-point action")
        app.buttons["reader.note.cancel"].tap()

        app.buttons["reader.next"].tap()
        XCTAssertEqual(position.label, "Page 2 of 3")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("A"))
        XCUIDevice.shared.orientation = .landscapeLeft
        let scroll = app.scrollViews["reader.scrollView"]
        XCTAssertTrue(scroll.waitForExistence(timeout: 8))
        let layoutDeadline = Date().addingTimeInterval(12)
        while Date() < layoutDeadline &&
                !(app.frame.width > app.frame.height && scroll.frame.width > 900) {
            Thread.sleep(forTimeInterval: 0.2)
        }
        XCTAssertGreaterThan(app.frame.width, app.frame.height,
                             "Landscape must settle before zooming the page")
        let surface = app.otherElements["reader.pageSurface"]
        XCTAssertTrue(surface.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertLessThan(abs(surface.frame.height - scroll.frame.height), 3,
                          "The unzoomed rotated page should fit the visible canvas")
        app.buttons["reader.note.arm"].tap()
        XCTAssertTrue(pageTarget.waitForExistence(timeout: 8))
        XCTAssertLessThan(abs(pageTarget.frame.height - scroll.frame.height), 3,
                          "A fitted page should follow the smaller canvas when note controls appear")
        app.buttons["reader.note.cancelPlacement"].tap()
        expectGone(pageTarget)
        let beforeZoom = surface.frame
        scroll.pinch(withScale: 2.5, velocity: 1)
        let afterZoom = surface.frame
        XCTAssertGreaterThan(afterZoom.width, beforeZoom.width * 1.05,
                             "The canvas must respond to pinch zoom")
        let beforePanY = surface.frame.minY
        scroll.swipeUp()
        XCTAssertLessThan(surface.frame.minY, beforePanY - 8,
                          "The canvas must actually pan before note placement")
        app.buttons["reader.note.arm"].tap()
        XCTAssertTrue(pageTarget.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertGreaterThan(pageTarget.frame.width, beforeZoom.width * 1.05,
                             "Arming a note must keep the person's zoom")
        XCTAssertGreaterThan(pageTarget.frame.width, afterZoom.width * 0.95,
                             "Adding note controls must not shrink the zoomed page")
        let visible = pageTarget.frame.intersection(scroll.frame)
        XCTAssertFalse(visible.isNull || visible.isEmpty, "The rotated page must remain visible after pan")
        let chosen = CGPoint(x: visible.minX + visible.width * 0.70,
                             y: visible.minY + visible.height * 0.60)
        let point = pageTarget.coordinate(withNormalizedOffset: CGVector(
            dx: (chosen.x - pageTarget.frame.minX) / pageTarget.frame.width,
            dy: (chosen.y - pageTarget.frame.minY) / pageTarget.frame.height))
        point.tap()
        let notePage = app.staticTexts["reader.note.page"]
        XCTAssertTrue(notePage.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertTrue(notePage.label.contains("Physical page 2"))
        let location = app.staticTexts["reader.note.location"].label
        XCTAssertTrue(location.contains("PDF points"), location)
        let coordinates = location.components(separatedBy: CharacterSet.decimalDigits.inverted)
            .compactMap(Int.init)
        XCTAssertGreaterThanOrEqual(coordinates.count, 2, location)
        XCTAssertTrue((50...500).contains(coordinates[0]) && (100...700).contains(coordinates[1]))
        XCTAssertGreaterThan(abs(coordinates[0] - 275) + abs(coordinates[1] - 400), 30,
                             "The rotated, zoomed tap should not silently resolve to page center")
        attach("Rotated page note draft location")

        let editor = app.textViews["reader.note.text"]
        editor.tap()
        editor.typeText("café 📝\nSecond line")
        XCTAssertFalse(app.buttons["reader.note.save"].isEnabled,
                       "A note needs a current preview before it can be saved")
        let preview = app.buttons["reader.note.preview"]
        XCTAssertGreaterThanOrEqual(preview.frame.height, 44)
        app.buttons["reader.note.doneTyping"].tap()
        XCTAssertTrue(preview.isHittable)
        preview.coordinate(withNormalizedOffset: CGVector(dx: 0.08, dy: 0.5)).tap()
        XCTAssertTrue(app.images["reader.note.previewImage"].waitForExistence(timeout: 20),
                      app.debugDescription)
        XCTAssertTrue(app.buttons["reader.note.save"].isEnabled)
        editor.tap()
        editor.typeText("X")
        XCTAssertFalse(app.buttons["reader.note.save"].isEnabled,
                       "Changing previewed text must invalidate publication")
        editor.typeText(XCUIKeyboardKey.delete.rawValue)
        XCTAssertFalse(app.buttons["reader.note.save"].isEnabled,
                       "Reverting the text must still require a fresh preview")
        app.buttons["reader.note.doneTyping"].tap()
        app.buttons["reader.note.preview"].tap()
        XCTAssertTrue(app.images["reader.note.previewImage"].waitForExistence(timeout: 20))
        attach("Rotated page Unicode note preview")
        let save = app.buttons["reader.note.save"]
        XCTAssertTrue(save.isEnabled)
        XCTAssertGreaterThanOrEqual(save.frame.height, 44)
        app.scrollViews["reader.note.scroll"].swipeUp()
        XCTAssertTrue(save.isHittable)
        save.coordinate(withNormalizedOffset: CGVector(dx: 0.92, dy: 0.5)).tap()
        let message = app.staticTexts["reader.message"]
        XCTAssertTrue(message.waitForExistence(timeout: 20), app.debugDescription)
        XCTAssertTrue(message.label.contains("Note copy saved"), message.label)
        XCTAssertEqual(position.label, "Page 2 of 3", "Saving must leave the original reader open")
        expectGone(app.textViews["reader.note.text"])
    }

    func testProtectedDocumentRefusesNoteMode() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-note-protected-fixture"]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15))
        app.buttons["reader.note.arm"].tap()
        let message = app.staticTexts["reader.message"]
        XCTAssertTrue(message.waitForExistence(timeout: 10), app.debugDescription)
        XCTAssertFalse(app.buttons["reader.note.pageTarget"].exists)
        expectGone(app.textViews["reader.note.text"])
    }

    func testChangedOriginalRefusesSaveWithoutLosingDraft() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-note-source-change-fixture"]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15))
        app.buttons["reader.note.arm"].tap()
        let center = app.buttons["reader.note.placeVisibleCenter"]
        XCTAssertTrue(center.waitForExistence(timeout: 8))
        center.tap()
        let editor = app.textViews["reader.note.text"]
        XCTAssertTrue(editor.waitForExistence(timeout: 8))
        editor.tap()
        editor.typeText("Changed original check")
        app.buttons["reader.note.preview"].tap()
        XCTAssertTrue(app.images["reader.note.previewImage"].waitForExistence(timeout: 20))
        app.buttons["reader.note.save"].tap()
        let error = app.staticTexts["reader.note.error"]
        XCTAssertTrue(error.waitForExistence(timeout: 15), app.debugDescription)
        XCTAssertTrue(error.label.contains("original PDF changed"), error.label)
        XCTAssertTrue(editor.exists, "The draft should remain available after a refused save")
        let status = app.staticTexts["reader.message"]
        XCTAssertFalse(status.exists && status.label.contains("saved"))
    }
}
