import Foundation
import CoreGraphics
import PDFKit
import AppKit

@main
struct PDFHighlightCopyVerifier {
    static func main() throws {
        let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let source = try Data(contentsOf: folder.appendingPathComponent("highlight-source.pdf"))
        let lines = [CGRect(x: 90, y: 596, width: 210, height: 20),
                     CGRect(x: 90, y: 556, width: 210, height: 20)]
        let first = try PDFHighlightCopy.make(snapshot: source, pageIndex: 0, lineRects: lines)
        precondition(first.data.starts(with: source))
        precondition(first.sourceSHA256 != first.outputSHA256)
        precondition(first.annotationID.hasPrefix("wpt-highlight-"))
        precondition(first.lineRects == lines)
        try first.data.write(to: folder.appendingPathComponent("highlighted.pdf"))
        let reopened = PDFDocument(data: first.data)!
        let found = reopened.page(at: 0)!.annotations.filter {
            ($0.value(forAnnotationKey: .name) as? String) == first.annotationID
        }
        precondition(found.count == 1 && found[0].type == "Highlight")
        precondition(found[0].bounds == CGRect(x: 90, y: 556, width: 210, height: 60))
        precondition((found[0].contents ?? "").isEmpty)
        precondition(reopened.page(at: 0)!.annotations.count == 2)
        precondition(reopened.page(at: 1)!.annotations.isEmpty)

        for (index, name) in [(1, "rotated-90.pdf"), (2, "rotated-270.pdf")] {
            let rect = CGRect(x: 95, y: 594, width: 190, height: 24)
            let made = try PDFHighlightCopy.make(snapshot: source, pageIndex: index,
                                                  lineRects: [rect])
            try made.data.write(to: folder.appendingPathComponent(name))
            let saved = PDFDocument(data: made.data)!
            precondition(saved.page(at: index)!.annotations.last?.type == "Highlight")
            precondition(saved.page(at: index)!.annotations.last?.bounds == rect)
        }
        for (index, name) in [(0, "highlighted.pdf"),
                              (1, "rotated-90.pdf"), (2, "rotated-270.pdf")] {
            let selected = try Data(contentsOf: folder.appendingPathComponent(name))
            for (tag, bytes) in [("before", source), ("after", selected)] {
                let document = PDFDocument(data: bytes)!
                let page = document.page(at: index)!
                let crop = page.bounds(for: .cropBox)
                let dimensions = page.rotation % 180 == 0 ? crop.size :
                    CGSize(width: crop.height, height: crop.width)
                let image = page.thumbnail(of: dimensions, for: .cropBox)
                try image.tiffRepresentation!.write(to: folder.appendingPathComponent(
                    "pdfkit-\(name)-\(tag).tiff"))
            }
        }
        let noted = try PDFNoteCopy.make(snapshot: source, pageIndex: 0,
                                        point: CGPoint(x: 400, y: 450), contents: "Ordinary note")
        try noted.data.write(to: folder.appendingPathComponent("noted.pdf"))
        precondition(PDFDocument(data: noted.data)!.page(at: 0)!.annotations.last?.type == "Text")
        let overlapping = try PDFHighlightCopy.make(snapshot: source, pageIndex: 0,
            lineRects: [CGRect(x: 90, y: 500, width: 100, height: 20),
                        CGRect(x: 140, y: 500, width: 100, height: 20)])
        try overlapping.data.write(to: folder.appendingPathComponent("overlap.pdf"))
        let outputIntent = try Data(contentsOf: folder.appendingPathComponent("output-intent.pdf"))
        do {
            _ = try PDFHighlightCopy.make(snapshot: outputIntent, pageIndex: 0,
                                          lineRects: [lines[0]])
            preconditionFailure("accepted a transparency-incompatible output-intent PDF")
        } catch PDFNoteCopyError.unsupported { }

        if CommandLine.arguments.count > 2 {
            let uiSource = try Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[2]))
            let uiCopy = try PDFHighlightCopy.make(snapshot: uiSource, pageIndex: 0,
                lineRects: [CGRect(x: 80, y: 697, width: 210, height: 22)])
            precondition(uiCopy.data.starts(with: uiSource))
            try uiCopy.data.write(to: folder.appendingPathComponent("ui-highlighted.pdf"))
        }

        let invalid: [[CGRect]] = [
            [], Array(repeating: lines[0], count: 33), [lines[0], lines[0]],
            [CGRect(x: 90, y: 600, width: 0, height: 20)],
            [CGRect(x: 90, y: 600, width: 10, height: -1)],
            [CGRect(x: -1, y: 600, width: 20, height: 20)],
            [CGRect(x: CGFloat.nan, y: 600, width: 20, height: 20)]
        ]
        for (index, bad) in invalid.enumerated() {
            do {
                _ = try PDFHighlightCopy.make(snapshot: source, pageIndex: 0, lineRects: bad)
                preconditionFailure("accepted invalid highlight geometry #\(index)")
            } catch PDFNoteCopyError.invalidHighlight { }
        }
        do {
            _ = try PDFHighlightCopy.make(snapshot: source, pageIndex: 3, lineRects: [lines[0]])
            preconditionFailure("accepted missing page")
        } catch PDFNoteCopyError.invalidPage { }
        print("PDFHighlightCopy native model: PASS")
    }
}
