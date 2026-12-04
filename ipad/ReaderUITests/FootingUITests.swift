import XCTest
import UIKit

/// Footing Exceptions from synthetic binders written by
/// `ipad/Tests/make_footing_fixture.py` (the real engine writer). Copy the files
/// into the app's Documents folder first; see ipad/README.md.
final class FootingUITests: XCTestCase {
    private func launch(_ flag: String) -> XCUIApplication {
        XCUIDevice.shared.orientation = .portrait
        let app = XCUIApplication()
        app.launchArguments = [flag]
        app.launch()
        XCTAssertTrue(app.staticTexts["reader.position"].waitForExistence(timeout: 15), app.debugDescription)
        return app
    }

    private func element(_ app: XCUIApplication, _ identifier: String) -> XCUIElement {
        app.descendants(matching: .any)[identifier]
    }

    private func openPanel(_ app: XCUIApplication) {
        let button = app.buttons["reader.footing.open"]
        XCTAssertTrue(button.waitForExistence(timeout: 5), app.debugDescription)
        XCTAssertGreaterThanOrEqual(button.frame.height, 44)
        button.tap()
        XCTAssertTrue(app.otherElements["reader.footing.panel"].waitForExistence(timeout: 10), app.debugDescription)
        XCTAssertTrue(app.staticTexts["reader.footing.status"].waitForExistence(timeout: 10))
    }

    private func status(_ app: XCUIApplication) -> String {
        app.staticTexts["reader.footing.status"].label
    }

    private func waitForPanelToClose(_ app: XCUIApplication) {
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"),
                                             object: app.otherElements["reader.footing.panel"])
        XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 5), .completed)
    }

    private func assertNeverClean(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertFalse(status(app).contains("No saved footing exceptions"), status(app), file: file, line: line)
        XCTAssertFalse(element(app, "reader.footing.clean").exists, file: file, line: line)
    }

    private func attach(_ title: String) {
        let item = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        item.name = title
        item.lifetime = .keepAlways
        add(item)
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
            if (0..<3).contains(where: { abs(Int(before[offset + $0]) - Int(after[offset + $0])) > 40 }) {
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

    func testEligibleBinderListsLiveAndRemovedFindingsAndJumpsByStableID() {
        continueAfterFailure = false
        let app = launch("--reader-footing-fixture")
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
        let scroll = app.scrollViews["reader.scrollView"]
        scroll.pinch(withScale: 2, velocity: 1)
        scroll.swipeUp()
        guard let before = sampledCanvas(app) else { return XCTFail("Could not sample the starting viewport") }

        openPanel(app)
        XCTAssertTrue(status(app).contains("2 saved footing exceptions outstanding"), status(app))
        XCTAssertTrue(status(app).contains("1 on a removed page"), status(app))
        assertNeverClean(app)

        let live = app.buttons["reader.footing.row.fx_1"]
        XCTAssertTrue(live.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertGreaterThanOrEqual(live.frame.height, 44)
        XCTAssertTrue(live.label.contains("Physical page 3 of 4"), live.label)
        XCTAssertTrue(live.label.contains("label T"), "Shares its displayed label with page 1: " + live.label)
        XCTAssertTrue(live.label.contains("$250.00"), live.label)
        XCTAssertTrue(live.label.contains("1 follow-up recorded"), live.label)
        XCTAssertTrue(live.label.contains("Outstanding"), "A follow-up does not close a finding: " + live.label)

        let removed = element(app, "reader.footing.row.fx_2")
        XCTAssertTrue(removed.exists)
        XCTAssertFalse(app.buttons["reader.footing.row.fx_2"].exists, "A removed finding has no action")
        XCTAssertTrue(removed.label.contains("Removed page"), removed.label)
        XCTAssertTrue(removed.label.contains("former page 2"), removed.label)
        XCTAssertTrue(removed.label.contains("label B"), removed.label)
        XCTAssertTrue(removed.label.contains("No jump available"), removed.label)
        XCTAssertTrue(removed.label.contains("still outstanding"), removed.label)
        attach("Footing exceptions: live finding and a distinct removed row")

        // Activating the removed row's area neither moves nor records history.
        removed.tap()
        XCTAssertTrue(app.otherElements["reader.footing.panel"].exists)
        app.buttons["reader.footing.close"].tap()
        waitForPanelToClose(app)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4",
                       "The former page 2 / B must not resolve to the live page 2")
        XCTAssertFalse(app.buttons["reader.back"].isEnabled, "A removed row must not alter history")

        openPanel(app)
        app.buttons["reader.footing.row.fx_1"].tap()
        waitForPanelToClose(app)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 3 of 4")
        XCTAssertTrue(app.buttons["reader.back"].isEnabled)
        app.buttons["reader.back"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
        XCTAssertLessThan(waitForRestoredCanvas(app, comparedWith: before), 48 * 48 / 5,
                          "Back must restore the actual zoom and pan")
    }

    func testValidEmptyRegisterIsTheOnlyCleanConclusion() {
        continueAfterFailure = false
        let app = launch("--reader-footing-empty-fixture")
        openPanel(app)
        XCTAssertTrue(status(app).contains("No saved footing exceptions"), status(app))
        XCTAssertTrue(element(app, "reader.footing.clean").waitForExistence(timeout: 5))
        XCTAssertFalse(element(app, "reader.footing.declined").exists)
        attach("Verified empty register")
    }

    func testOmittedRegisterDeclinesInsteadOfReportingClean() {
        continueAfterFailure = false
        let app = launch("--reader-footing-omitted-fixture")
        openPanel(app)
        XCTAssertTrue(status(app).contains("Cannot confirm"), status(app))
        XCTAssertTrue(element(app, "reader.footing.declined").waitForExistence(timeout: 5))
        assertNeverClean(app)
    }

    func testCorruptCarriersDeclineAndNeverReportClean() {
        continueAfterFailure = false
        let app = launch("--reader-footing-corrupt-fixture")
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4", "The PDF still opens normally")
        openPanel(app)
        XCTAssertTrue(status(app).contains("Cannot confirm"), status(app))
        XCTAssertTrue(element(app, "reader.footing.declined").waitForExistence(timeout: 5))
        let notices = element(app, "reader.footing.notices")
        XCTAssertTrue(notices.exists)
        XCTAssertTrue(notices.label.contains("document copy") && notices.label.contains("page copy"), notices.label)
        assertNeverClean(app)
    }

    func testSurvivingAnchorRecoversTheRegisterWhenTheOtherCopyIsDamaged() {
        continueAfterFailure = false
        let app = launch("--reader-footing-fallback-fixture")
        openPanel(app)
        XCTAssertTrue(status(app).contains("2 saved footing exceptions outstanding"), status(app))
        XCTAssertTrue(element(app, "reader.footing.notices").label.contains("document copy"))
        XCTAssertTrue(app.buttons["reader.footing.row.fx_1"].waitForExistence(timeout: 8))
        app.buttons["reader.footing.row.fx_1"].tap()
        waitForPanelToClose(app)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 3 of 4")
    }

    func testDisagreeingCopiesDeclineWithoutJumps() {
        continueAfterFailure = false
        let app = launch("--reader-footing-conflict-fixture")
        openPanel(app)
        XCTAssertTrue(status(app).contains("Cannot confirm"), status(app))
        XCTAssertTrue(element(app, "reader.footing.notices").label.contains("disagree"))
        XCTAssertFalse(app.buttons["reader.footing.row.fx_1"].exists)
        assertNeverClean(app)
    }

    func testChangedPageGeometryKeepsFindingsButOffersNoJump() {
        continueAfterFailure = false
        let app = launch("--reader-footing-geometry-fixture")
        openPanel(app)
        XCTAssertTrue(status(app).contains("2 saved footing exceptions outstanding"), status(app))
        let row = element(app, "reader.footing.row.fx_1")
        XCTAssertTrue(row.waitForExistence(timeout: 8))
        XCTAssertFalse(app.buttons["reader.footing.row.fx_1"].exists, "No guessed location")
        XCTAssertTrue(row.label.contains("Jump unavailable"), row.label)
        XCTAssertTrue(element(app, "reader.footing.notices").label.contains("no longer match"))
        row.tap()
        XCTAssertTrue(app.otherElements["reader.footing.panel"].exists)
        app.buttons["reader.footing.close"].tap()
        waitForPanelToClose(app)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
    }

    func testOrdinaryPDFOpensNormallyAndOffersNoFootingConclusion() {
        continueAfterFailure = false
        let app = launch("--reader-footing-ordinary-fixture")
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 1 of 4")
        app.buttons["reader.next"].tap()
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 2 of 4")
        openPanel(app)
        XCTAssertTrue(status(app).contains("no saved LedgerPDF binder session"), status(app))
        XCTAssertTrue(element(app, "reader.footing.none").waitForExistence(timeout: 5))
        assertNeverClean(app)
        app.buttons["reader.footing.close"].tap()
        waitForPanelToClose(app)
        XCTAssertEqual(app.staticTexts["reader.position"].label, "Page 2 of 4")
    }
}
