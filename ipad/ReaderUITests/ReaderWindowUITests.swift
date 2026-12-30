import XCTest

final class ReaderWindowUITests: XCTestCase {
    func testTwoAttachedScenesKeepSeparateReaders() throws {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeLeft
        let app = XCUIApplication()
        app.launchArguments = ["--reader-tape-gates", "--reader-window-gates"]
        app.launch()
        let active = NSPredicate(format: "identifier == %@ AND value != %@", "gate.window", "inactive")
        var reader: XCUIElement { app.windows.containing(active).firstMatch }
        var switcher: XCUIElement { reader.buttons["gate.window"].firstMatch }
        var position: XCUIElement { reader.descendants(matching: .any)["reader.position"].firstMatch }
        var tape: XCUIElement { reader.buttons["reader.tape"].firstMatch }
        var field: XCUIElement { reader.textFields["tape.input"].firstMatch }
        var total: XCUIElement { reader.staticTexts["tape.total"].firstMatch }

        func expect(_ getElement: @autoclosure () -> XCUIElement, _ key: String, _ value: String) {
            let deadline = Date().addingTimeInterval(18)
            var observed = ""
            repeat {
                let element = getElement()
                if element.exists {
                    let current = key == "label" ? element.label : (element.value as? String ?? "")
                    if current != observed {
                        print("Scene test", key, "observed", current, "expected", value)
                        observed = current
                    }
                    if current == value { return }
                }
                RunLoop.current.run(until: Date().addingTimeInterval(0.15))
            } while Date() < deadline
            print(app.debugDescription)
            XCTFail("Expected \(key) \(value), observed \(observed)")
        }
        func enter(_ amount: String, pending: String) {
            tape.tap()
            XCTAssertEqual(total.label, "—")
            field.tap()
            field.typeText(amount)
            reader.buttons["tape.submit"].firstMatch.tap()
            field.typeText(pending)
            expect(total, "label", amount)
            expect(field, "value", pending)
        }
        expect(position, "label", "Page 1 of 1")
        let first = try XCTUnwrap(switcher.value as? String)
        XCTAssertFalse(first.isEmpty || first.contains("|"))
        enter("10.00", pending: "3.25")
        switcher.tap()
        let attached = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == true AND value ENDSWITH %@", "|" + first),
            object: switcher)
        wait(for: [attached], timeout: 20)
        let ids = try XCTUnwrap(switcher.value as? String).components(separatedBy: "|")
        XCTAssertEqual(ids.count, 2)
        XCTAssertNotEqual(ids[0], first)
        XCTAssertEqual(ids[1], first)
        let second = ids[0]
        expect(position, "label", "Page 1 of 1")
        reader.buttons["gate.replace"].firstMatch.tap()
        expect(position, "label", "Page 1 of 2")
        reader.buttons["reader.next"].firstMatch.tap()
        expect(position, "label", "Page 2 of 2")
        enter("21.50", pending: "4.75")
        func returnToFirst() {
            switcher.tap()
            expect(switcher, "value", first + "|" + second)
            expect(position, "label", "Page 1 of 1")
            expect(total, "label", "10.00")
            expect(field, "value", "3.25")
        }
        returnToFirst()
        switcher.tap()
        expect(switcher, "value", second + "|" + first)
        expect(position, "label", "Page 2 of 2")
        expect(total, "label", "21.50")
        expect(field, "value", "4.75")
        let replace = reader.buttons["gate.first"].firstMatch
        replace.tap()
        app.buttons["Keep current PDF"].tap()
        expect(position, "label", "Page 2 of 2")
        expect(total, "label", "21.50")
        expect(field, "value", "4.75")
        replace.tap()
        app.buttons["Discard and open"].tap()
        expect(position, "label", "Page 1 of 1")
        tape.tap()
        expect(total, "label", "—")
        let undo = reader.buttons["tape.undo"].firstMatch
        XCTAssertTrue(undo.exists)
        XCTAssertFalse(undo.isEnabled)
        returnToFirst()
    }
}
