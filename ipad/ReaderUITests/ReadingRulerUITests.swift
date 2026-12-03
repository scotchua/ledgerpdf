import XCTest
import UIKit

final class ReadingRulerUITests: XCTestCase {
    private func waitUntil(_ description: String, _ condition: @escaping () -> Bool,
                           file: StaticString = #filePath, line: UInt = #line) {
        let expectation = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in condition() }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [expectation], timeout: 8), .completed, description, file: file, line: line)
    }

    private func verifyVisibleGuide(in scroll: XCUIElement, at height: CGFloat) throws {
        let screen = XCUIScreen.main.screenshot()
        let image = try XCTUnwrap(screen.image.cgImage)
        let scale = screen.image.scale
        for fraction: CGFloat in [0.2, 0.5, 0.8] {
            let sample = CGRect(x: (scroll.frame.minX + fraction * scroll.frame.width) * scale,
                                y: (height - 4) * scale, width: 6 * scale, height: 8 * scale).integral
            let strip = try XCTUnwrap(image.cropping(to: sample))
            var pixels = [UInt8](repeating: 0, count: strip.width * strip.height * 4)
            let drawn = pixels.withUnsafeMutableBytes { bytes -> Bool in
                guard let ctx = CGContext(data: bytes.baseAddress, width: strip.width, height: strip.height,
                    bitsPerComponent: 8, bytesPerRow: strip.width * 4, space: CGColorSpaceCreateDeviceRGB(),
                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
                ctx.draw(strip, in: CGRect(x: 0, y: 0, width: strip.width, height: strip.height))
                return true
            }
            XCTAssertTrue(drawn)
            let yellow = stride(from: 0, to: pixels.count, by: 4).filter {
                pixels[$0] > 190 && pixels[$0 + 1] > 150 && pixels[$0 + 2] < 105
            }
            XCTAssertGreaterThanOrEqual(yellow.count, strip.width, "Missing guide across the workpaper")
        }
        let attachment = XCTAttachment(screenshot: screen)
        attachment.name = "iPad workpaper with reading ruler"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testGuideFollowsViewportAndKeepsLinksTouchable() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-ui-fixture"]
        XCUIDevice.shared.orientation = .portrait
        defer { XCUIDevice.shared.orientation = .portrait }
        app.launch()
        let toggle = app.buttons["reader.ruler.toggle"]
        XCTAssertTrue(toggle.waitForExistence(timeout: 15))
        let handle = app.descendants(matching: .any)["reader.ruler.handle"].firstMatch
        XCTAssertFalse(handle.exists)
        toggle.tap()
        XCTAssertTrue(handle.waitForExistence(timeout: 5))
        waitUntil("Ruler handle can be touched") { handle.isHittable }
        XCTAssertGreaterThanOrEqual(handle.frame.height, 44)
        XCTAssertEqual(handle.value as? String, "50 percent from top")

        let start = handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        let link = app.descendants(matching: .any)["reader.internalLink.1"].firstMatch
        let delta = link.frame.midY - handle.frame.midY
        start.press(forDuration: 0.25, thenDragTo: start.withOffset(CGVector(dx: 0, dy: delta)))
        waitUntil("Guide aligns with link") { abs(handle.frame.midY - link.frame.midY) <= 6 }
        XCTAssertFalse(link.frame.intersects(handle.frame))
        let priorValue = handle.value as? String
        let scroll = app.scrollViews["reader.scrollView"]
        try verifyVisibleGuide(in: scroll, at: handle.frame.midY)
        link.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        waitUntil("Internal link lands on page 4") { app.staticTexts["reader.position"].label == "Page 4 of 4" }
        XCTAssertEqual(handle.value as? String, priorValue)
        app.buttons["reader.back"].tap()
        waitUntil("Back restores first page") { app.staticTexts["reader.position"].label == "Page 1 of 4" }
        let priorY = handle.frame.midY
        let surface = app.otherElements["reader.pageSurface"]
        let initialPageWidth = surface.frame.width
        XCTAssertGreaterThan(initialPageWidth, 0)
        scroll.pinch(withScale: 2.5, velocity: 1)
        waitUntil("Pinch enlarges the rendered PDF page") { surface.frame.width > initialPageWidth * 1.05 }
        scroll.swipeLeft()
        XCTAssertEqual(handle.frame.midY, priorY, accuracy: 2)
        XCUIDevice.shared.orientation = .landscapeLeft
        waitUntil("Landscape ruler is inside the resized viewport") {
            scroll.frame.width > scroll.frame.height && handle.isHittable &&
                scroll.frame.insetBy(dx: -1, dy: -1).contains(handle.frame)
        }
        XCTAssertEqual(handle.value as? String, priorValue)
        XCTAssertTrue(scroll.frame.insetBy(dx: -1, dy: -1).contains(handle.frame))
        toggle.tap()
        waitUntil("Toggle hides the guide") { !handle.exists }
    }

    func testGuideSuspendsForNoteAndStaysOutOfTheDocument() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-note-fixture"]
        app.launch()
        let toggle = app.buttons["reader.ruler.toggle"]
        XCTAssertTrue(toggle.waitForExistence(timeout: 15))
        toggle.tap()
        let handle = app.descendants(matching: .any)["reader.ruler.handle"].firstMatch
        XCTAssertTrue(handle.waitForExistence(timeout: 5))
        app.buttons["reader.note.arm"].tap()
        let cancel = app.buttons["reader.note.cancelPlacement"]
        XCTAssertTrue(cancel.waitForExistence(timeout: 10))
        waitUntil("Note mode suspends guide") { !handle.exists }
        cancel.tap()
        XCTAssertTrue(handle.waitForExistence(timeout: 5))
        app.terminate()
        app.launch()
        XCTAssertTrue(toggle.waitForExistence(timeout: 15))
        XCTAssertFalse(handle.exists)
    }

    func testOpeningAnotherPDFResetsTheRuler() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-ui-fixture"]
        app.launch()
        let toggle = app.buttons["reader.ruler.toggle"]
        XCTAssertTrue(toggle.waitForExistence(timeout: 15))
        toggle.tap()
        let handle = app.descendants(matching: .any)["reader.ruler.handle"].firstMatch
        XCTAssertTrue(handle.waitForExistence(timeout: 5))
        let start = handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0.2, thenDragTo: start.withOffset(CGVector(dx: 0, dy: 90)))
        waitUntil("First document has a moved ruler") { (handle.value as? String) != "50 percent from top" }
        let next = FileManager.default.temporaryDirectory.appendingPathComponent("Ruler-\(UUID().uuidString).pdf")
        defer { try? FileManager.default.removeItem(at: next) }
        try UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 200, height: 200))
            .writePDF(to: next) { context in context.beginPage() }
        app.open(next)
        waitUntil("Second PDF opens") { app.staticTexts["reader.filename"].label == next.lastPathComponent }
        waitUntil("A newly opened source has no ruler") { !handle.exists }
        waitUntil("Reading controls are ready on the second PDF") { toggle.isEnabled }
        toggle.tap()
        waitUntil("New source starts at midpoint") { handle.exists && handle.value as? String == "50 percent from top" }
    }
}
