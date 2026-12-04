import Foundation
import CoreGraphics
import CryptoKit
import PDFKit
#if canImport(UIKit)
import UIKit
#else
import AppKit
#endif

enum PDFHighlightGeometryError: LocalizedError {
    case staleMatch
    case unsupportedText
    case uncertainGeometry

    var errorDescription: String? {
        switch self {
        case .staleMatch:
            return "This Find result no longer matches the opened PDF. Search again before highlighting."
        case .unsupportedText:
            return "This page, OCR result, or text direction is not supported for exact highlighting."
        case .uncertainGeometry:
            return "The printed characters cannot be located precisely enough to highlight."
        }
    }
}

private final class HighlightPaintState {
    var refused = false
    var count = 0
    var shown = 0
    var graphicsDepth = 0
    var inText = false

    @discardableResult
    func step(_ scanner: CGPDFScannerRef) -> Bool {
        count += 1
        if count > 50_000 || refused {
            refused = true
            CGPDFScannerStop(scanner)
            return false
        }
        return true
    }

    func refuse(_ scanner: CGPDFScannerRef) {
        refused = true
        CGPDFScannerStop(scanner)
    }
}

private func highlightState(_ info: UnsafeMutableRawPointer?) -> HighlightPaintState? {
    info.map { Unmanaged<HighlightPaintState>.fromOpaque($0).takeUnretainedValue() }
}

private func highlightAllowedOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    _ = highlightState(info)?.step(scanner)
}

private func highlightRefusedOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    highlightState(info)?.refuse(scanner)
}

private func highlightSaveOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner) else { return }
    state.graphicsDepth += 1
    if state.graphicsDepth > 32 { state.refuse(scanner) }
}

private func highlightRestoreOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner) else { return }
    state.graphicsDepth -= 1
    if state.graphicsDepth < 0 { state.refuse(scanner) }
}

private func highlightBeginTextOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner) else { return }
    if state.inText { state.refuse(scanner) } else { state.inText = true }
}

private func highlightEndTextOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner) else { return }
    if !state.inText { state.refuse(scanner) } else { state.inText = false }
}

private func highlightShowTextOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner) else { return }
    if !state.inText { state.refuse(scanner) } else { state.shown += 1 }
}

private func highlightTextModeOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner) else { return }
    var mode: CGPDFInteger = -1
    if !CGPDFScannerPopInteger(scanner, &mode) || mode != 0 { state.refuse(scanner) }
}

private func highlightFontOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner), state.inText else { return }
    var size: CGPDFReal = 0
    var name: UnsafePointer<CChar>?
    guard CGPDFScannerPopNumber(scanner, &size), size.isFinite, size > 0,
          CGPDFScannerPopName(scanner, &name), let name,
          let resource = CGPDFContentStreamGetResource(CGPDFScannerGetContentStream(scanner),
                                                       "Font", name) else {
        state.refuse(scanner)
        return
    }
    var font: CGPDFDictionaryRef?
    guard CGPDFObjectGetValue(resource, .dictionary, &font), let font else {
        state.refuse(scanner)
        return
    }
    var subtype: UnsafePointer<CChar>?
    guard CGPDFDictionaryGetName(font, "Subtype", &subtype), let subtype,
          ["Type1", "TrueType", "Type0", "MMType1"].contains(String(cString: subtype)) else {
        state.refuse(scanner)
        return
    }
}

private func highlightGrayOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner) else { return }
    var gray: CGPDFReal = 0
    if !CGPDFScannerPopNumber(scanner, &gray) || !gray.isFinite || gray < 0 || gray > 0.15 {
        state.refuse(scanner)
    }
}

private func highlightRGBOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner) else { return }
    for _ in 0..<3 {
        var channel: CGPDFReal = 0
        if !CGPDFScannerPopNumber(scanner, &channel) || !channel.isFinite ||
            channel < 0 || channel > 0.15 {
            state.refuse(scanner)
            return
        }
    }
}

private func highlightCMYKOperator(_ scanner: CGPDFScannerRef, _ info: UnsafeMutableRawPointer?) {
    guard let state = highlightState(info), state.step(scanner) else { return }
    var black: CGPDFReal = 0
    guard CGPDFScannerPopNumber(scanner, &black), black.isFinite, black >= 0.85,
          black <= 1 else { state.refuse(scanner); return }
    for _ in 0..<3 {
        var channel: CGPDFReal = 0
        if !CGPDFScannerPopNumber(scanner, &channel) || !channel.isFinite ||
            channel < 0 || channel > 0.15 {
            state.refuse(scanner)
            return
        }
    }
}

/// Turns a native Find occurrence into source-page rectangles. The caller's
/// normalized rectangles are consistency evidence only; they never supply
/// coordinates for the annotation writer.
enum PDFHighlightGeometry {
    private static let maxSnapshotBytes = 128 * 1024 * 1024
    private static let maxPageCharacters = 20_000
    private static let maxSelectedCharacters = 256
    private static let maxLines = 4
    private static let edgeTolerance: CGFloat = 0.2

    static func resolve(snapshot: Data, match: OfflineFindMatch,
                        ignoringAnnotationID: String? = nil) throws -> [CGRect] {
        try Task.checkCancellation()
        guard !snapshot.isEmpty, snapshot.count <= maxSnapshotBytes,
              match.physicalPageNumber > 0, match.physicalPageNumber <= 500,
              !match.isSavedOCR, match.lineRects.count > 0,
              match.lineRects.count <= maxLines else {
            throw PDFHighlightGeometryError.unsupportedText
        }
        let digest = SHA256.hash(data: snapshot).map { String(format: "%02x", $0) }.joined()
        let pageIndex = match.physicalPageNumber - 1
        let identity = "pdf-native-find-v1|\(digest)|\(pageIndex)|\(match.utf16Range.location)|\(match.utf16Range.length)"
        let id = SHA256.hash(data: Data(identity.utf8))
            .map { String(format: "%02x", $0) }.joined()
        guard digest == match.sourceSHA256, id == match.id else {
            throw PDFHighlightGeometryError.staleMatch
        }
        guard let document = PDFDocument(data: snapshot), !document.isLocked,
              document.pageCount <= 500, pageIndex < document.pageCount,
              let page = document.page(at: pageIndex) else {
            throw PDFHighlightGeometryError.unsupportedText
        }
        var ocrMarker: CGPDFObjectRef?
        if page.pageRef?.dictionary.map({ CGPDFDictionaryGetObject($0, "WPT_SearchableCopy", &ocrMarker) }) == true {
            throw PDFHighlightGeometryError.unsupportedText
        }
        let rotation = ((page.rotation % 360) + 360) % 360
        let crop = page.bounds(for: .cropBox)
        guard [0, 90, 180, 270].contains(rotation), valid(crop),
              let content = page.string, page.numberOfCharacters <= maxPageCharacters else {
            throw PDFHighlightGeometryError.uncertainGeometry
        }
        let text = content as NSString
        let range = match.utf16Range
        guard text.length <= maxPageCharacters, range.location >= 0,
              range.length > 0, range.length <= maxSelectedCharacters,
              range.location <= text.length - range.length,
              text.substring(with: range) == match.text,
              text.rangeOfComposedCharacterSequence(at: range.location).location == range.location,
              NSMaxRange(text.rangeOfComposedCharacterSequence(at: NSMaxRange(range) - 1)) == NSMaxRange(range),
              match.text.unicodeScalars.allSatisfy({ $0.value == 9 || $0.value == 10 || $0.value == 13 ||
                  (0x20...0x7e).contains($0.value) }),
              let selection = page.selection(for: range),
              let selectedText = selection.string,
              collapse(selectedText) == collapse(match.text),
              match.snippet == expectedSnippet(in: text, around: range) else {
            throw PDFHighlightGeometryError.uncertainGeometry
        }
        try auditPaint(snapshot: snapshot, page: page)
        let lines = selection.selectionsByLine()
        guard !lines.isEmpty, lines.count == match.lineRects.count, lines.count <= maxLines else {
            throw PDFHighlightGeometryError.uncertainGeometry
        }
        var rectangles: [CGRect] = []
        var selectedIndices = Set<Int>()
        var visualLineRects: [CGRect] = []
        for (lineNumber, line) in lines.enumerated() {
            let lineRange = line.range(at: 0, on: page)
            let lineBounds = line.bounds(for: page)
            guard lineRange.location >= range.location,
                  lineRange.length > 0,
                  NSMaxRange(lineRange) <= NSMaxRange(range),
                  valid(lineBounds), inside(lineBounds, crop),
                  let measured = OfflinePDFSearchWorker.visualRect(lineBounds, on: page),
                  near(measured, match.lineRects[lineNumber]) else {
                throw PDFHighlightGeometryError.uncertainGeometry
            }
            var glyphs: [(Int, CGRect, CGRect)] = []
            for index in lineRange.location..<NSMaxRange(lineRange) {
                if index & 255 == 0 { try Task.checkCancellation() }
                let scalar = text.character(at: index)
                if isWhitespace(scalar) { continue }
                // PDFPage.characterBounds(at:) can use a different index after
                // PDFKit inserts line separators into page.string. A one-unit
                // PDFSelection uses the same UTF-16 address space as Find.
                guard let character = page.selection(for: NSRange(location: index, length: 1)),
                      character.string == text.substring(with: NSRange(location: index, length: 1)) else {
                    throw PDFHighlightGeometryError.uncertainGeometry
                }
                let box = character.bounds(for: page)
                guard valid(box), inside(box, crop),
                      let visual = visualRect(box, crop: crop, rotation: rotation) else {
                    throw PDFHighlightGeometryError.uncertainGeometry
                }
                glyphs.append((index, box, visual))
                guard selectedIndices.insert(index).inserted else {
                    throw PDFHighlightGeometryError.uncertainGeometry
                }
            }
            guard glyphs.count >= 2 else { throw PDFHighlightGeometryError.uncertainGeometry }
            let centers = glyphs.map { CGPoint(x: $0.2.midX, y: $0.2.midY) }
            let baselineGlyphs = glyphs.filter {
                isAlphaNumeric(text.character(at: $0.0))
            }
            guard baselineGlyphs.count >= 2 else { throw PDFHighlightGeometryError.uncertainGeometry }
            let baselineCenters = baselineGlyphs.map { $0.2.midY }
            let heights = glyphs.map { $0.2.height }.sorted()
            let widths = glyphs.map { $0.2.width }.sorted()
            let medianHeight = heights[heights.count / 2]
            let medianWidth = widths[widths.count / 2]
            let yDrift = baselineCenters.max()! - baselineCenters.min()!
            guard yDrift <= max(3, medianHeight * 0.35) else {
                throw PDFHighlightGeometryError.unsupportedText
            }
            for index in 1..<glyphs.count {
                let advance = centers[index].x - centers[index - 1].x
                let gap = glyphs[index].2.minX - glyphs[index - 1].2.maxX
                guard advance > 0.1, gap <= max(10, medianWidth * 1.5) else {
                    throw PDFHighlightGeometryError.unsupportedText
                }
            }
            let raw = glyphs.dropFirst().reduce(glyphs[0].1) { $0.union($1.1) }
            let visual = glyphs.dropFirst().reduce(glyphs[0].2) { $0.union($1.2) }
            guard raw.width <= 400, raw.height <= 400,
                  visual.width <= 400, visual.height <= 60,
                  inside(raw, crop) else { throw PDFHighlightGeometryError.uncertainGeometry }
            rectangles.append(raw)
            visualLineRects.append(visual)
        }
        // Every selected visible character must be represented exactly once.
        for index in range.location..<NSMaxRange(range) {
            if index & 255 == 0 { try Task.checkCancellation() }
            let scalar = text.character(at: index)
            if !isWhitespace(scalar),
               !selectedIndices.contains(index) {
                throw PDFHighlightGeometryError.uncertainGeometry
            }
        }
        for index in 1..<visualLineRects.count {
            let prior = visualLineRects[index - 1]
            let next = visualLineRects[index]
            let lineGap = next.minY - prior.maxY
            guard lineGap >= -2, lineGap <= max(24, prior.height * 2),
                  abs(next.minX - prior.minX) <= max(32, prior.height * 2) else {
                throw PDFHighlightGeometryError.unsupportedText
            }
        }
        // A union spanning an unselected glyph is not an exact highlight.
        for index in 0..<text.length where !selectedIndices.contains(index) {
            if index & 255 == 0 { try Task.checkCancellation() }
            let scalar = text.character(at: index)
            if isWhitespace(scalar) { continue }
            guard let character = page.selection(for: NSRange(location: index, length: 1)),
                  character.string == text.substring(with: NSRange(location: index, length: 1)) else {
                throw PDFHighlightGeometryError.uncertainGeometry
            }
            let box = character.bounds(for: page)
            guard valid(box) else { throw PDFHighlightGeometryError.uncertainGeometry }
            if rectangles.contains(where: { selected in
                let overlap = selected.intersection(box)
                return !overlap.isNull &&
                    overlap.width >= min(selected.width, box.width) * 0.25 &&
                    overlap.height >= min(selected.height, box.height) * 0.50
            }) {
                throw PDFHighlightGeometryError.uncertainGeometry
            }
        }
        try auditAnnotations(on: page, rectangles: rectangles,
                             ignoringAnnotationID: ignoringAnnotationID)
        try auditRenderedInk(on: page, glyphs: selectedIndices.sorted(), text: text)
        return rectangles
    }

    private static func expectedSnippet(in text: NSString, around found: NSRange) -> String {
        func lineBreak(_ unit: UInt16) -> Bool {
            unit == 10 || unit == 13 || unit == 0x85 || unit == 0x2028 || unit == 0x2029
        }
        var start = max(0, found.location - 48)
        if start < found.location {
            for index in stride(from: found.location - 1, through: start, by: -1)
                where lineBreak(text.character(at: index)) {
                start = index + 1
                break
            }
        }
        var end = min(text.length, NSMaxRange(found) + 80)
        if NSMaxRange(found) < end {
            for index in NSMaxRange(found)..<end where lineBreak(text.character(at: index)) {
                end = index
                break
            }
        }
        let normalized = text.substring(with: NSRange(location: start, length: end - start))
            .split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return (start > 0 ? "…" : "") + String(normalized.prefix(160)) +
            (end < text.length ? "…" : "")
    }

    /// Admit a deliberately small static paint vocabulary. A page containing
    /// arbitrary graphics, clipping, transparency, optional content, or an
    /// image/Form cannot establish that PDFKit's extracted characters are the
    /// dark glyphs the reader sees. This checks parsed operators, not bytes in
    /// the source stream, and stops at a bounded operator count.
    private static func auditPaint(snapshot: Data, page: PDFPage) throws {
        guard let provider = CGDataProvider(data: snapshot as CFData),
              let document = CGPDFDocument(provider), let catalog = document.catalog,
              let sourcePage = page.pageRef else {
            throw PDFHighlightGeometryError.unsupportedText
        }
        var optionalContent: CGPDFObjectRef?
        guard !CGPDFDictionaryGetObject(catalog, "OCProperties", &optionalContent) else {
            throw PDFHighlightGeometryError.unsupportedText
        }
        if let dictionary = sourcePage.dictionary,
           CGPDFDictionaryGetObject(dictionary, "Group", &optionalContent) ||
           CGPDFDictionaryGetObject(dictionary, "OC", &optionalContent) {
            throw PDFHighlightGeometryError.unsupportedText
        }
        let table = CGPDFOperatorTableCreate()!
        defer { CGPDFOperatorTableRelease(table) }
        for name in ["cm", "TL", "Tm", "Td", "TD", "T*", "Tc", "Tw", "Tz", "Ts"] {
            CGPDFOperatorTableSetCallback(table, name, highlightAllowedOperator)
        }
        CGPDFOperatorTableSetCallback(table, "q", highlightSaveOperator)
        CGPDFOperatorTableSetCallback(table, "Q", highlightRestoreOperator)
        CGPDFOperatorTableSetCallback(table, "BT", highlightBeginTextOperator)
        CGPDFOperatorTableSetCallback(table, "ET", highlightEndTextOperator)
        CGPDFOperatorTableSetCallback(table, "Tf", highlightFontOperator)
        for name in ["Tj", "TJ", "'", "\""] {
            CGPDFOperatorTableSetCallback(table, name, highlightShowTextOperator)
        }
        CGPDFOperatorTableSetCallback(table, "Tr", highlightTextModeOperator)
        for name in ["g", "G"] { CGPDFOperatorTableSetCallback(table, name, highlightGrayOperator) }
        for name in ["rg", "RG"] { CGPDFOperatorTableSetCallback(table, name, highlightRGBOperator) }
        for name in ["k", "K"] { CGPDFOperatorTableSetCallback(table, name, highlightCMYKOperator) }
        for name in ["S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "Do", "sh",
                     "BI", "EI", "W", "W*", "BMC", "BDC", "EMC", "MP", "DP",
                     "CS", "cs", "SC", "SCN", "sc", "scn", "gs", "re", "m", "l",
                     "c", "v", "y", "h", "n", "w", "J", "j", "M", "d", "ri", "i",
                     "BX", "EX", "d0", "d1"] {
            CGPDFOperatorTableSetCallback(table, name, highlightRefusedOperator)
        }
        let content = CGPDFContentStreamCreateWithPage(sourcePage)
        defer { CGPDFContentStreamRelease(content) }
        guard let streams = CGPDFContentStreamGetStreams(content),
              CFArrayGetCount(streams) > 0, CFArrayGetCount(streams) <= 16 else {
            throw PDFHighlightGeometryError.unsupportedText
        }
        var encodedLength: CGPDFInteger = 0
        for index in 0..<CFArrayGetCount(streams) {
            let stream = unsafeBitCast(CFArrayGetValueAtIndex(streams, index), to: CGPDFStreamRef.self)
            var length: CGPDFInteger = 0
            guard let dictionary = CGPDFStreamGetDictionary(stream),
                  CGPDFDictionaryGetInteger(dictionary, "Length", &length),
                  length > 0, length <= 2_000_000,
                  encodedLength <= 4_000_000 - length else {
                throw PDFHighlightGeometryError.unsupportedText
            }
            encodedLength += length
        }
        let state = HighlightPaintState()
        let scanner = CGPDFScannerCreate(content, table, Unmanaged.passUnretained(state).toOpaque())
        defer { CGPDFScannerRelease(scanner) }
        let scanned = CGPDFScannerScan(scanner)
        guard scanned, !state.refused, state.shown > 0,
              state.graphicsDepth == 0, !state.inText else {
            throw PDFHighlightGeometryError.unsupportedText
        }
    }

    private static func auditAnnotations(on page: PDFPage, rectangles: [CGRect],
                                         ignoringAnnotationID: String?) throws {
        var ignored = 0
        for (index, annotation) in page.annotations.enumerated() {
            if index & 255 == 0 { try Task.checkCancellation() }
            if let ignoringAnnotationID,
               annotation.type == "Highlight",
               (annotation.value(forAnnotationKey: .name) as? String) == ignoringAnnotationID {
                guard let first = rectangles.first else {
                    throw PDFHighlightGeometryError.unsupportedText
                }
                let union = rectangles.dropFirst().reduce(first) { $0.union($1) }
                let bounds = annotation.bounds
                guard abs(bounds.minX - union.minX) <= 2,
                      abs(bounds.minY - union.minY) <= 2,
                      abs(bounds.maxX - union.maxX) <= 2,
                      abs(bounds.maxY - union.maxY) <= 2 else {
                    throw PDFHighlightGeometryError.unsupportedText
                }
                ignored += 1
                continue
            }
            if rectangles.contains(where: { $0.intersects(annotation.bounds) }) {
                throw PDFHighlightGeometryError.unsupportedText
            }
        }
        if ignoringAnnotationID != nil && ignored != 1 {
            throw PDFHighlightGeometryError.unsupportedText
        }
    }

    /// Native text alone is insufficient: the selected boxes must each have
    /// substantial dark rendered ink. The static-paint audit above establishes
    /// a plain background so this is a conservative visibility check, not OCR.
    private static func auditRenderedInk(on page: PDFPage, glyphs: [Int], text: NSString) throws {
        let crop = page.bounds(for: .cropBox)
        let rotation = ((page.rotation % 360) + 360) % 360
        let displayWidth = rotation % 180 == 0 ? crop.width : crop.height
        let displayHeight = rotation % 180 == 0 ? crop.height : crop.width
        guard displayWidth.isFinite, displayHeight.isFinite,
              displayWidth > 0, displayWidth <= 1200, displayHeight > 0, displayHeight <= 1200
        else { throw PDFHighlightGeometryError.unsupportedText }
        let width = Int((displayWidth * 2).rounded(.up))
        let height = Int((displayHeight * 2).rounded(.up))
        guard width > 0, height > 0, width <= 2400, height <= 2400,
              width * height <= 4_000_000 else {
            throw PDFHighlightGeometryError.unsupportedText
        }
        let thumbnail = page.thumbnail(of: CGSize(width: width, height: height), for: .cropBox)
        #if canImport(UIKit)
        guard let image = thumbnail.cgImage else { throw PDFHighlightGeometryError.unsupportedText }
        #else
        var proposed = CGRect(origin: .zero, size: thumbnail.size)
        guard let image = thumbnail.cgImage(forProposedRect: &proposed, context: nil, hints: nil)
        else { throw PDFHighlightGeometryError.unsupportedText }
        #endif
        let pixelWidth = image.width
        let pixelHeight = image.height
        guard pixelWidth > 0, pixelHeight > 0, pixelWidth * pixelHeight <= 4_000_000 else {
            throw PDFHighlightGeometryError.unsupportedText
        }
        var pixels = [UInt8](repeating: 255, count: pixelWidth * pixelHeight * 4)
        let drawn = pixels.withUnsafeMutableBytes { raw -> Bool in
            guard let context = CGContext(data: raw.baseAddress, width: pixelWidth,
                                          height: pixelHeight, bitsPerComponent: 8,
                                          bytesPerRow: pixelWidth * 4,
                                          space: CGColorSpaceCreateDeviceRGB(),
                                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue |
                                              CGBitmapInfo.byteOrder32Big.rawValue) else { return false }
            context.setFillColor(CGColor(gray: 1, alpha: 1))
            context.fill(CGRect(x: 0, y: 0, width: pixelWidth, height: pixelHeight))
            context.translateBy(x: 0, y: CGFloat(pixelHeight))
            context.scaleBy(x: 1, y: -1)
            context.draw(image, in: CGRect(x: 0, y: 0, width: pixelWidth, height: pixelHeight))
            return true
        }
        guard drawn else { throw PDFHighlightGeometryError.unsupportedText }
        for (ordinal, index) in glyphs.enumerated() {
            if ordinal & 255 == 0 { try Task.checkCancellation() }
            if isWhitespace(text.character(at: index)) { continue }
            guard let selection = page.selection(for: NSRange(location: index, length: 1)),
                  let visual = visualRect(selection.bounds(for: page), crop: crop,
                                          rotation: rotation) else {
                throw PDFHighlightGeometryError.uncertainGeometry
            }
            let x0 = max(0, Int((visual.minX / displayWidth * CGFloat(pixelWidth)).rounded(.down)))
            let x1 = min(pixelWidth, Int((visual.maxX / displayWidth * CGFloat(pixelWidth)).rounded(.up)))
            // The draw transform above flips the thumbnail rows. Convert the
            // top-left visual bounds to those flipped buffer row indices.
            let y0 = max(0, pixelHeight - Int((visual.maxY / displayHeight *
                                               CGFloat(pixelHeight)).rounded(.up)))
            let y1 = min(pixelHeight, pixelHeight - Int((visual.minY / displayHeight *
                                                        CGFloat(pixelHeight)).rounded(.down)))
            guard x1 > x0, y1 > y0 else { throw PDFHighlightGeometryError.uncertainGeometry }
            var dark = 0
            for y in y0..<y1 {
                for x in x0..<x1 {
                    let offset = (y * pixelWidth + x) * 4
                    if pixels[offset] < 140 && pixels[offset + 1] < 140 &&
                        pixels[offset + 2] < 140 { dark += 1 }
                }
            }
            if dark < max(3, (x1 - x0) * (y1 - y0) / 50) {
                throw PDFHighlightGeometryError.unsupportedText
            }
        }
    }

    private static func collapse(_ value: String) -> String {
        value.split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    private static func isWhitespace(_ codeUnit: unichar) -> Bool {
        guard let scalar = UnicodeScalar(codeUnit) else { return false }
        return CharacterSet.whitespacesAndNewlines.contains(scalar)
    }

    private static func isAlphaNumeric(_ codeUnit: unichar) -> Bool {
        guard let scalar = UnicodeScalar(codeUnit) else { return false }
        return CharacterSet.alphanumerics.contains(scalar)
    }

    private static func near(_ a: OfflineFindRect, _ b: OfflineFindRect) -> Bool {
        let values = [a.x, a.y, a.width, a.height, b.x, b.y, b.width, b.height]
        return values.allSatisfy(\.isFinite) && b.x >= 0 && b.y >= 0 &&
            b.width > 0 && b.height > 0 && b.x + b.width <= 1.000001 &&
            b.y + b.height <= 1.000001 &&
            abs(a.x - b.x) <= 0.002 && abs(a.y - b.y) <= 0.002 &&
            abs(a.width - b.width) <= 0.002 && abs(a.height - b.height) <= 0.002
    }

    private static func valid(_ rect: CGRect) -> Bool {
        [rect.minX, rect.minY, rect.maxX, rect.maxY].allSatisfy(\.isFinite) &&
            rect.width > 0 && rect.height > 0 && !rect.isNull && !rect.isInfinite
    }

    private static func inside(_ rect: CGRect, _ crop: CGRect) -> Bool {
        rect.minX >= crop.minX - edgeTolerance && rect.minY >= crop.minY - edgeTolerance &&
            rect.maxX <= crop.maxX + edgeTolerance && rect.maxY <= crop.maxY + edgeTolerance
    }

    private static func visualRect(_ raw: CGRect, crop: CGRect, rotation: Int) -> CGRect? {
        let corners = [CGPoint(x: raw.minX, y: raw.minY), CGPoint(x: raw.minX, y: raw.maxY),
                       CGPoint(x: raw.maxX, y: raw.minY), CGPoint(x: raw.maxX, y: raw.maxY)]
        let mapped = corners.map { point -> CGPoint in
            switch rotation {
            case 90: return CGPoint(x: point.y - crop.minY, y: point.x - crop.minX)
            case 180: return CGPoint(x: crop.maxX - point.x, y: point.y - crop.minY)
            case 270: return CGPoint(x: crop.maxY - point.y, y: crop.maxX - point.x)
            default: return CGPoint(x: point.x - crop.minX, y: crop.maxY - point.y)
            }
        }
        let result = CGRect(x: mapped.map(\.x).min()!, y: mapped.map(\.y).min()!,
                            width: mapped.map(\.x).max()! - mapped.map(\.x).min()!,
                            height: mapped.map(\.y).max()! - mapped.map(\.y).min()!)
        return valid(result) ? result : nil
    }
}
