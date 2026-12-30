import XCTest

final class ReaderLifecycleUITests: XCTestCase {
    func testOutOfOrderSearchDelivery() {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-find-fixture", "--reader-hold-search"]
        app.launch()
        let position = app.staticTexts["reader.position"]
        XCTAssertTrue(position.waitForExistence(timeout: 20))
        app.buttons["reader.find.open"].tap()
        let field = app.textFields["reader.find.query"]
        field.tap()
        field.typeText("alpha\n")
        let release = app.buttons["gate.releaseSearch"]
        XCTAssertTrue(release.waitForExistence(timeout: 12))
        field.tap()
        field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 5) + "ninety\n")
        let result = app.buttons["reader.find.result.1"]
        XCTAssertTrue(result.waitForExistence(timeout: 12))
        XCTAssertTrue(result.label.contains("rotated ninety"))
        result.tap()
        XCTAssertEqual(position.label, "Page 2 of 7")
        release.tap()
        XCTAssertTrue(release.waitForNonExistence(timeout: 5))
        XCTAssertEqual(position.label, "Page 2 of 7")
        XCTAssertTrue(result.label.contains("rotated ninety"))
        XCTAssertFalse(result.label.contains("alpha"))
    }

    func testSyntheticBinderColdLaunch() {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-benchmark"]
        let options = XCTMeasureOptions()
        options.iterationCount = 3
        options.invocationOptions = [.manuallyStart, .manuallyStop]
        measure(metrics: [XCTClockMetric(), XCTMemoryMetric(application: app)], options: options) {
            app.terminate()
            startMeasuring()
            app.launch()
            let position = app.staticTexts["reader.position"]
            XCTAssertTrue(position.waitForExistence(timeout: 30))
            XCTAssertEqual(position.label, "Page 1 of 200")
            XCTAssertTrue(app.scrollViews["reader.scrollView"].isHittable)
            XCTAssertTrue(app.buttons["reader.next"].isHittable)
            stopMeasuring()
            app.buttons["reader.next"].tap()
            XCTAssertEqual(position.label, "Page 2 of 200")
        }
    }
}
