import Foundation
import CoreGraphics
import CryptoKit
import PDFKit

/// A top-left, visual-page rectangle after CropBox clipping and page rotation.
struct OfflineFindRect: Equatable {
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}

/// A native PDF text occurrence. It is not OCR or proof that glyphs painted.
struct OfflineFindMatch {
    let id: String
    let sourceSHA256: String
    let text: String
    /// Bounded neighboring native text for disambiguating repeated terms.
    let snippet: String
    let physicalPageNumber: Int
    let logicalPageLabel: String
    let isSavedOCR: Bool
    let utf16Range: NSRange
    let lineRects: [OfflineFindRect]
}

struct OfflineFindReport {
    let sourceSHA256: String
    let query: String
    let pageCount: Int
    let pagesVisited: Int
    let matches: [OfflineFindMatch]
    /// Returned hits are a lower bound when truncated or cancelled.
    let hitCountLowerBound: Int
    let truncated: Bool
    let cancelled: Bool
    /// These physical page numbers may be blank or scanned; PDFKit found no native text.
    let pagesWithoutNativeText: [Int]
    /// PDFKit returned an over-limit text layer, so this page was not searched.
    let pagesSkippedForTextLimit: [Int]
    /// PDFKit could not open this page or could not provide its advertised text.
    let pagesUnreadable: [Int]
    /// Native matches for which PDFKit could not provide a visible clipped box.
    let unlocatableNativeHits: Int

    func markingCancelled() -> OfflineFindReport {
        OfflineFindReport(sourceSHA256: sourceSHA256, query: query, pageCount: pageCount,
            pagesVisited: pagesVisited, matches: matches, hitCountLowerBound: hitCountLowerBound,
            truncated: true, cancelled: true, pagesWithoutNativeText: pagesWithoutNativeText,
            pagesSkippedForTextLimit: pagesSkippedForTextLimit, pagesUnreadable: pagesUnreadable,
            unlocatableNativeHits: unlocatableNativeHits)
    }
}

enum OfflineFindError: Error {
    case emptyQuery
    case queryTooLong
    case snapshotTooLarge
    case unreadablePDF
}

struct OfflineFindLimits {
    let maxMatches: Int
    let maxExaminedOccurrences: Int
    let maxPages: Int
    let maxCharactersPerPage: Int
    let maxTotalCharacters: Int

    init(maxMatches: Int = 200, maxExaminedOccurrences: Int? = nil, maxPages: Int = 500,
         maxCharactersPerPage: Int = 250_000, maxTotalCharacters: Int = 5_000_000) {
        self.maxMatches = min(max(1, maxMatches), 500)
        self.maxExaminedOccurrences = min(max(1, maxExaminedOccurrences ??
            max(500, self.maxMatches * 4)), 2_000)
        self.maxPages = min(max(1, maxPages), 1_000)
        self.maxCharactersPerPage = min(max(1, maxCharactersPerPage), 250_000)
        self.maxTotalCharacters = min(max(1, maxTotalCharacters), 5_000_000)
    }
}

final class OfflineFindCancellation: @unchecked Sendable {
    private let lock = NSLock()
    private var stopped = false
    func cancel() {
        lock.lock()
        stopped = true
        lock.unlock()
    }
    var isCancelled: Bool {
        lock.lock()
        defer { lock.unlock() }
        return stopped
    }
}

/// The callback is invoked only on the designated worker queue. This wrapper
/// crosses DispatchQueue's Sendable boundary without requiring a SwiftUI view
/// callback to claim it is safe on arbitrary concurrent executors.
final class OfflineFindCompletionBox<Value>: @unchecked Sendable {
    let run: (Value) -> Void
    init(_ run: @escaping (Value) -> Void) { self.run = run }
}

/// Owns immutable opened bytes. Each search constructs a separate PDFDocument
/// on this private serial queue; the display's PDFDocument is never touched.
/// Completion runs on the worker queue. Callers dispatch UI updates to main.
final class OfflinePDFSearchWorker: @unchecked Sendable {
    private let snapshot: Data
    let sourceSHA256: String
    private let queue = DispatchQueue(label: "LedgerPDF.OfflinePDFSearch", qos: .userInitiated)

    init(snapshot: Data) throws {
        guard !snapshot.isEmpty, snapshot.count <= 128 * 1024 * 1024 else {
            throw OfflineFindError.snapshotTooLarge
        }
        self.snapshot = snapshot
        self.sourceSHA256 = SHA256.hash(data: snapshot)
            .map { String(format: "%02x", $0) }.joined()
    }

    @discardableResult
    func search(_ query: String, limits: OfflineFindLimits = .init(),
                completion: @escaping (Result<OfflineFindReport, Error>) -> Void)
        -> OfflineFindCancellation {
        let token = OfflineFindCancellation()
        let callback = OfflineFindCompletionBox(completion)
        queue.async {
            let outcome = Result { try self.searchOnWorker(query, limits: limits, token: token) }
            if case .success(let report) = outcome, token.isCancelled {
                callback.run(.success(report.markingCancelled()))
            } else {
                callback.run(outcome)
            }
        }
        return token
    }

    private func searchOnWorker(_ rawQuery: String, limits: OfflineFindLimits,
                                token: OfflineFindCancellation) throws -> OfflineFindReport {
        let query = rawQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { throw OfflineFindError.emptyQuery }
        guard query.utf16.count <= 256 else { throw OfflineFindError.queryTooLong }
        let searchQuery = Self.collapseWhitespace(query)
        let isAmountQuery = Self.isNumericAmountQuery(searchQuery)
        if token.isCancelled {
            // A queued cancellation should not even parse an untrusted PDF.
            // pageCount 0 means this cancelled report never opened it.
            return OfflineFindReport(
                sourceSHA256: sourceSHA256, query: query, pageCount: 0,
                pagesVisited: 0, matches: [], hitCountLowerBound: 0,
                truncated: true, cancelled: true, pagesWithoutNativeText: [],
                pagesSkippedForTextLimit: [], pagesUnreadable: [],
                unlocatableNativeHits: 0
            )
        }
        guard let document = PDFDocument(data: snapshot), document.pageCount > 0,
              !document.isLocked else { throw OfflineFindError.unreadablePDF }

        var matches: [OfflineFindMatch] = []
        var noNativeText: [Int] = []
        var textLimitPages: [Int] = []
        var unreadablePages: [Int] = []
        var unlocatable = 0
        var examinedOccurrences = 0
        var visited = 0
        var totalCharacters = 0
        var truncated = false
        let pageLimit = min(document.pageCount, limits.maxPages)
        if pageLimit < document.pageCount { truncated = true }

        pageLoop: for index in 0..<pageLimit {
            if token.isCancelled { break }
            guard let page = document.page(at: index) else {
                unreadablePages.append(index + 1)
                truncated = true
                continue
            }
            visited += 1
            let preliminaryLength = page.numberOfCharacters
            if preliminaryLength == 0 {
                noNativeText.append(index + 1)
                continue
            }
            if preliminaryLength > limits.maxCharactersPerPage ||
                totalCharacters > limits.maxTotalCharacters - preliminaryLength {
                textLimitPages.append(index + 1)
                truncated = true
                continue
            }
            var ocrMarker: CGPDFObjectRef?
            let savedOCR = page.pageRef?.dictionary.map {
                CGPDFDictionaryGetObject($0, "WPT_SearchableCopy", &ocrMarker)
            } ?? false
            guard let nativeText = page.string else {
                unreadablePages.append(index + 1)
                truncated = true
                continue
            }
            let length = (nativeText as NSString).length
            if length == 0 {
                noNativeText.append(index + 1)
                continue
            }
            if length > limits.maxCharactersPerPage ||
                totalCharacters > limits.maxTotalCharacters - length {
                textLimitPages.append(index + 1)
                truncated = true
                continue
            }
            totalCharacters += length
            let text = nativeText as NSString
            let searchable = NativeSearchText(nativeText)
            var offset = 0
            while offset < searchable.text.length {
                if token.isCancelled { break pageLoop }
                let found = searchable.text.range(
                    of: searchQuery, options: [.caseInsensitive, .diacriticInsensitive],
                    range: NSRange(location: offset, length: searchable.text.length - offset))
                if found.location == NSNotFound { break }
                offset = found.location + max(found.length, 1)
                examinedOccurrences += 1
                guard let sourceRange = searchable.sourceRange(for: found) else {
                    unlocatable += 1
                    continue
                }
                if isAmountQuery && !Self.hasAmountBoundaries(in: text, range: sourceRange) {
                    if examinedOccurrences >= limits.maxExaminedOccurrences {
                        truncated = true
                        break pageLoop
                    }
                    continue
                }
                if let match = occurrence(on: page, pageIndex: index, text: text,
                                          range: sourceRange, isSavedOCR: savedOCR) {
                    matches.append(match)
                } else {
                    unlocatable += 1
                }
                if matches.count >= limits.maxMatches {
                    truncated = true
                    break pageLoop
                }
                // A pathological searchable layer can contain many hits with
                // no usable page bounds; cap that work independently of the
                // number of locatable matches returned.
                if examinedOccurrences >= limits.maxExaminedOccurrences {
                    truncated = true
                    break pageLoop
                }
            }
        }
        let wasCancelled = token.isCancelled
        return OfflineFindReport(
            sourceSHA256: sourceSHA256, query: query, pageCount: document.pageCount,
            pagesVisited: visited, matches: matches, hitCountLowerBound: matches.count,
            truncated: truncated || wasCancelled, cancelled: wasCancelled,
            pagesWithoutNativeText: noNativeText,
            pagesSkippedForTextLimit: textLimitPages,
            pagesUnreadable: unreadablePages,
            unlocatableNativeHits: unlocatable
        )
    }

    private struct NativeSearchText {
        let text: NSString
        private let starts: [Int]
        private let ends: [Int]

        init(_ source: String) {
            let units = Array(source.utf16)
            var normalized: [UInt16] = []
            var starts: [Int] = []
            var ends: [Int] = []
            normalized.reserveCapacity(units.count)
            starts.reserveCapacity(units.count)
            ends.reserveCapacity(units.count)
            var whitespaceStart: Int?
            var whitespaceEnd = 0
            for (index, unit) in units.enumerated() {
                let blank = UnicodeScalar(Int(unit))
                    .map { CharacterSet.whitespacesAndNewlines.contains($0) } ?? false
                if blank {
                    if !normalized.isEmpty {
                        whitespaceStart = whitespaceStart ?? index
                        whitespaceEnd = index + 1
                    }
                    continue
                }
                if let start = whitespaceStart {
                    normalized.append(32)
                    starts.append(start)
                    ends.append(whitespaceEnd)
                    whitespaceStart = nil
                }
                normalized.append(unit)
                starts.append(index)
                ends.append(index + 1)
            }
            self.text = String(decoding: normalized, as: UTF16.self) as NSString
            self.starts = starts
            self.ends = ends
        }

        func sourceRange(for normalized: NSRange) -> NSRange? {
            guard normalized.location >= 0, normalized.length > 0,
                  NSMaxRange(normalized) <= starts.count else { return nil }
            let start = starts[normalized.location]
            let end = ends[NSMaxRange(normalized) - 1]
            return NSRange(location: start, length: end - start)
        }
    }

    private static func collapseWhitespace(_ raw: String) -> String {
        raw.split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    /// Reopen one physical page and its known UTF-16 range without scanning unrelated pages.
    func occurrence(pageIndex: Int, range: NSRange) throws -> OfflineFindMatch {
        guard let pdf = PDFDocument(data: snapshot), !pdf.isLocked,
              pageIndex >= 0, pageIndex < pdf.pageCount, let page = pdf.page(at: pageIndex),
              page.numberOfCharacters <= 20_000, let text = page.string as NSString?,
              text.length <= 20_000, range.location >= 0, range.length > 0,
              range.length <= text.length, range.location <= text.length - range.length
        else { throw OfflineFindError.unreadablePDF }
        var marker: CGPDFObjectRef?
        let savedOCR = page.pageRef?.dictionary.map {
            CGPDFDictionaryGetObject($0, "WPT_SearchableCopy", &marker)
        } ?? false
        guard let match = occurrence(on: page, pageIndex: pageIndex, text: text,
                                     range: range, isSavedOCR: savedOCR)
        else { throw OfflineFindError.unreadablePDF }
        return match
    }

    private func occurrence(on page: PDFPage, pageIndex: Int, text: NSString,
                            range: NSRange, isSavedOCR: Bool) -> OfflineFindMatch? {
        let expected = text.substring(with: range)
        guard let selection = page.selection(for: range), let selected = selection.string,
              Self.equivalentNativeText(selected, expected) else { return nil }
        let rects = selection.selectionsByLine().compactMap { Self.visualRect($0.bounds(for: page), on: page) }
        guard !rects.isEmpty else { return nil }
        let identity = "pdf-native-find-v1|\(sourceSHA256)|\(pageIndex)|\(range.location)|\(range.length)"
        let id = SHA256.hash(data: Data(identity.utf8)).map { String(format: "%02x", $0) }.joined()
        return OfflineFindMatch(id: id, sourceSHA256: sourceSHA256, text: expected,
            snippet: Self.snippet(in: text, around: range), physicalPageNumber: pageIndex + 1,
            logicalPageLabel: Self.displayLabel(page.label, fallback: pageIndex + 1),
            isSavedOCR: isSavedOCR, utf16Range: range, lineRects: rects)
    }

    private static func equivalentNativeText(_ selected: String, _ expected: String) -> Bool {
        let options: String.CompareOptions = [.caseInsensitive, .diacriticInsensitive]
        return collapseWhitespace(selected).folding(options: options, locale: nil) ==
            collapseWhitespace(expected).folding(options: options, locale: nil)
    }

    private static func isNumericAmountQuery(_ query: String) -> Bool {
        let allowed = CharacterSet(charactersIn: "0123456789,.$()+-")
        return query.unicodeScalars.contains(where: { ("0"..."9").contains(String($0)) }) &&
            query.unicodeScalars.allSatisfy { allowed.contains($0) }
    }

    private static func hasAmountBoundaries(in text: NSString, range: NSRange) -> Bool {
        func unit(_ index: Int) -> UInt16? {
            guard index >= 0 && index < text.length else { return nil }
            return text.character(at: index)
        }
        func alphanumeric(_ value: UInt16?) -> Bool {
            guard let value, let scalar = UnicodeScalar(Int(value)) else { return false }
            return CharacterSet.alphanumerics.contains(scalar)
        }
        func digit(_ value: UInt16?) -> Bool {
            guard let value else { return false }
            return value >= 48 && value <= 57
        }
        let before = unit(range.location - 1)
        let after = unit(NSMaxRange(range))
        // A comma or dot belongs to this same magnitude only when it joins
        // digits. Currency, signs, parentheses and sentence punctuation may
        // surround a complete magnitude without becoming part of the query.
        if alphanumeric(before) || alphanumeric(after) { return false }
        if (before == 44 || before == 46) && digit(unit(range.location - 2)) { return false }
        if (after == 44 || after == 46) && digit(unit(NSMaxRange(range) + 1)) { return false }
        return true
    }

    private static func snippet(in text: NSString, around found: NSRange) -> String {
        func lineBreak(_ unit: UInt16) -> Bool {
            unit == 10 || unit == 13 || unit == 0x85 || unit == 0x2028 || unit == 0x2029
        }
        var start = max(0, found.location - 48)
        if start < found.location {
            for index in stride(from: found.location - 1, through: start, by: -1) {
                if lineBreak(text.character(at: index)) {
                    start = index + 1
                    break
                }
            }
        }
        var end = min(text.length, NSMaxRange(found) + 80)
        if NSMaxRange(found) < end {
            for index in NSMaxRange(found)..<end {
                if lineBreak(text.character(at: index)) {
                    end = index
                    break
                }
            }
        }
        let surrounding = text.substring(with: NSRange(location: start, length: end - start))
        let normalized = surrounding.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        let clipped = String(normalized.prefix(160))
        return (start > 0 ? "…" : "") + clipped + (end < text.length ? "…" : "")
    }

    private static func displayLabel(_ raw: String?, fallback: Int) -> String {
        let normalized = (raw ?? String(fallback))
            .split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return String(normalized.prefix(128))
    }

    static func visualRect(_ rawRect: CGRect, on page: PDFPage) -> OfflineFindRect? {
        let crop = page.bounds(for: .cropBox)
        guard crop.width > 0, crop.height > 0, rawRect.width > 0, rawRect.height > 0 else {
            return nil
        }
        let clipped = rawRect.intersection(crop)
        guard !clipped.isNull, clipped.width > 0, clipped.height > 0 else { return nil }
        let corners = [
            CGPoint(x: clipped.minX, y: clipped.minY),
            CGPoint(x: clipped.minX, y: clipped.maxY),
            CGPoint(x: clipped.maxX, y: clipped.minY),
            CGPoint(x: clipped.maxX, y: clipped.maxY)
        ]
        let rotation = ((page.rotation % 360) + 360) % 360
        guard [0, 90, 180, 270].contains(rotation) else { return nil }
        let visual = corners.map { point -> CGPoint in
            let u = (point.x - crop.minX) / crop.width
            let v = (point.y - crop.minY) / crop.height
            switch rotation {
            case 90: return CGPoint(x: v, y: u)
            case 180: return CGPoint(x: 1 - u, y: v)
            case 270: return CGPoint(x: 1 - v, y: 1 - u)
            default: return CGPoint(x: u, y: 1 - v)
            }
        }
        guard let minX = visual.map(\.x).min(), let maxX = visual.map(\.x).max(),
              let minY = visual.map(\.y).min(), let maxY = visual.map(\.y).max() else { return nil }
        let x = max(0, min(1, minX))
        let y = max(0, min(1, minY))
        let width = max(0, min(1, maxX) - x)
        let height = max(0, min(1, maxY) - y)
        guard width > 0, height > 0 else { return nil }
        return OfflineFindRect(x: Double(x), y: Double(y),
                               width: Double(width), height: Double(height))
    }
}
