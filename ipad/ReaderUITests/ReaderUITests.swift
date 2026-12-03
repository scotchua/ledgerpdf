import XCTest
import UIKit

final class ReaderUITests: XCTestCase {
    private func pixelCount(_ image: UIImage, where matches: (UInt8, UInt8, UInt8) -> Bool) -> Int {
        guard let source = image.cgImage else { return 0 }
        let width = source.width
        let height = source.height
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        let space = CGColorSpaceCreateDeviceRGB()
        let count = bytes.withUnsafeMutableBytes { buffer -> Int in
            guard let context = CGContext(
                data: buffer.baseAddress, width: width, height: height,
                bitsPerComponent: 8, bytesPerRow: width * 4, space: space,
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue |
                    CGBitmapInfo.byteOrder32Big.rawValue
            ) else { return 0 }
            context.draw(source, in: CGRect(x: 0, y: 0, width: width, height: height))
            var found = 0
            for offset in stride(from: 0, to: buffer.count, by: 4) {
                let r = buffer[offset]
                let g = buffer[offset + 1]
                let b = buffer[offset + 2]
                if matches(r, g, b) { found += 1 }
            }
            return found
        }
        return count
    }

    private func inkBounds(_ image: UIImage,
                           where matches: (UInt8, UInt8, UInt8) -> Bool) -> CGRect? {
        guard let source = image.cgImage else { return nil }
        let width = source.width
        let height = source.height
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        let space = CGColorSpaceCreateDeviceRGB()
        return bytes.withUnsafeMutableBytes { buffer -> CGRect? in
            guard let context = CGContext(
                data: buffer.baseAddress, width: width, height: height,
                bitsPerComponent: 8, bytesPerRow: width * 4, space: space,
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue |
                    CGBitmapInfo.byteOrder32Big.rawValue
            ) else { return nil }
            context.draw(source, in: CGRect(x: 0, y: 0, width: width, height: height))
            var minX = width
            var minY = height
            var maxX = -1
            var maxY = -1
            var count = 0
            for y in 0..<height {
                for x in 0..<width {
                    let offset = (y * width + x) * 4
                    if matches(buffer[offset], buffer[offset + 1], buffer[offset + 2]) {
                        minX = min(minX, x)
                        minY = min(minY, y)
                        maxX = max(maxX, x)
                        maxY = max(maxY, y)
                        count += 1
                    }
                }
            }
            guard count > 300 else { return nil }
            return CGRect(x: minX, y: minY, width: maxX - minX + 1,
                          height: maxY - minY + 1)
        }
    }

    private func waitForInk(in app: XCUIApplication, landscape: Bool,
                            where matches: (UInt8, UInt8, UInt8) -> Bool) -> XCUIScreenshot? {
        let deadline = Date().addingTimeInterval(12)
        var last: XCUIScreenshot?
        repeat {
            // XCUIApplication.screenshot() can serialize a landscape iPad
            // scene as a rotated portrait crop with a black strip. The
            // physical display capture matches simctl and the actual window.
            let screenshot = XCUIScreen.main.screenshot()
            last = screenshot
            let image = screenshot.image
            if let cgImage = image.cgImage,
               (app.frame.width > app.frame.height) == landscape,
               (!landscape || pixelCount(image, where: { r, g, b in
                   r < 30 && g < 30 && b < 30
               }) < cgImage.width * cgImage.height / 20),
               pixelCount(image, where: matches) > 300 {
                return screenshot
            }
            Thread.sleep(forTimeInterval: 0.4)
        } while Date() < deadline
        if landscape, let last {
            let cgImage = last.image.cgImage
            let dark = pixelCount(last.image) { r, g, b in r < 30 && g < 30 && b < 30 }
            let positionFrame = app.staticTexts["reader.position"].frame
            let nextFrame = app.buttons["reader.next"].frame
            let goFrame = app.buttons["reader.go"].frame
            let canvasFrame = app.otherElements["reader.canvas"].frame
            print("LANDSCAPE_DIAGNOSTIC app=\(app.frame) window=\(app.windows.firstMatch.frame) position=\(positionFrame) next=\(nextFrame) go=\(goFrame) canvas=\(canvasFrame) screen=\(cgImage?.width ?? 0)x\(cgImage?.height ?? 0) dark=\(dark)")
            attach(last, name: "Rejected landscape layout diagnostic")
            attach(XCUIScreen.main.screenshot(), name: "Physical Simulator screen diagnostic")
        }
        return nil
    }

    private func attach(_ screenshot: XCUIScreenshot, name: String) {
        let item = XCTAttachment(screenshot: screenshot)
        item.name = name
        item.lifetime = .keepAlways
        add(item)
    }

    func testOfflinePageNavigation() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-ui-fixture"]
        XCUIDevice.shared.orientation = .portrait
        defer { XCUIDevice.shared.orientation = .portrait }
        app.launch()
        let position = app.staticTexts["reader.position"]
        XCTAssertTrue(position.waitForExistence(timeout: 15), app.debugDescription)
        XCTAssertEqual(position.label, "Page 1 of 4")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("(blank)"))

        let internalLink = app.descendants(matching: .any)["reader.internalLink.1"]
        XCTAssertTrue(internalLink.exists)
        XCTAssertFalse(app.descendants(matching: .any)["reader.internalLink.3"].exists)
        let scroll = app.scrollViews["reader.scrollView"]
        XCTAssertTrue(scroll.exists)
        scroll.pinch(withScale: 2, velocity: 1)
        scroll.swipeUp()
        // A nonzero pan precedes the explicit destination. The corner marker
        // is outside the destination page's initial fit view.
        internalLink.tap()
        XCTAssertEqual(position.label, "Page 4 of 4")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("WP-0007"))
        let target = waitForInk(in: app, landscape: false) { r, g, b in
            r > 70 && r < 200 && g < 85 && b > 110
        }
        XCTAssertNotNil(target, "The explicit XYZ corner target did not enter the viewport")
        if let target { attach(target, name: "Explicit XYZ target after source pan") }

        app.buttons["reader.back"].tap()
        XCTAssertEqual(position.label, "Page 1 of 4")
        app.buttons["reader.next"].tap()
        XCTAssertEqual(position.label, "Page 2 of 4")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("重複"))
        let portrait = waitForInk(in: app, landscape: false) { r, g, b in
            r > 180 && g < 100 && b < 100
        }
        XCTAssertNotNil(portrait, "The saved red Stamp appearance did not render")
        if let portrait { attach(portrait, name: "Portrait with printed workpaper stamp") }

        XCUIDevice.shared.orientation = .landscapeLeft
        // UIDevice reports the rotation before UIKit finishes moving the page
        // controls. Tap only after Next has a stable landscape hit rectangle.
        let nextPage = app.buttons["reader.next"]
        var previousFrame: CGRect?
        let settled = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            let frame = nextPage.frame
            let stable = previousFrame == frame
            previousFrame = frame
            return app.frame.width > app.frame.height && nextPage.isHittable &&
                !frame.isEmpty && app.frame.contains(frame) && stable
        }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 8), .completed)
        nextPage.tap()
        XCTAssertEqual(position.label, "Page 3 of 4")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("重複"))
        let landscape = waitForInk(in: app, landscape: true) { r, g, b in
            r < 90 && g > 105 && b < 120
        }
        XCTAssertNotNil(landscape, "The 90-degree cropped page ink did not render in stable landscape")
        if let landscape { attach(landscape, name: "Landscape with rotated cropped page ink") }
        app.buttons["reader.previous"].tap()
        XCTAssertEqual(position.label, "Page 2 of 4")
    }

    func testColdLandscapeCrop() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-ui-fixture"]
        XCUIDevice.shared.orientation = .landscapeLeft
        defer { XCUIDevice.shared.orientation = .portrait }
        app.launch()
        let position = app.staticTexts["reader.position"]
        XCTAssertTrue(position.waitForExistence(timeout: 15), app.debugDescription)
        app.buttons["reader.next"].tap()
        app.buttons["reader.next"].tap()
        XCTAssertEqual(position.label, "Page 3 of 4")
        XCTAssertTrue(app.staticTexts["reader.pageLabel"].label.contains("重複"))
        let landscape = waitForInk(in: app, landscape: true) { r, g, b in
            r < 90 && g > 105 && b < 120
        }
        XCTAssertNotNil(landscape, "Cold landscape did not show the rotated cropped page")
        if let landscape { attach(landscape, name: "Cold landscape cropped page") }
    }

    func testBackRestoresPannedZoomedReadingLocation() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-ui-fixture"]
        XCUIDevice.shared.orientation = .portrait
        app.launch()
        let position = app.staticTexts["reader.position"]
        XCTAssertTrue(position.waitForExistence(timeout: 15), app.debugDescription)
        let scroll = app.scrollViews["reader.scrollView"]
        XCTAssertTrue(scroll.exists)
        scroll.pinch(withScale: 2, velocity: 1)
        for _ in 0..<3 { scroll.swipeUp() }
        for _ in 0..<2 { scroll.swipeLeft() }
        let lowerLink = app.descendants(matching: .any)["reader.internalLink.2"]
        XCTAssertTrue(lowerLink.isHittable, "The lower link must be visibly reachable after pan")
        let orange: (UInt8, UInt8, UInt8) -> Bool = { r, g, b in
            r > 180 && g > 60 && g < 150 && b < 80
        }
        guard let before = waitForInk(in: app, landscape: false, where: orange),
              let beforeBounds = inkBounds(before.image, where: orange) else {
            XCTFail("The source page's orange reading marker was not visible after pan")
            return
        }
        attach(before, name: "Panned zoomed source before link")
        lowerLink.tap()
        XCTAssertEqual(position.label, "Page 4 of 4")
        XCTAssertNotNil(waitForInk(in: app, landscape: false) { r, g, b in
            r > 70 && r < 200 && g < 85 && b > 110
        })
        app.buttons["reader.back"].tap()
        XCTAssertEqual(position.label, "Page 1 of 4")
        guard let after = waitForInk(in: app, landscape: false, where: orange),
              let afterBounds = inkBounds(after.image, where: orange) else {
            XCTFail("Back did not return to the source page's orange reading marker")
            return
        }
        attach(after, name: "Restored panned zoomed source after Back")
        XCTAssertLessThan(abs(beforeBounds.midX - afterBounds.midX), 24)
        XCTAssertLessThan(abs(beforeBounds.midY - afterBounds.midY), 24)
        XCTAssertLessThan(abs(beforeBounds.width - afterBounds.width), 20)
        XCTAssertLessThan(abs(beforeBounds.height - afterBounds.height), 20)
        app.buttons["reader.next"].tap()
        XCTAssertEqual(position.label, "Page 2 of 4")
        app.buttons["reader.back"].tap()
        guard let returned = waitForInk(in: app, landscape: false, where: orange),
              let bounds = inkBounds(returned.image, where: orange) else {
            return XCTFail("Back after Next lost the zoomed reading position")
        }
        XCTAssertLessThan(abs(beforeBounds.midX - bounds.midX), 24)
        XCTAssertLessThan(abs(beforeBounds.midY - bounds.midY), 24)
        XCTAssertLessThan(abs(beforeBounds.width - bounds.width), 20)
    }

    func testBackRestoresRotatedCroppedReadingLocation() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["--reader-ui-fixture"]
        XCUIDevice.shared.orientation = .portrait
        app.launch()
        let position = app.staticTexts["reader.position"]
        XCTAssertTrue(position.waitForExistence(timeout: 15), app.debugDescription)
        app.buttons["reader.next"].tap()
        app.buttons["reader.next"].tap()
        XCTAssertEqual(position.label, "Page 3 of 4")
        let scroll = app.scrollViews["reader.scrollView"]
        scroll.pinch(withScale: 2, velocity: 1)
        scroll.swipeUp()
        scroll.swipeLeft()
        let lowerLink = app.descendants(matching: .any)["reader.internalLink.2"]
        XCTAssertTrue(lowerLink.isHittable, "The cropped rotated page link must be in view")
        let green: (UInt8, UInt8, UInt8) -> Bool = { r, g, b in
            r < 90 && g > 105 && b < 120
        }
        guard let before = waitForInk(in: app, landscape: false, where: green),
              let beforeBounds = inkBounds(before.image, where: green) else {
            XCTFail("The rotated source's green reading marker was not visible")
            return
        }
        attach(before, name: "Rotated cropped source before link")
        lowerLink.tap()
        XCTAssertEqual(position.label, "Page 2 of 4")
        app.buttons["reader.back"].tap()
        XCTAssertEqual(position.label, "Page 3 of 4")
        guard let after = waitForInk(in: app, landscape: false, where: green),
              let afterBounds = inkBounds(after.image, where: green) else {
            XCTFail("Back did not return to the rotated source marker")
            return
        }
        attach(after, name: "Restored rotated cropped source after Back")
        XCTAssertLessThan(abs(beforeBounds.midX - afterBounds.midX), 24)
        XCTAssertLessThan(abs(beforeBounds.midY - afterBounds.midY), 24)
        XCTAssertLessThan(abs(beforeBounds.width - afterBounds.width), 20)
        XCTAssertLessThan(abs(beforeBounds.height - afterBounds.height), 20)
    }
}
