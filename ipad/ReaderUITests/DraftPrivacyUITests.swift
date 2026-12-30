import XCTest

final class DraftPrivacyUITests: XCTestCase {
    func testShieldOptInAndFileAttributes() {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-tape-gates", "--reader-shield-gate", "--reader-draft-audit"]
        app.launch()

        func tap(_ id: String) {
            let button = app.buttons[id]
            XCTAssertTrue(button.waitForExistence(timeout: 12), id)
            let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "isEnabled == true"), object: button)
            XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 6), .completed, id)
            button.tap()
        }
        func capture(_ title: String) {
            let item = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
            item.name = title
            item.lifetime = .keepAlways
            add(item)
        }
        func checkDisk(saved: Bool) {
            tap("gate.inspect")
            let metadata = app.staticTexts["gate.metadata"]
            let value = metadata.label
            if saved {
                XCTAssertTrue(["Excluded, complete", "Excluded, simulator protection unavailable"].contains(value), value)
                print("Draft metadata: \(value)")
            } else {
                XCTAssertEqual(value, "Empty")
            }
        }

        tap("reader.tape")
        let input = app.textFields["tape.input"]
        input.tap()
        input.typeText("17.75")
        tap("tape.submit")
        tap("tape.done")
        XCTAssertEqual(app.staticTexts["tape.total"].label, "17.75")
        checkDisk(saved: false)
        tap("gate.shield")
        let shield = app.staticTexts["reader.privacyShield"]
        XCTAssertTrue(shield.waitForExistence(timeout: 3))
        XCTAssertFalse(input.isHittable)
        capture("Opaque privacy shield")
        XCTAssertTrue(shield.waitForNonExistence(timeout: 10))
        XCTAssertEqual(app.staticTexts["tape.total"].label, "17.75")

        tap("tape.drafts")
        tap("draft.save")
        XCTAssertTrue(app.buttons["draft.resume.0"].waitForExistence(timeout: 8))
        tap("draft.close")
        checkDisk(saved: true)
        tap("tape.drafts")
        tap("draft.discard.0")
        tap("draft.confirm.discard")
        XCTAssertTrue(app.staticTexts["draft.empty"].waitForExistence(timeout: 8))
        tap("draft.close")
        checkDisk(saved: false)
        XCTAssertEqual(app.staticTexts["tape.total"].label, "17.75")
    }
}
