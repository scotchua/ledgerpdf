import XCTest

final class DraftUITests: XCTestCase {
    private let app = XCUIApplication()

    override func setUpWithError() throws {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
    }

    func testExplicitSaveAndResumeAcrossRelaunchKeepsPendingInputAndUndo() {
        launch()
        tap("reader.tape")
        enter("5.00")
        openDrafts()
        XCTAssertTrue(app.staticTexts["draft.empty"].waitForExistence(timeout: 8))
        relaunch()
        XCTAssertFalse(app.buttons["tape.drafts"].exists)
        tap("reader.tape")
        assertTotal("—")

        enter("10.00")
        enter("2.00")
        enter("3.25", commit: false)
        openDrafts()
        XCTAssertTrue(app.staticTexts["draft.empty"].waitForExistence(timeout: 8))
        save()
        capture("Explicit local snapshot for a synthetic tape")
        tap("draft.close")
        XCTAssertEqual(input.value as? String, "3.25")

        openDrafts()
        waitUntil("Update targets the active snapshot") {
            self.app.buttons["draft.save"].isEnabled && self.app.buttons["draft.save"].label == "Update Saved Draft"
        }
        save()
        XCTAssertFalse(app.buttons["draft.resume.1"].exists)
        relaunch()
        waitUntil("The open PDF advertises its saved draft") {
            self.app.buttons["tape.drafts"].value as? String == "Saved drafts available"
        }
        tap("reader.tape")
        assertTotal("—")
        XCTAssertFalse(app.buttons["tape.undo"].isEnabled)
        openDrafts()
        tap("draft.resume.0")
        assertTotal("12.00")
        XCTAssertEqual(input.value as? String, "3.25")
        tap("Clear entry")
        tap("tape.undo")
        assertTotal("10.00")
        capture("Explicitly resumed snapshot with Undo restored")
        openDrafts()
        discard()
    }

    func testSameFilenameWithDifferentBytesCannotOfferTheDraft() {
        launch()
        tap("reader.tape")
        enter("81.10")
        openDrafts()
        save()
        tap("draft.close")
        tap("gate.replace")
        tap("Discard and open")
        waitUntil("The same-named second PDF is open") {
            self.app.staticTexts["reader.position"].label == "Page 1 of 2"
        }
        XCTAssertEqual(app.staticTexts["reader.filename"].label, "Statement.pdf")
        XCTAssertFalse(app.buttons["tape.drafts"].exists)
        tap("reader.tape")
        assertTotal("—")
        openDrafts()
        XCTAssertTrue(app.staticTexts["draft.empty"].waitForExistence(timeout: 8))
        XCTAssertFalse(app.buttons["draft.resume.0"].exists)
        capture("Same filename with different bytes has no draft")

        relaunch()
        openDrafts()
        XCTAssertTrue(app.buttons["draft.resume.0"].waitForExistence(timeout: 8))
        discard()
    }

    func testReplacementAndDiscardRequireConfirmationAndCancellationKeepsLiveTape() {
        launch()
        tap("reader.tape")
        enter("12.00")
        openDrafts()
        save()
        tap("draft.close")
        enter("4.00")
        enter("0.01", commit: false)
        openDrafts()
        tap("draft.resume.0")
        XCTAssertTrue(app.staticTexts["draft.confirm.title"].waitForExistence(timeout: 8))
        capture("Resume asks before replacing the live tape")
        tap("draft.confirm.cancel")
        tap("draft.close")
        assertTotal("16.00")
        XCTAssertEqual(input.value as? String, "0.01")

        openDrafts()
        tap("draft.resume.0")
        tap("draft.confirm.resume")
        assertTotal("12.00")
        XCTAssertNotEqual(input.value as? String, "0.01")
        openDrafts()
        tap("draft.discard.0")
        tap("draft.confirm.cancel")
        XCTAssertTrue(app.buttons["draft.resume.0"].isEnabled)
        discard()
        tap("draft.close")
        assertTotal("12.00")
        XCTAssertTrue(app.buttons["tape.undo"].isEnabled)
    }

    func testCompactKeyboardAndRevocationInvalidateAReadyResume() {
        launch()
        tap("gate.narrow")
        tap("reader.tape")
        enter("21.00")
        app.typeKey("d", modifierFlags: [.command, .shift])
        XCTAssertTrue(app.buttons["draft.close"].waitForExistence(timeout: 8))
        save()
        tap("draft.close")
        enter("1.00")
        openDrafts()
        tap("draft.test.hold")
        tap("draft.resume.0")
        tap("draft.confirm.resume")
        XCTAssertTrue(app.buttons["draft.test.release"].waitForExistence(timeout: 10))
        tap("draft.test.revoke")
        XCTAssertTrue(app.staticTexts["draft.unavailable"].waitForExistence(timeout: 8))
        XCTAssertFalse(app.buttons["draft.test.release"].exists)
        XCTAssertFalse(app.buttons["draft.resume.0"].exists)
        capture("Availability loss invalidates a ready resume")
        tap("draft.test.unlock")
        tap("draft.close")
        assertTotal("22.00")
        XCTAssertGreaterThanOrEqual(app.buttons["tape.drafts"].frame.height, 44)

        openDrafts()
        tap("draft.test.hold")
        tap("draft.resume.0")
        tap("draft.confirm.resume")
        XCTAssertTrue(app.buttons["draft.test.release"].waitForExistence(timeout: 10))
        tap("draft.close")
        assertTotal("22.00")
        openDrafts()
        discard()
    }

    func testResumedSourceLinkLandsOnTheVerifiedOccurrence() {
        launch("--reader-source-fixture")
        tap("reader.find.open")
        let query = app.textFields["reader.find.query"]
        XCTAssertTrue(query.waitForExistence(timeout: 8))
        query.tap()
        query.typeText("750.00\n")
        XCTAssertTrue(app.buttons["reader.find.result.2"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["reader.find.result.2"].label.contains("Comparative"))
        tap("reader.find.result.2")
        tap("reader.find.tape")
        tap("tape.source.add")
        assertTotal("750.00")
        openDrafts()
        save()
        relaunch("--reader-source-fixture")
        openDrafts()
        tap("draft.resume.0")
        assertTotal("750.00")
        tap("tape.source.0")
        waitUntil("The restored link highlights its original occurrence") {
            let surface = self.app.scrollViews["reader.scrollView"]
            let value = surface.value as? String ?? ""
            let numbers = value.split(separator: " ").compactMap { Double($0) }
            return numbers.count == 5 && numbers[0] == 0 && (455...485).contains(numbers[3]) && numbers[4] == 1
        }
        capture("Resumed native link highlights the same synthetic occurrence")
        openDrafts()
        discard()
    }

    private var input: XCUIElement { app.textFields["tape.input"] }

    private func launch(_ fixture: String = "--reader-tape-gates") {
        app.launchArguments = [fixture, "--reader-draft-gates"]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 20))
    }

    private func relaunch(_ fixture: String = "--reader-tape-gates") {
        app.terminate()
        launch(fixture)
    }

    private func enter(_ amount: String, commit: Bool = true) {
        XCTAssertTrue(input.waitForExistence(timeout: 8))
        input.tap()
        input.typeText(amount)
        if commit { tap("tape.submit") }
    }

    private func assertTotal(_ amount: String) {
        waitUntil("The live Calculator Tape shows \(amount)") {
            let total = self.app.staticTexts["tape.total"]
            return total.exists && total.label == amount
        }
    }

    private func openDrafts() {
        tap("tape.drafts")
        XCTAssertTrue(app.buttons["draft.close"].waitForExistence(timeout: 8))
    }

    private func save() {
        tap("draft.save")
        waitUntil("The snapshot is available after saving") {
            let status = self.app.staticTexts["draft.status"]
            return status.exists && status.label == "Snapshot saved on this iPad."
                && self.app.buttons["draft.resume.0"].exists
        }
    }

    private func discard() {
        tap("draft.discard.0")
        tap("draft.confirm.discard")
        XCTAssertTrue(app.staticTexts["draft.empty"].waitForExistence(timeout: 8))
        XCTAssertFalse(app.buttons["draft.resume.0"].exists)
    }

    private func tap(_ id: String, file: StaticString = #filePath, line: UInt = #line) {
        let button = app.buttons[id].firstMatch
        if id.hasPrefix("draft.test."), button.exists, !button.isHittable {
            app.scrollViews.firstMatch.swipeUp()
        }
        waitUntil("The \(id) button is ready", file: file, line: line) {
            button.exists && button.isEnabled && button.isHittable
        }
        button.tap()
    }

    private func waitUntil(_ label: String, file: StaticString = #filePath, line: UInt = #line,
                           _ condition: () -> Bool) {
        let end = Date().addingTimeInterval(10)
        while !condition() {
            if Date() >= end {
                XCTFail(label, file: file, line: line)
                return
            }
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        }
    }

    private func capture(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
