import UIKit
import XCTest

final class FindUITests: XCTestCase {
    // Check actual screen pixels. The source has blue type on a rotated
    // page. The orange outline and pale-yellow fill must surround blue ink.
    private func highlightsRotatedInk(_ screenshot: XCUIScreenshot) -> Bool {
        guard let image = screenshot.image.cgImage else { return false }
        let (width, height) = (image.width, image.height)
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        return bytes.withUnsafeMutableBytes { buffer in
            guard let context = CGContext(data: buffer.baseAddress, width: width, height: height,
                bitsPerComponent: 8, bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue | CGBitmapInfo.byteOrder32Big.rawValue)
            else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            var left = width, right = -1, top = height, bottom = -1
            var yellow = 0
            for y in 0..<height {
                for x in 0..<width {
                    let i = (y * width + x) * 4
                    if buffer[i] >= 240 && buffer[i+1] >= 215 && buffer[i+1] <= 253 &&
                        buffer[i+2] >= 140 && buffer[i+2] <= 210 {
                        left = min(left, x); right = max(right, x)
                        top = min(top, y); bottom = max(bottom, y)
                        yellow += 1
                    }
                }
            }
            guard yellow > 150, left < right, top < bottom else { return false }
            var blueInk = 0
            for y in top...bottom {
                for x in left...right {
                    let i = (y * width + x) * 4
                    if buffer[i+2] > 100 && Int(buffer[i+2]) > Int(buffer[i])+10 &&
                        Int(buffer[i+2]) > Int(buffer[i+1])+25 { blueInk += 1 }
                }
            }
            return blueInk > 30
        }
    }

    func testFindRepeatedPhraseAndHighlightRotatedSource() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-find-fixture"]
        XCUIDevice.shared.orientation = .landscapeLeft
        defer { XCUIDevice.shared.orientation = .portrait }
        app.launch()
        let position = app.staticTexts["reader.position"]
        XCTAssertTrue(position.waitForExistence(timeout: 15), app.debugDescription)
        XCTAssertEqual(position.label, "Page 1 of 7")
        app.buttons["reader.find.open"].tap()
        let query = app.textFields["reader.find.query"]
        XCTAssertTrue(query.waitForExistence(timeout: 8))
        query.tap()
        query.typeText("February receipt \n")
        let first = app.buttons["reader.find.result.1"]
        XCTAssertTrue(first.waitForExistence(timeout: 15), app.debugDescription)
        XCTAssertTrue(first.label.contains("Physical page 1") && first.label.contains("alpha"))
        XCTAssertFalse(first.label.contains("beta"))
        let second = app.buttons["reader.find.result.2"]
        XCTAssertTrue(second.label.contains("beta") && !second.label.contains("alpha"))
        let third = app.buttons["reader.find.result.3"]
        XCTAssertTrue(third.label.contains("Physical page 2") && third.label.contains("rotated ninety"))
        XCTAssertTrue(app.buttons["reader.find.result.4"].label.contains("OCR estimate"))
        let listScreenshot = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        listScreenshot.name = "Offline Find across duplicate page labels"
        listScreenshot.lifetime = .keepAlways
        add(listScreenshot)
        first.tap()
        app.buttons["reader.find.next"].tap()
        XCTAssertEqual(position.label, "Page 1 of 7")
        XCTAssertTrue(highlightsRotatedInk(XCUIScreen.main.screenshot()),
                      "Next must scroll to the second physical occurrence on the same page")
        third.tap()
        XCTAssertEqual(position.label, "Page 2 of 7")
        if app.buttons["reader.find.close"].exists { app.buttons["reader.find.close"].tap() }
        XCTAssertTrue(app.staticTexts["reader.find.count"].waitForExistence(timeout: 8))
        let deadline = Date().addingTimeInterval(8)
        var verified = false
        repeat {
            let screenshot = XCUIScreen.main.screenshot()
            if highlightsRotatedInk(screenshot) {
                let item = XCTAttachment(screenshot: screenshot)
                item.name = "Native Find highlight on rotated printed text"
                item.lifetime = .keepAlways
                add(item)
                verified = true
                break
            }
        } while Date() < deadline
        XCTAssertTrue(verified, "The selected rotated phrase has no highlight over its blue printed text")
        app.buttons["reader.find.nextClosed"].tap()
        XCTAssertEqual(position.label, "Page 3 of 7")
        app.buttons["reader.find.previousClosed"].tap()
        XCTAssertEqual(position.label, "Page 2 of 7")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("A"))
        let pageEntry = app.textFields["reader.pageEntry"]
        // Place the insertion point after the single, centered page digit.
        // A tap in the center of the field can land on either side of it.
        let trailing = pageEntry.coordinate(withNormalizedOffset: CGVector(dx: 0.85, dy: 0.5))
        trailing.tap()
        trailing.tap()
        pageEntry.typeText(XCUIKeyboardKey.delete.rawValue)
        pageEntry.typeText("4")
        XCTAssertEqual(pageEntry.value as? String, "4")
        pageEntry.typeText("\n")
        XCTAssertEqual(position.label, "Page 4 of 7", "Return should submit the focused physical page field")
    }
}
