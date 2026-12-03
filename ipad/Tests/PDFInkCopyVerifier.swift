import Foundation
import CoreGraphics
import PDFKit
import AppKit

@main
struct PDFInkCopyVerifier {
    static func main() throws {
        let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let source = try Data(contentsOf: folder.appendingPathComponent("ledgerpdf-ink-test.pdf"))
        let cases: [(Int, String, [[CGPoint]])] = [
            (0, "inked-0.pdf", [
                [CGPoint(x: 100, y: 450), CGPoint(x: 137, y: 470),
                 CGPoint(x: 185, y: 445), CGPoint(x: 210, y: 480)],
                [CGPoint(x: 310, y: 420), CGPoint(x: 335, y: 440),
                 CGPoint(x: 375, y: 425)]]),
            (1, "inked-90.pdf", [[CGPoint(x: 110, y: 470),
                                   CGPoint(x: 155, y: 490),
                                   CGPoint(x: 195, y: 455)]]),
            (2, "inked-270.pdf", [[CGPoint(x: 120, y: 470),
                                    CGPoint(x: 180, y: 505),
                                    CGPoint(x: 225, y: 465)]])
        ]
        for (index, filename, strokes) in cases {
            let result = try PDFInkCopy.make(snapshot: source, pageIndex: index,
                                              strokes: strokes)
            precondition(result.data.starts(with: source))
            precondition(result.sourceSHA256 != result.outputSHA256)
            precondition(result.annotationID.hasPrefix("wpt-ink-"))
            precondition(result.strokes == strokes)
            try result.data.write(to: folder.appendingPathComponent(filename))
            let saved = PDFDocument(data: result.data)!
            let old = PDFDocument(data: source)!
            precondition(saved.pageCount == old.pageCount)
            for pageIndex in 0..<saved.pageCount {
                let page = saved.page(at: pageIndex)!
                let prior = old.page(at: pageIndex)!
                precondition(page.string == prior.string)
                precondition(page.rotation == prior.rotation)
                precondition(page.bounds(for: .cropBox) == prior.bounds(for: .cropBox))
                precondition(page.annotations.count == prior.annotations.count +
                             (pageIndex == index ? 1 : 0))
                if pageIndex == index {
                    let match = page.annotations.filter {
                        $0.type == "Ink" &&
                        ($0.value(forAnnotationKey: .name) as? String) == result.annotationID
                    }
                    precondition(match.count == 1)
                    precondition(match[0].bounds == result.rect)
                    precondition((match[0].contents ?? "").isEmpty)
                }
            }
            for (tag, bytes) in [("before", source), ("after", result.data)] {
                let document = PDFDocument(data: bytes)!
                let page = document.page(at: index)!
                let crop = page.bounds(for: .cropBox)
                let dimensions = page.rotation % 180 == 0 ? crop.size :
                    CGSize(width: crop.height, height: crop.width)
                let image = page.thumbnail(of: dimensions, for: .cropBox)
                try image.tiffRepresentation!.write(to: folder.appendingPathComponent(
                    "pdfkit-\(filename)-\(tag).tiff"))
            }
        }

        let asymmetric = [[CGPoint(x: 100, y: 450), CGPoint(x: 137, y: 470),
                           CGPoint(x: 185, y: 445), CGPoint(x: 210, y: 480)]]
        for (sourceName, outputName) in [
            ("ink-180-source.pdf", "inked-180.pdf"),
            ("ink-mirror-source.pdf", "inked-mirror.pdf")
        ] {
            let fixture = try Data(contentsOf: folder.appendingPathComponent(sourceName))
            let result = try PDFInkCopy.make(snapshot: fixture, pageIndex: 0,
                                              strokes: asymmetric)
            try result.data.write(to: folder.appendingPathComponent(outputName))
            for (tag, bytes) in [("before", fixture), ("after", result.data)] {
                let document = PDFDocument(data: bytes)!
                let page = document.page(at: 0)!
                let crop = page.bounds(for: .cropBox)
                let image = page.thumbnail(of: crop.size, for: .cropBox)
                try image.tiffRepresentation!.write(to: folder.appendingPathComponent(
                    "pdfkit-\(outputName)-\(tag).tiff"))
            }
        }

        let invalid: [[[CGPoint]]] = [
            [], Array(repeating: [CGPoint(x: 100, y: 400), CGPoint(x: 110, y: 410)], count: 25),
            [[CGPoint(x: 100, y: 400)]],
            [[CGPoint(x: 100, y: 400), CGPoint(x: 100, y: 400)]],
            [[CGPoint(x: 100, y: 400), CGPoint(x: 101, y: 400)]],
            [[CGPoint(x: 0, y: 400), CGPoint(x: 10, y: 410)]],
            [[CGPoint(x: CGFloat.nan, y: 400), CGPoint(x: 110, y: 410)]],
            [[CGPoint(x: 100, y: 400), CGPoint(x: 110, y: 410)],
             [CGPoint(x: 100, y: 400), CGPoint(x: 110, y: 410)]],
            [[CGPoint(x: 100, y: 400), CGPoint(x: 110, y: 410)],
             [CGPoint(x: 110, y: 410), CGPoint(x: 100, y: 400)]],
            [Array(repeating: CGPoint(x: 100, y: 400), count: 2049)]
        ]
        for (number, strokes) in invalid.enumerated() {
            do {
                _ = try PDFInkCopy.make(snapshot: source, pageIndex: 0, strokes: strokes)
                preconditionFailure("accepted invalid ink #\(number)")
            } catch PDFNoteCopyError.invalidInk { }
        }
        var tooManyPoints: [[CGPoint]] = []
        for row in 0..<24 {
            var points: [CGPoint] = []
            for column in 0..<342 {
                let x = 100.0 + Double(column) * 0.1
                let y = 200.0 + Double(row) * 3.0 + Double(column) * 0.001
                points.append(CGPoint(x: x, y: y))
            }
            tooManyPoints.append(points)
        }
        do {
            _ = try PDFInkCopy.make(snapshot: source, pageIndex: 0,
                                    strokes: tooManyPoints)
            preconditionFailure("accepted more than 8192 points")
        } catch PDFNoteCopyError.invalidInk { }
        let boundary = try PDFInkCopy.make(snapshot: source, pageIndex: 0,
            strokes: [[CGPoint(x: 1, y: 1), CGPoint(x: 12, y: 12)]])
        precondition(boundary.rect.minX == 0 && boundary.rect.minY == 0)
        do {
            _ = try PDFInkCopy.make(snapshot: source, pageIndex: 1,
                strokes: [[CGPoint(x: 50.5, y: 200), CGPoint(x: 62, y: 220)]])
            preconditionFailure("accepted a cropped stroke cap")
        } catch PDFNoteCopyError.invalidInk { }
        let archival = try Data(contentsOf: folder.appendingPathComponent("ink-output-intent.pdf"))
        do {
            _ = try PDFInkCopy.make(snapshot: archival, pageIndex: 0,
                strokes: [[CGPoint(x: 100, y: 400), CGPoint(x: 110, y: 410)]])
            preconditionFailure("accepted output-intent PDF")
        } catch PDFNoteCopyError.unsupported { }
        do {
            _ = try PDFInkCopy.make(snapshot: source, pageIndex: 3,
                strokes: cases[0].2)
            preconditionFailure("accepted missing page")
        } catch PDFNoteCopyError.invalidPage { }
        print("PDFInkCopy native model: PASS")
    }
}
