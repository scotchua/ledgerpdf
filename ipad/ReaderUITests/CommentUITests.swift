import UIKit
import XCTest

final class CommentUITests: XCTestCase {
    private func launch(_ argument: String, orientation: UIDeviceOrientation) -> XCUIApplication {
        XCUIDevice.shared.orientation = orientation
        let app = XCUIApplication()
        app.launchArguments = [argument]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15),
                      app.debugDescription)
        return app
    }

    private func openComments(_ app: XCUIApplication) {
        let open = app.buttons["reader.comments.open"]
        XCTAssertTrue(open.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertGreaterThanOrEqual(open.frame.height, 44)
        open.tap()
        XCTAssertTrue(app.otherElements["reader.comments.panel"].waitForExistence(timeout: 12),
                      app.debugDescription)
    }

    private func awaitStatus(_ text: String, in app: XCUIApplication) -> XCUIElement {
        let status = app.staticTexts["reader.comments.status"]
        XCTAssertTrue(status.waitForExistence(timeout: 12), app.debugDescription)
        let deadline = Date().addingTimeInterval(12)
        while Date() < deadline && !status.label.contains(text) {
            Thread.sleep(forTimeInterval: 0.2)
        }
        XCTAssertTrue(status.label.contains(text), status.label)
        return status
    }

    private func row(_ id: String, in app: XCUIApplication) -> XCUIElement {
        let item = app.buttons["reader.comments.row.\(id)"]
        let list = app.otherElements["reader.comments.panel"].scrollViews.firstMatch
        for _ in 0..<8 {
            if item.isHittable { break }
            if list.exists { list.swipeUp() }
        }
        XCTAssertTrue(item.isHittable, app.debugDescription)
        return item
    }

    private func attachScreen(_ name: String) {
        // XCUIScreen captures the physical display. XCUIApplication's iPad
        // landscape screenshot can contain a spurious rotated black strip.
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    private func assertRestored(_ actual: CGRect, near expected: CGRect,
                                file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertLessThan(abs(actual.midX - expected.midX), 36, file: file, line: line)
        XCTAssertLessThan(abs(actual.midY - expected.midY), 36, file: file, line: line)
        XCTAssertLessThan(abs(actual.width - expected.width), 30, file: file, line: line)
        XCTAssertLessThan(abs(actual.height - expected.height), 30, file: file, line: line)
    }

    func testDuplicateSavedNotesRemainDistinctAndBackRestoresPan() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-comments-fixture", orientation: .portrait)
        let position = app.staticTexts["reader.position"]
        XCTAssertEqual(position.label, "Page 1 of 3")
        let scroll = app.scrollViews["reader.scrollView"]
        let surface = app.otherElements["reader.pageSurface"]
        XCTAssertTrue(scroll.exists && surface.exists)
        scroll.pinch(withScale: 2.2, velocity: 1)
        scroll.swipeUp()
        scroll.swipeLeft()
        let readingFrame = surface.frame

        openComments(app)
        _ = awaitStatus("7 saved comments", in: app)
        let first = row("0.0", in: app)
        let second = row("0.1", in: app)
        for row in [first, second] {
            XCTAssertTrue(row.label.contains("Review this amount"), row.label)
            XCTAssertTrue(row.label.contains("Pat"), row.label)
            XCTAssertTrue(row.label.contains("Physical page 1"), row.label)
            XCTAssertTrue(row.label.contains("同"), row.label)
        }
        attachScreen("Two separate identical saved notes")

        first.tap()
        let selected = app.descendants(matching: .any)["reader.comments.selected"]
        XCTAssertTrue(selected.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertEqual(selected.value as? String, "0:0")
        let firstFrame = selected.frame
        let firstSurface = surface.frame
        let firstLocalX = (firstFrame.midX - firstSurface.minX) / firstSurface.width
        XCTAssertEqual(position.label, "Page 1 of 3")
        app.buttons["reader.back"].tap()
        XCTAssertFalse(selected.exists, "Back must clear the selected annotation outline")
        assertRestored(surface.frame, near: readingFrame)

        openComments(app)
        let secondAgain = app.buttons["reader.comments.row.0.1"]
        XCTAssertTrue(secondAgain.waitForExistence(timeout: 8))
        secondAgain.tap()
        XCTAssertTrue(selected.waitForExistence(timeout: 8))
        XCTAssertEqual(selected.value as? String, "0:1")
        let secondFrame = selected.frame
        let secondSurface = surface.frame
        let secondLocalX = (secondFrame.midX - secondSurface.minX) / secondSurface.width
        XCTAssertGreaterThan(abs(secondLocalX - firstLocalX), 0.03,
                             "The two identical comments must project from different PDF rectangles")
        attachScreen("Second duplicate annotation selected")
        app.buttons["reader.back"].tap()
        XCTAssertFalse(selected.exists)
        assertRestored(surface.frame, near: readingFrame)
        openComments(app)
        _ = awaitStatus("7 saved comments", in: app)
        let repeatedOnNextPage = row("1.0", in: app)
        XCTAssertTrue(repeatedOnNextPage.label.contains("Review this amount"),
                      repeatedOnNextPage.label)
        XCTAssertTrue(repeatedOnNextPage.label.contains("Physical page 2"),
                      repeatedOnNextPage.label)
        XCTAssertTrue(repeatedOnNextPage.label.contains("同"), repeatedOnNextPage.label)
        app.buttons["reader.comments.close"].tap()
    }

    func testRotatedCroppedCommentAndUnicodeAuthor() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-comments-fixture", orientation: .landscapeLeft)
        let position = app.staticTexts["reader.position"]
        openComments(app)
        _ = awaitStatus("7 saved comments", in: app)
        let panel = app.otherElements["reader.comments.panel"]
        let canvas = app.otherElements["reader.canvas"]
        XCTAssertTrue(canvas.exists)
        XCTAssertGreaterThan(panel.frame.width, 500,
                             "Saved comments must remain readable in the landscape sheet")
        let unicode = row("1.1", in: app)
        XCTAssertTrue(unicode.label.contains("Physical page 2"), unicode.label)
        XCTAssertTrue(unicode.label.contains("Résumé 同 ₹"), unicode.label)
        XCTAssertTrue(unicode.label.contains("Zoë"), unicode.label)
        XCTAssertTrue(unicode.label.contains("[U+202E]"), unicode.label)
        let rotated = row("2.0", in: app)
        XCTAssertTrue(rotated.label.contains("Physical page 3"), rotated.label)
        XCTAssertTrue(rotated.label.contains("ROT"), rotated.label)
        attachScreen("Landscape saved comments and physical destinations")
        rotated.tap()
        XCTAssertEqual(position.label, "Page 3 of 3")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("ROT"))
        let selected = app.descendants(matching: .any)["reader.comments.selected"]
        XCTAssertTrue(selected.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertEqual(selected.value as? String, "2:0")
        XCTAssertTrue(selected.frame.intersects(canvas.frame),
                      "The selected rotated annotation must be in the visible canvas")
        attachScreen("Rotated cropped comment destination")
        app.buttons["reader.back"].tap()
        XCTAssertEqual(position.label, "Page 1 of 3")
        XCTAssertFalse(selected.exists)
        XCTAssertFalse(panel.exists)
    }

    func testNoSavedCommentsIsReadableAndDismissible() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-comments-empty-fixture", orientation: .portrait)
        openComments(app)
        let panel = app.otherElements["reader.comments.panel"]
        _ = awaitStatus("0 saved comments", in: app)
        XCTAssertTrue(app.descendants(matching: .any)["reader.comments.empty"].exists,
                      "The empty browser should explain there are no readable saved comments")
        XCTAssertEqual(app.buttons.matching(NSPredicate(format:
            "identifier BEGINSWITH %@", "reader.comments.row.")).count, 0)
        attachScreen("Empty saved comments browser")
        let close = app.buttons["reader.comments.close"]
        XCTAssertGreaterThanOrEqual(close.frame.height, 44)
        close.tap()
        XCTAssertTrue(panel.waitForNonExistence(timeout: 5))
        XCTAssertFalse(panel.exists)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 2")
    }

    func testNativeWriterSavedNoteIsReadableFromItsNewCopy() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-comments-note-fixture", orientation: .portrait)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 1")
        openComments(app)
        _ = awaitStatus("1 saved comment", in: app)
        let note = row("0.0", in: app)
        XCTAssertTrue(note.label.contains("Saved native note 同"), note.label)
        XCTAssertTrue(note.label.contains("Physical page 1"), note.label)
        attachScreen("Native note copy read in saved comments")
        note.tap()
        let selected = app.descendants(matching: .any)["reader.comments.selected"]
        XCTAssertTrue(selected.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertEqual(selected.value as? String, "0:0")
        app.buttons["reader.back"].tap()
        XCTAssertFalse(selected.exists)
    }
}
