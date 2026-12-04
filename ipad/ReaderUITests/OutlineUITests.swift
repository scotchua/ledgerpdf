import XCTest
import UIKit

final class OutlineUITests: XCTestCase {
    private func launch(_ orientation: UIDeviceOrientation) -> XCUIApplication {
        XCUIDevice.shared.orientation = orientation
        let app = XCUIApplication()
        app.launchArguments = ["--reader-outline-fixture"]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15),
                      app.debugDescription)
        return app
    }

    private func openOutline(_ app: XCUIApplication) {
        let open = app.buttons["reader.outline.open"]
        XCTAssertTrue(open.waitForExistence(timeout: 5))
        open.tap()
        XCTAssertTrue(app.otherElements["reader.outline.panel"].waitForExistence(timeout: 10),
                      app.debugDescription)
        XCTAssertTrue(app.buttons["reader.outline.row.0.0"].waitForExistence(timeout: 10),
                      app.debugDescription)
    }

    private func sampledCanvas(_ app: XCUIApplication) -> [UInt8]? {
        let frame = app.scrollViews["reader.scrollView"].frame
        let screenshot = XCUIScreen.main.screenshot().image
        guard let source = screenshot.cgImage, frame.width > 100, frame.height > 100 else {
            return nil
        }
        let scale = screenshot.scale
        let rect = CGRect(x: frame.minX * scale, y: frame.minY * scale,
                          width: frame.width * scale, height: frame.height * scale)
            .intersection(CGRect(x: 0, y: 0, width: source.width, height: source.height))
        guard let cropped = source.cropping(to: rect), rect.width > 100, rect.height > 100 else {
            return nil
        }
        var bytes = [UInt8](repeating: 0, count: 48 * 48 * 4)
        let drew = bytes.withUnsafeMutableBytes { buffer -> Bool in
            guard let context = CGContext(data: buffer.baseAddress, width: 48, height: 48,
                                          bitsPerComponent: 8, bytesPerRow: 48 * 4,
                                          space: CGColorSpaceCreateDeviceRGB(),
                                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue |
                                              CGBitmapInfo.byteOrder32Big.rawValue) else {
                return false
            }
            context.interpolationQuality = .medium
            context.draw(cropped, in: CGRect(x: 0, y: 0, width: 48, height: 48))
            return true
        }
        return drew ? bytes : nil
    }

    private func changedSamples(_ before: [UInt8], _ after: [UInt8]) -> Int {
        guard before.count == after.count else { return Int.max }
        var changed = 0
        for offset in stride(from: 0, to: before.count, by: 4) {
            let red = abs(Int(before[offset]) - Int(after[offset]))
            let green = abs(Int(before[offset + 1]) - Int(after[offset + 1]))
            let blue = abs(Int(before[offset + 2]) - Int(after[offset + 2]))
            if red > 40 || green > 40 || blue > 40 { changed += 1 }
        }
        return changed
    }

    private func waitForRestoredCanvas(_ app: XCUIApplication,
                                       comparedWith before: [UInt8]) -> Int {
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

    private func attachScreen(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testPortraitOutlineHierarchyDuplicateTitlesAndBackViewport() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch(.portrait)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 5")
        let scroll = app.scrollViews["reader.scrollView"]
        scroll.pinch(withScale: 2, velocity: 1)
        scroll.swipeUp()
        let before = sampledCanvas(app)

        openOutline(app)
        let first = app.buttons["reader.outline.row.0.0"]
        let second = app.buttons["reader.outline.row.0.1"]
        XCTAssertTrue(app.staticTexts["reader.outline.status"].label.contains("11 outline entries shown"))
        XCTAssertTrue(first.label.contains("Level 2"))
        XCTAssertTrue(first.label.contains("Physical page 2"))
        XCTAssertTrue(first.label.contains("同"))
        XCTAssertTrue(second.label.contains("Physical page 3"))
        XCTAssertTrue(second.label.contains("同"))
        attachScreen("Portrait nested outline with duplicate labels")
        let disclosure = app.buttons["reader.outline.disclosure.0"]
        disclosure.tap()
        XCTAssertFalse(first.exists)
        XCTAssertTrue(app.staticTexts["reader.outline.row.0"].label.contains("collapsed"))
        disclosure.tap()
        XCTAssertTrue(first.waitForExistence(timeout: 3))
        XCTAssertFalse(app.buttons["reader.outline.row.1"].isEnabled,
                       "External URI must remain unavailable")

        second.tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 3 of 5")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("同"))
        let dismissed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"),
                                                  object: app.otherElements["reader.outline.panel"])
        XCTAssertEqual(XCTWaiter.wait(for: [dismissed], timeout: 5), .completed)
        app.buttons["reader.back"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 5")
        if let before {
            let differing = waitForRestoredCanvas(app, comparedWith: before)
            XCTAssertLessThan(differing, 48 * 48 / 5,
                              "Back should restore the zoomed, panned source viewport")
        } else {
            XCTFail("Could not sample the source viewport before and after Back")
        }
    }

    func testLandscapeSidebarRotatedDestinationAndUnavailableRows() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch(.landscapeLeft)
        openOutline(app)
        let panel = app.otherElements["reader.outline.panel"]
        let canvas = app.otherElements["reader.canvas"]
        XCTAssertTrue(canvas.exists)
        XCTAssertLessThan(panel.frame.maxX, canvas.frame.midX,
                          "Outline should be a sidebar in landscape")
        let rotated = app.buttons["reader.outline.row.0.2"]
        XCTAssertTrue(rotated.label.contains("Physical page 4"))
        XCTAssertTrue(rotated.label.contains("ROT"))
        attachScreen("Landscape outline sidebar with rotated destination")
        rotated.tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 4 of 5")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("ROT"))
        attachScreen("Rotated destination reached from outline")
        XCTAssertTrue(panel.exists, "Landscape outline remains available after navigation")

        XCTAssertFalse(app.buttons["reader.outline.row.1"].isEnabled)
        XCTAssertFalse(app.buttons["reader.outline.row.3"].isEnabled)
        app.buttons["reader.outline.close"].tap()
        XCTAssertFalse(panel.exists)
        openOutline(app)
        XCTAssertTrue(app.buttons["reader.outline.row.0.0"].exists)
    }

    func testRotationHandoffRetainsCollapsedOutline() {
        continueAfterFailure = false
        defer { XCUIDevice.shared.orientation = .portrait }
        let app = launch(.portrait)
        openOutline(app)
        let disclosure = app.buttons["reader.outline.disclosure.0"]
        disclosure.tap()
        XCTAssertFalse(app.buttons["reader.outline.row.0.0"].exists)
        XCUIDevice.shared.orientation = .landscapeLeft
        XCTAssertTrue(app.otherElements["reader.outline.panel"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["reader.outline.row.0.0"].exists)
        XCUIDevice.shared.orientation = .portrait
        XCTAssertTrue(app.otherElements["reader.outline.panel"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["reader.outline.row.0.0"].exists)
        app.buttons["reader.outline.disclosure.0"].tap()
        XCTAssertTrue(app.buttons["reader.outline.row.0.0"].waitForExistence(timeout: 3))
    }
}
