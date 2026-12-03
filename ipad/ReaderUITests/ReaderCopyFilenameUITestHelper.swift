import XCTest

// SwiftUI text fields can report their placeholder as `value` when empty.
// Keep clearing and replacement as separate keyboard events so the iPad
// simulator cannot append a new name at an unexpected caret position.
func replaceReaderCopyFilename(_ field: XCUIElement, with filename: String,
                               file: StaticString = #filePath, line: UInt = #line) {
    XCTAssertTrue(field.exists, file: file, line: line)
    let old = field.value as? String ?? ""
    XCTAssertFalse(old.isEmpty, file: file, line: line)
    field.tap()
    field.typeText(XCUIKeyboardKey.end.rawValue)
    field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue,
                          count: old.utf16.count + 2))
    let cleared = XCTNSPredicateExpectation(
        predicate: NSPredicate(format: "value == %@ OR value == %@", "", "New PDF filename"),
        object: field)
    XCTAssertEqual(XCTWaiter.wait(for: [cleared], timeout: 8), .completed,
                   "Filename did not clear: \(field.value ?? "nil")", file: file, line: line)
    field.typeText(filename)
    let updated = XCTNSPredicateExpectation(
        predicate: NSPredicate(format: "value == %@", filename), object: field)
    XCTAssertEqual(XCTWaiter.wait(for: [updated], timeout: 8), .completed,
                   "Filename entry did not persist: \(field.value ?? "nil")", file: file, line: line)
}
