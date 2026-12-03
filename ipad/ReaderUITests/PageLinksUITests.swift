import XCTest
import UIKit

final class PageLinksUITests: XCTestCase {
    private func launch(_ flag: String, orientation: UIDeviceOrientation = .portrait) -> XCUIApplication {
        XCUIDevice.shared.orientation = orientation
        let app = XCUIApplication()
        app.launchArguments = [flag]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15), app.debugDescription)
        return app
    }

    private func openLinks(_ app: XCUIApplication) {
        let button = app.buttons["reader.links.open"]
        XCTAssertTrue(button.waitForExistence(timeout: 5))
        XCTAssertGreaterThanOrEqual(button.frame.height, 44)
        button.tap()
        XCTAssertTrue(app.otherElements["reader.links.panel"].waitForExistence(timeout: 10), app.debugDescription)
        XCTAssertTrue(app.staticTexts["reader.links.status"].waitForExistence(timeout: 10))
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

    func testRealTapeStatedLinkAndBackToMeasuredPageTwo() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-tape-links-fixture")
        app.buttons["reader.next"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 2 of 2")
        let scroll = app.scrollViews["reader.scrollView"]
        scroll.pinch(withScale: 2, velocity: 1)
        scroll.swipeUp()
        guard let before = sampledCanvas(app) else { return XCTFail("Could not sample page-two viewport") }

        openLinks(app)
        let status = app.staticTexts["reader.links.status"]
        let first = app.buttons["reader.links.row.1.0"]
        let second = app.buttons["reader.links.row.1.1"]
        let stated = app.buttons["reader.links.row.1.2"]
        XCTAssertTrue(first.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertTrue(status.label.contains("3 available internal links"), status.label)
        XCTAssertTrue(second.exists)
        XCTAssertTrue(stated.exists)
        XCTAssertTrue(first.label.contains("To physical page 2"), first.label)
        XCTAssertTrue(second.label.contains("To physical page 2"), second.label)
        XCTAssertTrue(stated.label.contains("To physical page 1"), stated.label)
        XCTAssertTrue(stated.label.contains("target region"), stated.label)
        for row in [first, second, stated] { XCTAssertGreaterThanOrEqual(row.frame.height, 44) }
        attach("Real tape internal links on physical page two")

        stated.tap()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 5))
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 2")
        app.buttons["reader.back"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 2 of 2")
        XCTAssertLessThan(waitForRestoredCanvas(app, comparedWith: before), 48 * 48 / 5,
                          "Back must restore the actual page-two zoom and pan")
    }

    func testSyntheticDuplicateDestinationSamePageAndOmittedActions() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-page-links-fixture")
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
        let scroll = app.scrollViews["reader.scrollView"]
        scroll.pinch(withScale: 2, velocity: 1)
        scroll.swipeUp()
        guard let before = sampledCanvas(app) else { return XCTFail("Could not sample source viewport") }

        openLinks(app)
        let status = app.staticTexts["reader.links.status"]
        let alpha = app.buttons["reader.links.row.0.0"]
        let samePage = app.buttons["reader.links.row.0.2"]
        let beta = app.buttons["reader.links.row.0.3"]
        XCTAssertTrue(alpha.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertTrue(status.label.contains("3 available internal links"), status.label)
        XCTAssertTrue(status.label.contains("omitted"), status.label)
        XCTAssertTrue(samePage.exists)
        XCTAssertTrue(beta.exists)
        XCTAssertFalse(app.buttons["reader.links.row.0.1"].exists, "URI must have no action row")
        XCTAssertFalse(app.buttons["reader.links.row.0.4"].exists, "Hidden link must have no action row")
        XCTAssertTrue(alpha.label.contains("PDF caption: Review total"), alpha.label)
        XCTAssertTrue(beta.label.contains("PDF caption: Review total"), beta.label)
        XCTAssertTrue(alpha.label.contains("To physical page 4"), alpha.label)
        XCTAssertTrue(beta.label.contains("To physical page 4"), beta.label)
        let spoken = alpha.label
        XCTAssertLessThan(spoken.range(of: "To physical page")!.lowerBound,
                          spoken.range(of: "At ")!.lowerBound)
        XCTAssertLessThan(spoken.range(of: "At ")!.lowerBound,
                          spoken.range(of: "PDF caption")!.lowerBound)
        XCTAssertNotEqual(alpha.label, beta.label, "Equal captions/destinations need distinct source ordinal/location")
        XCTAssertTrue(samePage.label.contains("To physical page 1"), samePage.label)
        for row in [alpha, samePage, beta] { XCTAssertGreaterThanOrEqual(row.frame.height, 44) }
        attach("Two saved captions with separate physical link ordinals")

        beta.tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 4 of 4")
        app.buttons["reader.back"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
        XCTAssertLessThan(waitForRestoredCanvas(app, comparedWith: before), 48 * 48 / 5)

        openLinks(app)
        app.buttons["reader.links.row.0.2"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
        XCTAssertTrue(app.buttons["reader.back"].isEnabled, "Same-page /FitR must record Back")
        app.buttons["reader.back"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
        XCTAssertLessThan(waitForRestoredCanvas(app, comparedWith: before), 48 * 48 / 5)
    }

    func testRotatedCropAndEmptyPageInLandscape() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch("--reader-page-links-fixture", orientation: .landscapeLeft)
        app.buttons["reader.next"].tap()
        openLinks(app)
        XCTAssertTrue(app.staticTexts["No available internal links"].waitForExistence(timeout: 8),
                      app.debugDescription)
        let close = app.buttons["reader.links.close"]
        XCTAssertGreaterThanOrEqual(close.frame.height, 44)
        close.tap()
        let dismissed = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == false"),
            object: app.otherElements["reader.links.panel"])
        XCTAssertEqual(XCTWaiter.wait(for: [dismissed], timeout: 5), .completed)

        app.buttons["reader.next"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 3 of 4")
        let scroll = app.scrollViews["reader.scrollView"]
        scroll.pinch(withScale: 1.8, velocity: 1)
        scroll.swipeUp()
        guard let before = sampledCanvas(app) else { return XCTFail("Could not sample rotated viewport") }
        openLinks(app)
        let clipped = app.buttons["reader.links.row.2.0"]
        let second = app.buttons["reader.links.row.2.1"]
        XCTAssertTrue(clipped.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertTrue(second.exists)
        XCTAssertTrue(clipped.label.contains("Rotated crop link"), clipped.label)
        XCTAssertTrue(clipped.label.contains("To physical page 2"), clipped.label)
        XCTAssertTrue(clipped.label.contains("label 同"), clipped.label)
        XCTAssertNotEqual(clipped.label, second.label)
        XCTAssertGreaterThanOrEqual(clipped.frame.height, 44)
        attach("Rotated cropped source link locations")
        XCUIDevice.shared.orientation = .portrait
        let deadline = Date().addingTimeInterval(8)
        while app.frame.width > app.frame.height && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.2)
        }
        XCTAssertLessThan(app.frame.width, app.frame.height)
        XCTAssertTrue(app.buttons["reader.links.row.2.0"].waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["reader.links.status"].label.contains("physical page 3"),
                      "Device rotation must retain the pinned source page list")
        clipped.tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 2 of 4")
        app.buttons["reader.back"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 3 of 4")
        XCTAssertLessThan(waitForRestoredCanvas(app, comparedWith: before), 48 * 48 / 5)
    }
}
