// swift ipad/Tests/make_tape_statement.swift /tmp/ledgerpdf-reader-test.pdf
import AppKit

var paper = CGRect(x: 0, y: 0, width: 612, height: 792)
let url = URL(fileURLWithPath: CommandLine.arguments[1])
let pdf = CGContext(url as CFURL, mediaBox: &paper, nil)!
pdf.beginPDFPage(nil)
NSGraphicsContext.current = NSGraphicsContext(cgContext: pdf, flipped: false)
func label(_ text: String, _ x: CGFloat, _ y: CGFloat, _ size: CGFloat, bold: Bool = false) {
    let font = bold ? NSFont.boldSystemFont(ofSize: size) : NSFont.systemFont(ofSize: size)
    (text as NSString).draw(at: CGPoint(x: x, y: y), withAttributes: [
        .font: font, .foregroundColor: NSColor(red: 0.08, green: 0.19, blue: 0.29, alpha: 1)
    ])
}
label("NORTH COVE    /    SYNTHETIC STATEMENT", 46, 726, 12, bold: true)
label("Supply purchases", 46, 660, 30, bold: true)
label("December 2026    •    Activity in USD", 46, 634, 14)
let items = [("DATE", "DESCRIPTION", "AMOUNT"), ("Dec 04", "Paper and envelopes", "125.50"),
             ("Dec 16", "Ink and toner", "124.50"), ("", "Statement total", "250.00")]
for (index, row) in items.enumerated() {
    let y = CGFloat(555 - 48 * index)
    pdf.setFillColor(CGColor(gray: 0.88, alpha: 1))
    pdf.fill(CGRect(x: 46, y: y - 14, width: 520, height: 1))
    for (x, text) in [(46, row.0), (160, row.1), (490, row.2)] {
        label(text, CGFloat(x), y, index == 0 ? 12 : 16, bold: index == 0 || index == 3)
    }
}
label("For prototype testing only", 46, 68, 12)
pdf.endPDFPage()
if CommandLine.arguments.contains("--replacement") {
    pdf.beginPDFPage(nil)
    label("Replacement statement · page two", 46, 660, 22, bold: true)
    pdf.endPDFPage()
}
pdf.closePDF()
