import CoreGraphics
import CryptoKit
import Foundation
import PDFKit

enum ReaderCommentKind: String, Sendable {
    case text = "Text"
    case highlight = "Highlight"
    case underline = "Underline"
    case strikeOut = "StrikeOut"
    case squiggly = "Squiggly"

    var title: String {
        switch self {
        case .text: "Note"
        case .highlight: "Highlight"
        case .underline: "Underline"
        case .strikeOut: "Strikeout"
        case .squiggly: "Squiggly underline"
        }
    }
}

/// One raw saved PDF annotation. An equal comment on another page, or a second
/// equal annotation on this page, remains a separate physical row.
struct ReaderPDFComment: Identifiable, Equatable, Sendable {
    let sourceSHA256: String
    let pageIndex: Int
    let annotationIndex: Int
    let pageLabel: String?
    let kind: ReaderCommentKind
    let text: String
    let author: String?
    /// Original, unrotated PDF user-space coordinates, inside the CropBox.
    let rect: CGRect

    var id: String { "\(pageIndex):\(annotationIndex)" }
    var title: String { kind.title }
}

struct ReaderCommentOmissions: Sendable {
    let unsupported: Int
    let hidden: Int
    let invalid: Int
    let noPlainText: Int
    let overLimit: Int
    let unvisitedPages: Int
    let truncated: Bool

    var knownCount: Int { unsupported + hidden + invalid + noPlainText + overLimit }
}

enum ReaderCommentError: LocalizedError {
    case unreadable
    case staleSnapshot

    var errorDescription: String? {
        switch self {
        case .unreadable: "The saved PDF comments could not be read safely."
        case .staleSnapshot: "The saved PDF changed. Reopen it before reading comments."
        }
    }
}

/// Read-only index built solely from immutable bytes and raw CoreGraphics
/// dictionaries. It never evaluates PDF actions, rich text or attachment data.
struct ReaderCommentIndex: Sendable {
    static let maximumPages = 5_000
    static let maximumAnnotationsPerPage = 1_000
    static let maximumScannedAnnotations = 50_000
    static let maximumRows = 2_000
    static let maximumTextBytes = 4_096

    let sourceSHA256: String
    let pageCount: Int
    let rows: [ReaderPDFComment]
    let omissions: ReaderCommentOmissions

    private init(sourceSHA256: String, pageCount: Int, rows: [ReaderPDFComment],
                 omissions: ReaderCommentOmissions) {
        self.sourceSHA256 = sourceSHA256
        self.pageCount = pageCount
        self.rows = rows
        self.omissions = omissions
    }

    /// Rechecking against this verified index prevents a fabricated/stale row
    /// from becoming a navigation target. Literal strings and coordinates are
    /// compared, without Unicode normalization or geometry rounding.
    func containsExact(_ row: ReaderPDFComment) -> Bool {
        func sameBytes(_ lhs: String?, _ rhs: String?) -> Bool {
            switch (lhs, rhs) {
            case (nil, nil): true
            case let (.some(left), .some(right)): left.utf8.elementsEqual(right.utf8)
            default: false
            }
        }
        guard row.sourceSHA256 == sourceSHA256,
              let actual = rows.first(where: { $0.id == row.id }) else { return false }
        return actual.pageIndex == row.pageIndex &&
            actual.annotationIndex == row.annotationIndex &&
            actual.kind == row.kind &&
            sameBytes(actual.pageLabel, row.pageLabel) &&
            actual.text.utf8.elementsEqual(row.text.utf8) &&
            sameBytes(actual.author, row.author) &&
            actual.rect.origin.x == row.rect.origin.x &&
            actual.rect.origin.y == row.rect.origin.y &&
            actual.rect.size.width == row.rect.size.width &&
            actual.rect.size.height == row.rect.size.height
    }

    static func read(snapshot: Data, sourceSHA256: String) throws -> Self {
        try Task.checkCancellation()
        guard !snapshot.isEmpty, snapshot.count <= LocalPDF.maximumBytes,
              let provider = CGDataProvider(data: snapshot as CFData),
              let core = CGPDFDocument(provider), !core.isEncrypted,
              0 < core.numberOfPages && core.numberOfPages <= maximumPages,
              let display = PDFDocument(data: snapshot), !display.isLocked,
              display.pageCount == core.numberOfPages else { throw ReaderCommentError.unreadable }
        let actualSHA = SHA256.hash(data: snapshot).map { String(format: "%02x", $0) }.joined()
        guard actualSHA == sourceSHA256 else { throw ReaderCommentError.staleSnapshot }

        let labels = (try? ReaderPageLabelIndex.read(snapshot: snapshot,
                                                    sourceSHA256: actualSHA, limit: maximumPages))
            .map { Dictionary(uniqueKeysWithValues: $0.rows.map { ($0.pageIndex, $0.label) }) } ?? [:]
        var rows: [ReaderPDFComment] = []
        // CoreGraphics resolves repeated indirect references to the same
        // dictionary within this document. Never persist a pointer as a row ID.
        var accepted: [CGPDFDictionaryRef: (page: Int, position: Int)] = [:]
        var ambiguous: Set<Int> = []
        var unsupported = 0, hidden = 0, invalid = 0, noPlainText = 0, overLimit = 0
        var scanned = 0, unvisitedPages = 0
        var truncated = false
        for pageIndex in 0..<core.numberOfPages {
            try Task.checkCancellation()
            guard let page = core.page(at: pageIndex + 1), let dictionary = page.dictionary else {
                invalid += 1
                continue
            }
            var annotationObject: CGPDFObjectRef?
            guard CGPDFDictionaryGetObject(dictionary, "Annots", &annotationObject) else { continue }
            var annotations: CGPDFArrayRef?
            guard CGPDFDictionaryGetArray(dictionary, "Annots", &annotations), let annotations else {
                invalid += 1
                continue
            }
            let count = CGPDFArrayGetCount(annotations)
            if count == 0 { continue }
            // CoreGraphics page coordinates are not guaranteed to share the
            // PDFKit viewport scale for a nondefault /UserUnit. Omit the whole
            // page's annotations rather than offer a misplaced jump.
            if hasKey(dictionary, "UserUnit") {
                var userUnit: CGPDFReal = 0
                if !CGPDFDictionaryGetNumber(dictionary, "UserUnit", &userUnit) || userUnit != 1 {
                    unsupported += count
                    continue
                }
            }
            let visit = min(count, maximumAnnotationsPerPage,
                            maximumScannedAnnotations - scanned)
            if visit < count { overLimit += count - visit; truncated = true }
            if visit == 0 {
                truncated = true
                unvisitedPages = core.numberOfPages - pageIndex - 1
                break
            }
            let crop = page.getBoxRect(.cropBox)
            for annotationIndex in 0..<visit {
                if annotationIndex % 64 == 0 { try Task.checkCancellation() }
                scanned += 1
                var annotation: CGPDFDictionaryRef?
                guard CGPDFArrayGetDictionary(annotations, annotationIndex, &annotation),
                      let annotation else { invalid += 1; continue }
                guard let subtype = rawName(annotation, "Subtype") else {
                    invalid += 1
                    continue
                }
                if subtype == "Popup" { continue }  // A parent comment, not another row.
                guard let kind = ReaderCommentKind(rawValue: subtype) else {
                    unsupported += 1
                    continue
                }
                guard let flags = annotationFlags(annotation) else { invalid += 1; continue }
                if flags & (1 | 2 | 32) != 0 || hasKey(annotation, "OC") {
                    hidden += 1
                    continue
                }
                // Replies, state, rich-content variants, actions and embedded
                // material are outside this plain saved-comment browser.
                if ["IRT", "RT", "State", "StateModel", "RC", "A", "AA", "FS"].contains(where: {
                    hasKey(annotation, $0)
                }) {
                    unsupported += 1
                    continue
                }
                if rawStringLength(annotation, "Contents") ?? 0 > maximumTextBytes {
                    overLimit += 1
                    continue
                }
                guard let text = plainString(annotation, "Contents") else {
                    noPlainText += 1
                    continue
                }
                guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                    noPlainText += 1
                    continue
                }
                guard let rect = rawRect(annotation, crop: crop),
                      matchesPage(annotation, dictionary),
                      (kind == .text || validQuads(annotation, rect: rect, crop: crop)) else {
                    invalid += 1
                    continue
                }
                let author = plainString(annotation, "T")
                if hasKey(annotation, "T") && author == nil { invalid += 1; continue }
                if let first = accepted[annotation] {
                    invalid += 1
                    if first.page != pageIndex && ambiguous.insert(first.position).inserted {
                        invalid += 1
                    }
                    continue
                }
                if rows.count >= maximumRows { overLimit += 1; truncated = true; continue }
                accepted[annotation] = (pageIndex, rows.count)
                rows.append(ReaderPDFComment(sourceSHA256: actualSHA, pageIndex: pageIndex,
                    annotationIndex: annotationIndex, pageLabel: labels[pageIndex],
                    kind: kind, text: text, author: author, rect: rect))
            }
            if scanned >= maximumScannedAnnotations {
                unvisitedPages = core.numberOfPages - pageIndex - 1
                if unvisitedPages > 0 { truncated = true }
                break
            }
        }
        let distinct = rows.enumerated().compactMap { ambiguous.contains($0.offset) ? nil : $0.element }
        return Self(sourceSHA256: actualSHA, pageCount: core.numberOfPages, rows: distinct,
            omissions: ReaderCommentOmissions(unsupported: unsupported, hidden: hidden,
                invalid: invalid, noPlainText: noPlainText, overLimit: overLimit,
                unvisitedPages: unvisitedPages, truncated: truncated))
    }
}

private func hasKey(_ dictionary: CGPDFDictionaryRef, _ key: String) -> Bool {
    var object: CGPDFObjectRef?
    return CGPDFDictionaryGetObject(dictionary, key, &object)
}

private func rawName(_ dictionary: CGPDFDictionaryRef, _ key: String) -> String? {
    var value: UnsafePointer<CChar>?
    guard CGPDFDictionaryGetName(dictionary, key, &value), let value else { return nil }
    let length = strnlen(value, 64)
    guard length > 0 && length < 64 else { return nil }
    return String(cString: value)
}

private func annotationFlags(_ dictionary: CGPDFDictionaryRef) -> Int? {
    if !hasKey(dictionary, "F") { return 0 }
    var value: CGPDFInteger = 0
    guard CGPDFDictionaryGetInteger(dictionary, "F", &value), value >= 0,
          value <= 0x7fff_ffff else { return nil }
    return Int(value)
}

private func plainString(_ dictionary: CGPDFDictionaryRef, _ key: String) -> String? {
    var value: CGPDFStringRef?
    guard CGPDFDictionaryGetString(dictionary, key, &value), let value,
          CGPDFStringGetLength(value) <= ReaderCommentIndex.maximumTextBytes,
          let text = CGPDFStringCopyTextString(value) as String?,
          text.utf8.count <= ReaderCommentIndex.maximumTextBytes else { return nil }
    return text
}

private func rawStringLength(_ dictionary: CGPDFDictionaryRef, _ key: String) -> Int? {
    var value: CGPDFStringRef?
    guard CGPDFDictionaryGetString(dictionary, key, &value), let value else { return nil }
    return CGPDFStringGetLength(value)
}

private func rawRect(_ dictionary: CGPDFDictionaryRef, crop: CGRect) -> CGRect? {
    var array: CGPDFArrayRef?
    guard CGPDFDictionaryGetArray(dictionary, "Rect", &array), let array,
          CGPDFArrayGetCount(array) == 4 else { return nil }
    var values: [CGFloat] = []
    for index in 0..<4 {
        var number: CGPDFReal = 0
        guard CGPDFArrayGetNumber(array, index, &number), number.isFinite,
              abs(number) < 1_000_000 else { return nil }
        values.append(CGFloat(number))
    }
    let rect = CGRect(x: min(values[0], values[2]), y: min(values[1], values[3]),
                      width: abs(values[2] - values[0]), height: abs(values[3] - values[1]))
    guard rect.width > 0, rect.height > 0, crop.width > 0, crop.height > 0,
          rect.minX >= crop.minX - 0.5, rect.minY >= crop.minY - 0.5,
          rect.maxX <= crop.maxX + 0.5, rect.maxY <= crop.maxY + 0.5 else { return nil }
    return rect
}

private func matchesPage(_ annotation: CGPDFDictionaryRef, _ page: CGPDFDictionaryRef) -> Bool {
    guard hasKey(annotation, "P") else { return true }
    var claimed: CGPDFDictionaryRef?
    return CGPDFDictionaryGetDictionary(annotation, "P", &claimed) && claimed == page
}

private func validQuads(_ annotation: CGPDFDictionaryRef, rect: CGRect, crop: CGRect) -> Bool {
    var array: CGPDFArrayRef?
    guard CGPDFDictionaryGetArray(annotation, "QuadPoints", &array), let array,
          CGPDFArrayGetCount(array) >= 8, CGPDFArrayGetCount(array) <= 256,
          CGPDFArrayGetCount(array) % 8 == 0 else { return false }
    var xs: [CGFloat] = []
    var ys: [CGFloat] = []
    for index in 0..<CGPDFArrayGetCount(array) {
        var number: CGPDFReal = 0
        guard CGPDFArrayGetNumber(array, index, &number), number.isFinite else { return false }
        let coordinate = CGFloat(number)
        let lower = index % 2 == 0 ? max(rect.minX - 2, crop.minX - 2) : max(rect.minY - 2, crop.minY - 2)
        let upper = index % 2 == 0 ? min(rect.maxX + 2, crop.maxX + 2) : min(rect.maxY + 2, crop.maxY + 2)
        if coordinate < lower || coordinate > upper { return false }
        if index % 2 == 0 { xs.append(coordinate) } else { ys.append(coordinate) }
    }
    guard let minX = xs.min(), let maxX = xs.max(), let minY = ys.min(), let maxY = ys.max(),
          maxX > minX, maxY > minY else { return false }
    // /Rect is allowed normal markup padding, but a giant or mismatched click
    // rectangle does not identify the visible marked text reliably.
    return abs(rect.minX - minX) <= 12 && abs(rect.maxX - maxX) <= 12 &&
        abs(rect.minY - minY) <= 12 && abs(rect.maxY - maxY) <= 12
}
