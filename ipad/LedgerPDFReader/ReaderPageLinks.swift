import Foundation
import CoreGraphics
import CryptoKit
import PDFKit

enum ReaderPageLinkError: Error {
    case snapshotTooLarge
    case unreadablePDF
    case invalidPage
    case sourceChanged
}

/// One validated saved /Link annotation. The raw ordinal, not its possibly
/// duplicated destination or page label, identifies the physical annotation.
struct ReaderPageLink {
    let id: String
    let sourceSHA256: String
    let sourcePageIndex: Int
    let annotationOrdinal: Int
    let rawRect: CGRect
    /// Raw rectangle intersected with the visible source CropBox.
    let rect: CGRect
    /// Display orientation percentages measured from the immutable source snapshot.
    let sourceAcrossPercent: Int
    let sourceDownPercent: Int
    /// Only saved, bounded, sanitized plain /Contents; never inferred text.
    let contents: String?
    let targetPageIndex: Int
    let targetPageLabel: String
    let targetMode: String
    let target: NavigationTarget

    fileprivate init(id: String, sourceSHA256: String, sourcePageIndex: Int,
                     annotationOrdinal: Int, rawRect: CGRect, rect: CGRect,
                     sourceAcrossPercent: Int, sourceDownPercent: Int,
                     contents: String?, targetPageIndex: Int, targetPageLabel: String,
                     targetMode: String, target: NavigationTarget) {
        self.id = id
        self.sourceSHA256 = sourceSHA256
        self.sourcePageIndex = sourcePageIndex
        self.annotationOrdinal = annotationOrdinal
        self.rawRect = rawRect
        self.rect = rect
        self.sourceAcrossPercent = sourceAcrossPercent
        self.sourceDownPercent = sourceDownPercent
        self.contents = contents
        self.targetPageIndex = targetPageIndex
        self.targetPageLabel = targetPageLabel
        self.targetMode = targetMode
        self.target = target
    }
}

/// Pure value report from a separate immutable PDF snapshot. `omitted` counts
/// refused /Link entries among `visited`; unvisited annotations remain unknown.
final class ReaderPageLinkIndex: @unchecked Sendable {
    static let maximumAnnotations = 512
    static let maximumRows = 200
    static let maximumContentsBytes = 512
    static let maximumContentsScalars = 200

    let sourceSHA256: String
    let pageIndex: Int
    let pageLabel: String
    let pageCount: Int
    let annotationCount: Int
    let visited: Int
    let omitted: Int
    let truncated: Bool
    let rows: [ReaderPageLink]

    private init(sourceSHA256: String, pageIndex: Int, pageLabel: String,
                 pageCount: Int, annotationCount: Int, visited: Int,
                 omitted: Int, truncated: Bool, rows: [ReaderPageLink]) {
        self.sourceSHA256 = sourceSHA256
        self.pageIndex = pageIndex
        self.pageLabel = pageLabel
        self.pageCount = pageCount
        self.annotationCount = annotationCount
        self.visited = visited
        self.omitted = omitted
        self.truncated = truncated
        self.rows = rows
    }

    static func read(snapshot: Data, sourceSHA256: String, pageIndex: Int) throws -> ReaderPageLinkIndex {
        try Task.checkCancellation()
        guard !snapshot.isEmpty, snapshot.count <= LocalPDF.maximumBytes else {
            throw ReaderPageLinkError.snapshotTooLarge
        }
        let actual = SHA256.hash(data: snapshot).map { String(format: "%02x", $0) }.joined()
        guard actual == sourceSHA256 else { throw ReaderPageLinkError.sourceChanged }
        guard let provider = CGDataProvider(data: snapshot as CFData),
              let core = CGPDFDocument(provider), !core.isEncrypted,
              core.numberOfPages > 0, core.numberOfPages <= 10_000,
              let display = PDFDocument(data: snapshot), !display.isLocked,
              display.pageCount == core.numberOfPages else { throw ReaderPageLinkError.unreadablePDF }
        try Task.checkCancellation()
        guard pageIndex >= 0, pageIndex < core.numberOfPages,
              let rawPage = core.page(at: pageIndex + 1),
              let sourcePage = display.page(at: pageIndex),
              let pageDictionary = rawPage.dictionary else { throw ReaderPageLinkError.invalidPage }
        let label = sourcePage.label ?? String(pageIndex + 1)
        let crop = sourcePage.bounds(for: .cropBox)
        guard crop.isSafePageRect else { throw ReaderPageLinkError.invalidPage }
        var array: CGPDFArrayRef?
        guard CGPDFDictionaryGetArray(pageDictionary, "Annots", &array), let array else {
            return ReaderPageLinkIndex(sourceSHA256: actual, pageIndex: pageIndex,
                pageLabel: label, pageCount: core.numberOfPages, annotationCount: 0,
                visited: 0, omitted: 0, truncated: has(pageDictionary, "Annots"), rows: [])
        }
        let count = CGPDFArrayGetCount(array)
        // PDFKit materializes the entire annotation array. Do not ask it to
        // parse an adversarially large array just to offer a partial list.
        guard count <= maximumAnnotations else {
            return ReaderPageLinkIndex(sourceSHA256: actual, pageIndex: pageIndex,
                pageLabel: label, pageCount: core.numberOfPages, annotationCount: count,
                visited: 0, omitted: 0, truncated: true, rows: [])
        }
        let displayed = sourcePage.annotations
        guard displayed.count <= maximumAnnotations else {
            return ReaderPageLinkIndex(sourceSHA256: actual, pageIndex: pageIndex,
                pageLabel: label, pageCount: core.numberOfPages, annotationCount: count,
                visited: 0, omitted: 0, truncated: true, rows: [])
        }
        var pages: [CGPDFDictionaryRef: Int] = [:]
        var ambiguousPages: Set<CGPDFDictionaryRef> = []
        for number in 1...core.numberOfPages {
            if number % 256 == 0 { try Task.checkCancellation() }
            guard let dictionary = core.page(at: number)?.dictionary else { continue }
            if pages[dictionary] != nil { ambiguousPages.insert(dictionary) }
            pages[dictionary] = number - 1
        }
        let legacySafe = LocalPDF.safeLegacyNameLookup(snapshot: snapshot, core: core)
        // Any visible annotation can intercept a tap, even when its action is
        // deliberately refused below. Keep its raw physical ordinal so a
        // partly overlapping URI, widget or unsupported action also excludes
        // the otherwise eligible internal link.
        var footprints: [(ordinal: Int, rect: CGRect)] = []
        var uncertainFootprint = false
        for ordinal in 0..<count {
            if ordinal % 64 == 0 { try Task.checkCancellation() }
            var object: CGPDFObjectRef?
            if CGPDFArrayGetObject(array, ordinal, &object), let object,
               CGPDFObjectGetType(object) == .null { continue }
            var raw: CGPDFDictionaryRef?
            guard CGPDFArrayGetDictionary(array, ordinal, &raw), let raw else {
                uncertainFootprint = true
                continue
            }
            let subtype = LocalPDF.name(raw, "Subtype")
            // A passive highlight draws ink but cannot dispatch a link. A
            // zero-area widget cannot intercept a physical tap; both may be
            // present in otherwise ordinary workpapers.
            if subtype == "Highlight" && !has(raw, "A") && !has(raw, "AA") &&
               !has(raw, "Popup") && !has(raw, "OC") { continue }
            if subtype == "Widget" && zeroAreaRect(raw) { continue }
            var flags: CGPDFInteger = 0
            // Only Hidden is a dependable exclusion from native hit testing.
            // Invisible and NoView can still compete with a visible link.
            if CGPDFDictionaryGetInteger(raw, "F", &flags), flags >= 0,
               flags & 0x02 != 0 { continue }
            guard let rect = LocalPDF.rawRect(raw), rect.isSafePageRect else {
                uncertainFootprint = true
                continue
            }
            let visible = rect.intersection(crop)
            if visible.isSafePageRect { footprints.append((ordinal, visible)) }
        }
        var candidates: [ReaderPageLink] = []
        var omitted = 0
        for ordinal in 0..<count {
            if ordinal % 64 == 0 { try Task.checkCancellation() }
            var raw: CGPDFDictionaryRef?
            guard CGPDFArrayGetDictionary(array, ordinal, &raw), let raw,
                  LocalPDF.name(raw, "Subtype") == "Link" else { continue }
            guard let row = resolve(raw, ordinal: ordinal, sourceSHA256: actual,
                                    sourcePageIndex: pageIndex, sourcePage: sourcePage, crop: crop,
                                    core: core, display: display, displayed: displayed,
                                    pages: pages, ambiguousPages: ambiguousPages,
                                    legacySafe: legacySafe) else {
                omitted += 1
                continue
            }
            candidates.append(row)
        }
        // A missing footprint could conceal an interactive annotation anywhere
        // on the page; leave the list explicitly incomplete in that case.
        let ambiguous = Set(candidates.indices.filter { candidate in
            uncertainFootprint || footprints.contains { footprint in
                footprint.ordinal != candidates[candidate].annotationOrdinal &&
                footprint.rect.hasPositiveIntersection(with: candidates[candidate].rect)
            }
        })
        omitted += ambiguous.count
        let unique = candidates.enumerated().compactMap { ambiguous.contains($0.offset) ? nil : $0.element }
        let rows = Array(unique.prefix(maximumRows))
        let truncated = uncertainFootprint || unique.count > maximumRows
        return ReaderPageLinkIndex(sourceSHA256: actual, pageIndex: pageIndex,
            pageLabel: label, pageCount: core.numberOfPages, annotationCount: count,
            visited: count, omitted: omitted, truncated: truncated, rows: rows)
    }

    /// Exact field comparison rejects a row manufactured from a title, label,
    /// stale source, altered geometry or a different same-destination link.
    func containsExact(_ candidate: ReaderPageLink) -> Bool {
        guard candidate.sourceSHA256 == sourceSHA256,
              candidate.sourcePageIndex == pageIndex else { return false }
        return rows.contains { row in
            row.id == candidate.id && row.annotationOrdinal == candidate.annotationOrdinal &&
            row.sourceSHA256 == candidate.sourceSHA256 && row.sourcePageIndex == candidate.sourcePageIndex &&
            row.rawRect == candidate.rawRect && row.rect == candidate.rect &&
            row.sourceAcrossPercent == candidate.sourceAcrossPercent &&
            row.sourceDownPercent == candidate.sourceDownPercent &&
            Self.exact(row.contents, candidate.contents) &&
            row.targetPageIndex == candidate.targetPageIndex &&
            row.targetPageLabel.utf8.elementsEqual(candidate.targetPageLabel.utf8) &&
            row.targetMode.utf8.elementsEqual(candidate.targetMode.utf8) &&
            row.target == candidate.target
        }
    }

    private static func exact(_ lhs: String?, _ rhs: String?) -> Bool {
        switch (lhs, rhs) {
        case (nil, nil): return true
        case (.some(let a), .some(let b)): return a.utf8.elementsEqual(b.utf8)
        default: return false
        }
    }

    private static func has(_ dictionary: CGPDFDictionaryRef, _ key: String) -> Bool {
        var object: CGPDFObjectRef?
        return CGPDFDictionaryGetObject(dictionary, key, &object)
    }

    private static func zeroAreaRect(_ dictionary: CGPDFDictionaryRef) -> Bool {
        var array: CGPDFArrayRef?
        guard CGPDFDictionaryGetArray(dictionary, "Rect", &array), let array,
              CGPDFArrayGetCount(array) == 4 else { return false }
        var values = [CGPDFReal](repeating: 0, count: 4)
        for index in 0..<4 {
            guard CGPDFArrayGetNumber(array, index, &values[index]),
                  values[index].isFinite, abs(values[index]) < 1_000_000_000 else { return false }
        }
        return values[0] == values[2] || values[1] == values[3]
    }

    private static func resolve(_ raw: CGPDFDictionaryRef, ordinal: Int,
                                sourceSHA256: String, sourcePageIndex: Int,
                                sourcePage: PDFPage, crop: CGRect,
                                core: CGPDFDocument, display: PDFDocument,
                                displayed: [PDFAnnotation], pages: [CGPDFDictionaryRef: Int],
                                ambiguousPages: Set<CGPDFDictionaryRef>, legacySafe: Bool) -> ReaderPageLink? {
        guard !has(raw, "AA"), !has(raw, "OC"), !has(raw, "AP"), !has(raw, "QuadPoints") else { return nil }
        var flags: CGPDFInteger = 0
        if has(raw, "F") && !CGPDFDictionaryGetInteger(raw, "F", &flags) { return nil }
        guard flags >= 0, flags & 0x23 == 0,
              let rawRect = LocalPDF.rawRect(raw), rawRect.isSafePageRect else { return nil }
        let rect = rawRect.intersection(crop)
        guard rect.isSafePageRect else { return nil }
        let hasAction = has(raw, "A"), hasDirect = has(raw, "Dest")
        guard hasAction != hasDirect else { return nil }
        let destination: CGPDFArrayRef?
        if hasAction {
            var action: CGPDFDictionaryRef?
            guard CGPDFDictionaryGetDictionary(raw, "A", &action), let action,
                  LocalPDF.name(action, "S") == "GoTo", !has(action, "Next") else { return nil }
            destination = LocalPDF.destinationArray(action, "D", in: core,
                legacyNameLookupSafe: legacySafe)
        } else {
            destination = LocalPDF.destinationArray(raw, "Dest", in: core,
                legacyNameLookupSafe: legacySafe)
        }
        guard let destination, let anchor = LocalPDF.explicitTarget(destination),
              let mode = destinationMode(destination) else { return nil }
        var targetDictionary: CGPDFDictionaryRef?
        guard CGPDFArrayGetDictionary(destination, 0, &targetDictionary),
              let targetDictionary, !ambiguousPages.contains(targetDictionary),
              let targetPageIndex = pages[targetDictionary],
              let targetPage = display.page(at: targetPageIndex) else { return nil }
        let targetCrop = targetPage.bounds(for: .cropBox)
        guard targetCrop.isSafePageRect else { return nil }
        if case .fitRect(let area) = anchor {
            guard area.hasPositiveIntersection(with: targetCrop) else { return nil }
        }
        let point = anchor.resolvedPoint(in: targetCrop)
        if let point {
            guard point.x.isFinite, point.y.isFinite,
                  targetCrop.containsIncludingEdges(point) else { return nil }
        }
        let nativeMatches = displayed.filter { annotation in
            guard annotation.type == "Link", annotation.bounds.nearlyMatches(rawRect) else { return false }
            let nativeDestination: PDFDestination
            if let action = annotation.action {
                guard let goTo = action as? PDFActionGoTo else { return false }
                nativeDestination = goTo.destination
            } else if let direct = annotation.destination {
                nativeDestination = direct
            } else { return false }
            guard let page = nativeDestination.page else { return false }
            return display.index(for: page) == targetPageIndex
        }
        guard nativeMatches.count == 1 else { return nil }
        let identity = Data("\(sourceSHA256):\(sourcePageIndex):\(ordinal)".utf8)
        let id = SHA256.hash(data: identity).map { String(format: "%02x", $0) }.joined()
        let visual = rect.applying(sourcePage.transform(for: .cropBox)).standardized
        let quarter = sourcePage.rotation % 180 != 0
        let width = quarter ? crop.height : crop.width
        let height = quarter ? crop.width : crop.height
        guard width.isFinite, height.isFinite, width > 0, height > 0,
              visual.isSafePageRect else { return nil }
        let acrossRatio = 100 * visual.midX / width
        let downRatio = 100 * (height - visual.midY) / height
        guard acrossRatio.isFinite, downRatio.isFinite else { return nil }
        let across = Int(max(0, min(100, acrossRatio.rounded())))
        let down = Int(max(0, min(100, downRatio.rounded())))
        return ReaderPageLink(id: id, sourceSHA256: sourceSHA256,
            sourcePageIndex: sourcePageIndex, annotationOrdinal: ordinal,
            rawRect: rawRect, rect: rect,
            sourceAcrossPercent: across, sourceDownPercent: down,
            contents: plainContents(raw),
            targetPageIndex: targetPageIndex,
            targetPageLabel: targetPage.label ?? String(targetPageIndex + 1),
            targetMode: mode,
            target: NavigationTarget(pageIndex: targetPageIndex, anchor: anchor, point: point))
    }

    private static func destinationMode(_ destination: CGPDFArrayRef) -> String? {
        var pointer: UnsafePointer<CChar>?
        guard CGPDFArrayGetName(destination, 1, &pointer), let pointer else { return nil }
        let mode = String(cString: pointer)
        return ["XYZ", "FitR", "Fit", "FitB", "FitH", "FitBH", "FitV", "FitBV"].contains(mode)
            ? mode : nil
    }

    private static func plainContents(_ dictionary: CGPDFDictionaryRef) -> String? {
        var value: CGPDFStringRef?
        guard CGPDFDictionaryGetString(dictionary, "Contents", &value), let value,
              CGPDFStringGetLength(value) <= maximumContentsBytes,
              let decoded = CGPDFStringCopyTextString(value) as String? else { return nil }
        let scalars = decoded.unicodeScalars
        guard scalars.count <= maximumContentsScalars,
              !scalars.contains(where: { scalar in
                  scalar.value == 0xFFFD ||
                  [.control, .format, .lineSeparator, .paragraphSeparator].contains(scalar.properties.generalCategory)
              }) else { return nil }
        let cleaned = decoded.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return cleaned.isEmpty ? nil : cleaned
    }
}

private extension CGRect {
    func hasPositiveIntersection(with other: CGRect) -> Bool {
        let common = intersection(other)
        return !common.isNull && common.width > 0 && common.height > 0
    }

    func containsIncludingEdges(_ point: CGPoint) -> Bool {
        point.x >= minX && point.x <= maxX &&
        point.y >= minY && point.y <= maxY
    }
    var isSafePageRect: Bool {
        !isNull && !isEmpty && [minX, minY, maxX, maxY].allSatisfy { $0.isFinite && abs($0) < 1_000_000_000 }
    }

    func nearlyMatches(_ other: CGRect) -> Bool {
        abs(minX - other.minX) < 0.01 && abs(minY - other.minY) < 0.01 &&
        abs(maxX - other.maxX) < 0.01 && abs(maxY - other.maxY) < 0.01
    }
}
