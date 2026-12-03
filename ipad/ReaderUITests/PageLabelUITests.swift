import XCTest
import UIKit

final class PageLabelUITests: XCTestCase {
    private func expectGone(_ element: XCUIElement) {
        let dismissal = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == false"), object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [dismissal], timeout: 5), .completed)
    }

    private func launch(_ orientation: UIDeviceOrientation) -> XCUIApplication {
        XCUIDevice.shared.orientation = orientation
        let app = XCUIApplication()
        app.launchArguments = ["--reader-ui-fixture"]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15), app.debugDescription)
        return app
    }

    private func openLabels(_ app: XCUIApplication) {
        let button = app.buttons["reader.labels.open"]
        XCTAssertTrue(button.waitForExistence(timeout: 5))
        XCTAssertGreaterThanOrEqual(button.frame.height, 44)
        button.tap()
        XCTAssertTrue(app.otherElements["reader.labels.panel"].waitForExistence(timeout: 10),
                      app.debugDescription)
        XCTAssertTrue(app.buttons["reader.labels.row.0"].waitForExistence(timeout: 10),
                      app.debugDescription)
    }

    private func sampledCanvas(_ app: XCUIApplication) -> [UInt8]? {
        let frame = app.scrollViews["reader.scrollView"].frame
        let screenshot = XCUIScreen.main.screenshot().image
        guard let source = screenshot.cgImage, frame.width > 100, frame.height > 100 else { return nil }
        let scale = screenshot.scale
        let rect = CGRect(x: frame.minX * scale, y: frame.minY * scale,
                          width: frame.width * scale, height: frame.height * scale)
            .intersection(CGRect(x: 0, y: 0, width: source.width, height: source.height))
        guard let cropped = source.cropping(to: rect) else { return nil }
        var bytes = [UInt8](repeating: 0, count: 48 * 48 * 4)
        let drew = bytes.withUnsafeMutableBytes { buffer -> Bool in
            guard let context = CGContext(data: buffer.baseAddress, width: 48, height: 48,
                bitsPerComponent: 8, bytesPerRow: 48 * 4,
                space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue |
                    CGBitmapInfo.byteOrder32Big.rawValue) else { return false }
            context.interpolationQuality = .medium
            context.draw(cropped, in: CGRect(x: 0, y: 0, width: 48, height: 48))
            return true
        }
        return drew ? bytes : nil
    }

    private func changedSamples(_ before: [UInt8], _ after: [UInt8]) -> Int {
        var changed = 0
        for offset in stride(from: 0, to: min(before.count, after.count), by: 4) {
            if (0..<3).contains(where: { abs(Int(before[offset+$0]) - Int(after[offset+$0])) > 40 }) {
                changed += 1
            }
        }
        return changed
    }

    private func waitForRestoredCanvas(_ app: XCUIApplication, comparedWith before: [UInt8]) -> Int {
        let deadline = Date().addingTimeInterval(8)
        var best = Int.max
        repeat {
            if let after = sampledCanvas(app) {
                best = min(best, changedSamples(before, after))
                if best < 48 * 48 / 5 { break }
            }
            Thread.sleep(forTimeInterval: 0.25)
        } while Date() < deadline
        return best
    }

    private func attach(_ title: String) {
        let item = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        item.name = title
        item.lifetime = .keepAlways
        add(item)
    }

    func testExactDuplicateUnicodeBlankAndBackToReadingPosition() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch(.portrait)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
        let scroll = app.scrollViews["reader.scrollView"]
        scroll.pinch(withScale: 2, velocity: 1)
        scroll.swipeUp()
        guard let before = sampledCanvas(app) else { return XCTFail("Could not sample source viewport") }

        openLabels(app)
        let status = app.staticTexts["reader.labels.status"]
        XCTAssertTrue(status.label.contains("4 matching of 4 original labels"), status.label)
        XCTAssertTrue(app.buttons["reader.labels.row.0"].label.contains("(blank)"))
        XCTAssertTrue(app.buttons["reader.labels.row.1"].label.contains("Physical page 2"))
        XCTAssertTrue(app.buttons["reader.labels.row.2"].label.contains("Physical page 3"))
        XCTAssertTrue(app.buttons["reader.labels.row.1"].label.contains("重複"))
        XCTAssertTrue(app.buttons["reader.labels.row.2"].label.contains("重複"))
        XCTAssertTrue(app.buttons["reader.labels.row.3"].label.contains("WP-0007"))
        for index in 0..<4 {
            XCTAssertGreaterThanOrEqual(app.buttons["reader.labels.row.\(index)"].frame.height, 44)
        }
        attach("Original blank, repeated Unicode and unique page labels")

        let query = app.textFields["reader.labels.query"]
        query.tap()
        query.typeText("重複")
        XCTAssertTrue(app.buttons["reader.labels.row.1"].waitForExistence(timeout: 3))
        XCTAssertTrue(app.buttons["reader.labels.row.2"].exists)
        XCTAssertFalse(app.buttons["reader.labels.row.0"].exists)
        XCTAssertFalse(app.buttons["reader.labels.row.3"].exists)
        XCTAssertTrue(status.label.contains("2 matching"))
        app.buttons["reader.labels.row.2"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 3 of 4")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("重複"))
        expectGone(app.otherElements["reader.labels.panel"])
        app.buttons["reader.back"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
        XCTAssertLessThan(waitForRestoredCanvas(app, comparedWith: before), 48 * 48 / 5,
                          "Back must restore the prior zoomed and panned source viewport")

        openLabels(app)
        let blank = app.buttons["reader.labels.blank"]
        XCTAssertGreaterThanOrEqual(blank.frame.height, 44)
        blank.tap()
        XCTAssertTrue(app.buttons["reader.labels.row.0"].exists)
        XCTAssertFalse(app.buttons["reader.labels.row.1"].exists)
        XCTAssertTrue(status.label.contains("1 matching"))
        attach("Explicit blank-label filter")
        app.buttons["reader.labels.browse"].tap()
        XCTAssertTrue(app.buttons["reader.labels.row.3"].exists)
        query.tap()
        query.typeText("wp-0007")
        XCTAssertTrue(app.staticTexts["reader.labels.empty"].waitForExistence(timeout: 3))
        XCTAssertFalse(app.buttons["reader.labels.row.3"].exists)
        app.buttons["reader.labels.browse"].tap()
        query.tap()
        query.typeText("WP-0007")
        XCTAssertTrue(app.buttons["reader.labels.row.3"].waitForExistence(timeout: 3))
        XCTAssertFalse(app.buttons["reader.labels.row.1"].exists)
        app.buttons["reader.labels.row.3"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 4 of 4")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("WP-0007"))
    }

    func testLandscapePanelCloseAndPhysicalEntryRemainAvailable() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch(.landscapeLeft)
        openLabels(app)
        let close = app.buttons["reader.labels.close"]
        XCTAssertGreaterThanOrEqual(close.frame.height, 44)
        close.tap()
        expectGone(app.otherElements["reader.labels.panel"])
        let pageEntry = app.textFields["reader.pageEntry"]
        XCTAssertTrue(pageEntry.exists)
        let trailing = pageEntry.coordinate(withNormalizedOffset: CGVector(dx: 0.85, dy: 0.5))
        trailing.tap()
        trailing.tap()
        pageEntry.typeText(XCUIKeyboardKey.delete.rawValue)
        pageEntry.typeText("4\n")
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 4 of 4")
    }
}
