import Foundation
import CoreGraphics
import PDFKit
#if canImport(AppKit)
import AppKit
#endif

@main
struct LocalPDFVerifier {
    static func main() throws {
        precondition(CommandLine.arguments.count >= 2, "Pass the generated synthetic fixture")
        let fixture = URL(fileURLWithPath: CommandLine.arguments[1])
        let reader = try LocalPDF.open(url: fixture)
        let labelReader = try LocalPDF.open(url: fixture)
        let labelIndex = try ReaderPageLabelIndex.read(snapshot: Data(contentsOf: fixture),
                                                      sourceSHA256: labelReader.sourceSHA256)
        let duplicate = labelIndex.matches("重複", blanksOnly: false)
        precondition(duplicate.map(\.pageIndex) == [1, 2])
        let beforeLabels = NavigationViewport(pageIndex: 0, center: CGPoint(x: 75, y: 200), relativeZoom: 2)
        let stale = ReaderPageLabelIndex(sourceSHA256: "another PDF", pageCount: labelIndex.pageCount,
                                         visited: labelIndex.visited, omitted: 0, hasOriginalLabels: true,
                                         rows: labelIndex.rows)
        precondition(labelReader.go(toLabel: duplicate[1], in: stale, from: beforeLabels) == nil)
        precondition(labelReader.go(toLabel: ReaderPageLabel(pageIndex: 3, label: duplicate[1].label),
                               in: labelIndex, from: beforeLabels) == nil)
        precondition(!labelReader.canGoBack)
        precondition(labelReader.go(toLabel: duplicate[1], in: labelIndex, from: beforeLabels)?.pageIndex == 2)
        precondition(labelReader.back()?.anchor == .viewport(center: beforeLabels.center, relativeZoom: 2))
        precondition(reader.pageCount == 4)
        precondition((0..<4).compactMap { reader.page(at: $0)?.label } ==
                     ["", "重複", "重複", "WP-0007"])
        precondition(reader.page(at: -1) == nil && reader.page(at: 4) == nil)
        let cropped = reader.page(at: 2)!
        precondition(cropped.rotation == 90)
        precondition(cropped.cropBox == CGRect(x: 50, y: 100, width: 450, height: 600))
        let rotatedLink = reader.internalLinks(on: 2)
        precondition(rotatedLink.count == 2)
        precondition(rotatedLink[0].rect == CGRect(x: 50, y: 120, width: 50, height: 30))
        precondition(rotatedLink[0].targetPageIndex == 1 &&
                     rotatedLink[0].targetPoint == CGPoint(x: 120, y: 400))
        precondition(rotatedLink[0].targetAnchor == .xyz(left: 120, top: 400))
        precondition(rotatedLink[1].targetPageIndex == 1)
        let links = reader.internalLinks(on: 0)
        precondition(links.count == 2, "URI and Launch links must not be actionable")
        let originalAnnotations = reader.document.page(at: 0)!.annotations
        precondition(originalAnnotations[1].action == nil && originalAnnotations[1].url == nil &&
                     originalAnnotations[2].action == nil && originalAnnotations[2].url == nil,
                     "external PDF actions remained in the in-memory drawing document")
        let link = links[0]
        precondition(links[1].rect == CGRect(x: 430, y: 120, width: 120, height: 35))
        precondition(link.rect == CGRect(x: 64, y: 620, width: 196, height: 30))
        precondition(link.rect.contains(CGPoint(x: 100, y: 635)))
        precondition(link.targetPageIndex == 3 && link.targetPoint == CGPoint(x: 540, y: 90))
        precondition(link.targetAnchor == .xyz(left: 540, top: 90))
        precondition(!reader.canGoBack && reader.currentPageIndex == 0)
        precondition(reader.go(to: link) == NavigationTarget(pageIndex: 3, point: CGPoint(x: 540, y: 90)))
        precondition(reader.canGoBack && reader.currentPageIndex == 3)
        precondition(reader.back() == NavigationTarget(pageIndex: 0, point: nil))
        precondition(!reader.canGoBack && reader.back() == nil)
        precondition(reader.go(toPage: 2)?.pageIndex == 2)
        precondition(reader.go(toPage: 99) == nil && reader.currentPageIndex == 2)
        precondition(reader.back()?.pageIndex == 0)
        let reading = NavigationViewport(pageIndex: 0, center: CGPoint(x: 480, y: 130),
                                         relativeZoom: 2.25)
        precondition(reader.go(to: links[1], from: reading).pageIndex == 3)
        precondition(reader.back() == NavigationTarget(
            pageIndex: 0, anchor: .viewport(center: reading.center,
                                            relativeZoom: reading.relativeZoom),
            point: reading.center), "Back discarded the measured reading viewport")
        let restored = reader.currentTarget
        precondition(reader.go(to: link, from: NavigationViewport(
            pageIndex: 3, center: reading.center, relativeZoom: 2.25)).pageIndex == 3)
        precondition(reader.back() == restored,
                     "A stale page viewport was accepted for Back history")
        precondition(reader.go(toPage: 1, from: reading)?.pageIndex == 1)
        precondition(reader.back() == restored,
                     "Previous or Next navigation discarded the reading viewport")
        let edge = NavigationViewport(pageIndex: 0, center: CGPoint(x: 612, y: 792),
                                      relativeZoom: 1)
        precondition(reader.go(to: link, from: edge).pageIndex == 3)
        precondition(reader.back()?.anchor == .viewport(center: edge.center,
                                                        relativeZoom: edge.relativeZoom),
                     "A visible page-edge viewport was dropped")
        for ratio: CGFloat in [0.05, 64] {
            let measured = NavigationViewport(pageIndex: 0, center: reading.center,
                                               relativeZoom: ratio)
            precondition(reader.go(toPage: 1, from: measured)?.pageIndex == 1)
            precondition(reader.back()?.anchor == .viewport(center: reading.center, relativeZoom: ratio))
        }

        #if canImport(AppKit)
        let image = reader.document.page(at: 1)!.thumbnail(
            of: CGSize(width: 612, height: 792), for: .cropBox)
        // A display profile can shift even a pure PDF red above the raw
        // green-channel cutoff. Compare the real thumbnail with a separate
        // DeviceRGB control, then apply the original limits in fixed sRGB.
        let thumbnail = NSBitmapImageRep(data: image.tiffRepresentation!)!
        let control = PDFDocument(url: URL(fileURLWithPath: fixture.path + ".red.pdf"))!
        let swatch = control.page(at: 0)!.thumbnail(of: CGSize(width: 612, height: 792), for: .cropBox)
        let reference = NSBitmapImageRep(data: swatch.tiffRepresentation!)!
        for x in [200, 320, 375] {
            let actual = thumbnail.colorAt(x: x, y: 182)!.usingColorSpace(.sRGB)!
            let expected = reference.colorAt(x: x, y: 182)!.usingColorSpace(.sRGB)!
            precondition(abs(actual.redComponent - expected.redComponent) < 0.02 &&
                         abs(actual.greenComponent - expected.greenComponent) < 0.02 &&
                         abs(actual.blueComponent - expected.blueComponent) < 0.02,
                         "Saved thumbnail differs from its independent color control at \(x)")
        }
        let context = CGContext(data: nil, width: 612, height: 792, bitsPerComponent: 8,
                                bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.setFillColor(gray: 1, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: 612, height: 792))
        reader.document.page(at: 1)!.draw(with: .cropBox, to: context)
        let bitmap = NSBitmapImageRep(cgImage: context.makeImage()!)
        let ink = bitmap.colorAt(x: 320, y: 182)!.usingColorSpace(.sRGB)!
        let blank = bitmap.colorAt(x: 200, y: 182)!.usingColorSpace(.sRGB)!
        precondition(ink.redComponent > 0.8 && ink.greenComponent < 0.3 &&
                     blank.greenComponent > 0.9,
                     "PDFKit thumbnail omitted the saved red stamp appearance")
        let savedInk = bitmap.colorAt(x: 375, y: 182)!.usingColorSpace(.sRGB)!
        precondition(savedInk.redComponent > 0.8 && savedInk.greenComponent < 0.3,
                     "PDFKit thumbnail omitted the saved native Ink appearance")
        #endif

        let copy = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".pdf")
        defer { try? FileManager.default.removeItem(at: copy) }
        try FileManager.default.copyItem(at: fixture, to: copy)
        let immutable = try LocalPDF.open(url: copy)
        try Data("changed on disk".utf8).write(to: copy)
        precondition(immutable.pageCount == 4 && immutable.page(at: 1)?.label == "重複")
        precondition(immutable.document.page(at: 1)!.annotations.contains { $0.type == "Ink" },
                     "opening a saved copy discarded native Ink")

        let partial = try LocalPDF.open(url: URL(fileURLWithPath: fixture.path + ".partial.pdf"))
        let anchors = partial.internalLinks(on: 0)
        precondition(anchors.count == 4, "partial XYZ or one-axis Fit link was discarded")
        precondition(anchors[0].rect == CGRect(x: 64, y: 620, width: 196, height: 30),
                     "a reversed /Rect was not normalized")
        precondition(anchors.map(\.targetAnchor) == [.xyz(left: nil, top: 410),
                                                      .xyz(left: 180, top: nil),
                                                      .fitHorizontal(top: 540),
                                                      .fitVertical(left: 120)])
        precondition(anchors[0].targetPoint == CGPoint(x: 306, y: 410) &&
                     anchors[1].targetPoint == CGPoint(x: 180, y: 396),
                     "partial XYZ lost its present coordinate")
        precondition(partial.go(to: anchors[0]).anchor == .xyz(left: nil, top: 410))
        precondition(partial.back()?.pageIndex == 0)

        let named = try LocalPDF.open(url: URL(fileURLWithPath: fixture.path + ".named.pdf"))
        precondition(named.internalLinks(on: 0).map(\.targetAnchor) ==
                     [.fitRect(CGRect(x: 70, y: 300, width: 110, height: 170))],
                     "local /Names /Dests did not resolve")
        let legacyNamed = try LocalPDF.open(url: URL(fileURLWithPath: fixture.path + ".legacy-named.pdf"))
        precondition(legacyNamed.internalLinks(on: 0).map(\.targetAnchor) ==
                     [.xyz(left: 90, top: 520)], "legacy /Dests did not resolve")
        let compressedLegacy = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".compressed-legacy.pdf"))
        precondition(compressedLegacy.pageCount == 4 && compressedLegacy.internalLinks(on: 0).isEmpty,
                     "A hidden escaped-NUL object-stream name was misrouted to a C-string prefix")
        let compressedExplicit = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".compressed-explicit.pdf"))
        precondition(compressedExplicit.pageCount == 4 &&
                     compressedExplicit.internalLinks(on: 0).count == 2,
                     "Object-stream PDF lost ordinary explicit links")
        let compressedTree = try LocalPDF.open(url: URL(fileURLWithPath:
            fixture.path + ".compressed-name-tree.pdf"))
        precondition(compressedTree.internalLinks(on: 0).count == 1,
                     "Object-stream PDF lost byte-string name-tree links")
        do {
            _ = try LocalPDF.open(url: URL(fileURLWithPath:
                fixture.path + ".compressed-legacy-open.pdf"))
            preconditionFailure("Ambiguous compressed legacy startup action was accepted")
        } catch LocalPDFError.unsafePDFAction { /* expected */ }

        _ = try LocalPDF.open(url: URL(fileURLWithPath: fixture.path + ".open-array.pdf"))
        _ = try LocalPDF.open(url: URL(fileURLWithPath: fixture.path + ".open-goto.pdf"))
        do {
            _ = try LocalPDF.open(url: URL(fileURLWithPath: fixture.path + ".remote-open.pdf"))
            preconditionFailure("remote document action was accepted")
        } catch LocalPDFError.unsafePDFAction { /* expected */ }
        do {
            _ = try LocalPDF.open(url: URL(string: "https://example.invalid/never-fetch.pdf")!)
            preconditionFailure("remote URL was accepted")
        } catch LocalPDFError.localFileRequired { /* expected */ }
        do {
            _ = try LocalPDF.open(url: URL(fileURLWithPath: fixture.path + ".scripted.pdf"))
            preconditionFailure("document-level JavaScript was accepted")
        } catch LocalPDFError.unsafePDFAction { /* expected */ }

        let tooLarge = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".pdf")
        defer { try? FileManager.default.removeItem(at: tooLarge) }
        FileManager.default.createFile(atPath: tooLarge.path, contents: nil)
        let file = try FileHandle(forWritingTo: tooLarge)
        try file.truncate(atOffset: UInt64(LocalPDF.maximumBytes) + 1)
        try file.close()
        do {
            _ = try LocalPDF.open(url: tooLarge)
            preconditionFailure("oversized source was accepted")
        } catch LocalPDFError.fileTooLarge { /* expected */ }

        if CommandLine.arguments.count >= 3 {
            // Cross-check against pikepdf/PDFium measurements of the existing
            // four-page desktop workpaper fixture (rotated page 2, three FitR
            // tape evidence links on page 4).
            let desktop = try LocalPDF.open(url: URL(fileURLWithPath: CommandLine.arguments[2]))
            precondition(desktop.pageCount == 4 && desktop.page(at: 1)?.rotation == 90)
            precondition(desktop.page(at: 1)?.cropBox == CGRect(x: 0, y: 0, width: 612, height: 792))
            let evidence = desktop.internalLinks(on: 3)
            precondition(evidence.count == 3)
            precondition(evidence.map(\.targetPageIndex) == [0, 1, 2])
            let center = evidence[0].targetPoint!
            precondition(abs(center.x - 448.67862) < 0.1 && abs(center.y - 593.4654) < 0.1,
                         "FitR target center did not match the PDF destination rectangle")
        }
        print("PASS LocalPDF: immutable snapshot, crop/rotation, partial XYZ/FitR/FitH/FitV, named local links, safe OpenAction, Back, native Ink AP")
    }
}
