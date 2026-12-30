import Foundation
import CoreGraphics
import CryptoKit
import PDFKit

extension LocalPDF {
    private static let maximumDraftSources = 256

    @MainActor
    func draftData(for tape: CalculatorTape) throws -> Data {
        var verified: [String: (source: TapeSource, reference: CalculatorTape.DraftSource)] = [:]
        return try tape.encodeDraft(digest: sourceSHA256, sessionID: tapeSessionID) { source in
            if let prior = verified[source.matchID] {
                guard prior.source == source else { throw CalculatorTape.DraftError.unverified }
                return prior.reference
            }
            guard verified.count < Self.maximumDraftSources else { throw CalculatorTape.DraftError.sizeLimit }
            guard let evidence = verifiedTapeEvidence(for: source) else { throw CalculatorTape.DraftError.unverified }
            let reference = Self.draftReference(for: evidence)
            verified[source.matchID] = (evidence.source, reference)
            return reference
        }
    }

    @MainActor
    func restoredTape(from data: Data) throws -> CalculatorTape {
        var verified: [CalculatorTape.DraftSource: TapeSource] = [:]
        return try CalculatorTape.decodeDraft(data, digest: sourceSHA256, sessionID: tapeSessionID) { reference in
            if let source = verified[reference] { return source }
            guard verified.count < Self.maximumDraftSources else { throw CalculatorTape.DraftError.sizeLimit }
            guard reference.matchID.utf8.count == 64, reference.evidenceID.utf8.count == 64,
                  reference.location >= 0, (1...21).contains(reference.length),
                  let evidence = tapeEvidence(on: reference.pageIndex,
                      range: NSRange(location: reference.location, length: reference.length)),
                  Self.draftReference(for: evidence) == reference
            else { throw CalculatorTape.DraftError.unverified }
            verified[reference] = evidence.source
            return evidence.source
        }
    }

    private static func draftReference(for evidence: TapeEvidence) -> CalculatorTape.DraftSource {
        // Preserve exact geometry and token spelling by fingerprinting the
        // checked evidence. Recreate all display properties with PDFKit on resume.
        let source = evidence.source
        var identity = Data("tape-evidence-v1|\(source.cents)|\(source.rotation)|".utf8)
        for rect in [source.crop, evidence.bounds, source.rect] {
            for component in [rect.origin.x, rect.origin.y, rect.size.width, rect.size.height] {
                // Rectangle equality treats both representations of zero alike.
                let bits = component == 0 ? 0 : Double(component).bitPattern
                withUnsafeBytes(of: bits.bigEndian) { identity.append(contentsOf: $0) }
            }
        }
        identity.append(contentsOf: source.text.utf8)
        let evidenceID = SHA256.hash(data: identity).map { String(format: "%02x", $0) }.joined()
        return CalculatorTape.DraftSource(pageIndex: source.pageIndex, location: source.range.location,
                                          length: source.range.length, matchID: source.matchID, evidenceID: evidenceID)
    }

    /// The Find row is a candidate. Re-derive its evidence from the open
    /// PDF before showing it for the user's visual confirmation.
    func tapeSource(for match: OfflineFindMatch) -> TapeSource? {
        guard match.sourceSHA256 == sourceSHA256, !match.isSavedOCR,
              match.physicalPageNumber > 0, match.physicalPageNumber <= pageCount,
              let evidence = tapeEvidence(on: match.physicalPageNumber - 1, range: match.utf16Range),
              evidence.match.id == match.id, evidence.match.lineRects == match.lineRects,
              evidence.match.text.utf8.elementsEqual(match.text.utf8),
              evidence.match.snippet.utf8.elementsEqual(match.snippet.utf8),
              evidence.match.logicalPageLabel.utf8.elementsEqual(match.logicalPageLabel.utf8)
        else { return nil }
        return evidence.source
    }

    func verifiedTapeMatch(for source: TapeSource) -> OfflineFindMatch? {
        verifiedTapeEvidence(for: source)?.match
    }

    @discardableResult
    func go(toTapeSource source: TapeSource, from viewport: NavigationViewport) -> NavigationTarget? {
        guard viewport.pageIndex == currentPageIndex, let visiblePage = page(at: currentPageIndex),
              Self.validTapeRect(visiblePage.cropBox),
              viewport.center.x.isFinite, viewport.center.y.isFinite,
              viewport.center.x >= visiblePage.cropBox.minX, viewport.center.x <= visiblePage.cropBox.maxX,
              viewport.center.y >= visiblePage.cropBox.minY, viewport.center.y <= visiblePage.cropBox.maxY,
              viewport.relativeZoom.isFinite, viewport.relativeZoom > 0,
              let evidence = verifiedTapeEvidence(for: source) else { return nil }
        // The measured viewport has passed the same bounds as navigation's Back
        // snapshot. Same-page source jumps also preserve the reading position.
        return go(toPage: evidence.source.pageIndex, point: evidence.center, from: viewport,
                  recordReadingPosition: true)
    }

    private struct TapeEvidence {
        let source: TapeSource
        let match: OfflineFindMatch
        let bounds: CGRect
        var center: CGPoint { CGPoint(x: bounds.midX, y: bounds.midY) }
    }

    private func verifiedTapeEvidence(for source: TapeSource) -> TapeEvidence? {
        guard source.sessionID == tapeSessionID, source.digest == sourceSHA256,
              let evidence = tapeEvidence(on: source.pageIndex, range: source.range),
              evidence.source == source else { return nil }
        return evidence
    }

    /// Bounded to one page of the opened immutable PDF. Reuse its snapshot
    /// digest and Find's occurrence format, then apply stricter amount rules.
    private func tapeEvidence(on index: Int, range: NSRange) -> TapeEvidence? {
        let maxPageCharacters = 20_000
        // The longest signed Int64 cents spelling needs 21 UTF-16 units.
        guard index >= 0, index < pageCount, let page = document.page(at: index),
              range.location >= 0, (1...21).contains(range.length),
              (1...maxPageCharacters).contains(page.numberOfCharacters),
              !OfflinePDFSearchWorker.hasSavedOCR(on: page),
              let text = page.string as NSString?, text.length <= maxPageCharacters,
              range.location <= text.length - range.length else { return nil }
        let token = text.substring(with: range)
        guard let cents = CalculatorTape.parse(token), Self.hasExactAmountContext(in: text, range: range)
        else { return nil }
        let crop = page.bounds(for: .cropBox)
        let rotation = ((page.rotation % 360) + 360) % 360
        guard Self.validTapeRect(crop), [0, 90, 180, 270].contains(rotation),
              let selection = page.selection(for: range), selection.string == token,
              selection.numberOfTextRanges(on: page) == 1,
              selection.selectionsByLine().count == 1 else { return nil }
        // PDFKit may include a synthetic trailing separator in a selection's
        // reported range. Verify the requested UTF-16 units and their bounds.
        let bounds = selection.bounds(for: page)
        guard Self.validTapeRect(bounds), crop.contains(bounds),
              Self.hasContinuousGlyphBounds(on: page, text: text, range: range, crop: crop),
              let visual = OfflinePDFSearchWorker.visualRect(bounds, on: page),
              let match = OfflinePDFSearchWorker.occurrence(on: page, pageIndex: index,
                  digest: sourceSHA256, text: text, range: range, isSavedOCR: false),
              match.lineRects == [visual] else { return nil }
        let rect = CGRect(x: visual.x, y: visual.y, width: visual.width, height: visual.height)
        let source = TapeSource(sessionID: tapeSessionID, digest: sourceSHA256, pageIndex: index,
                                range: range, matchID: match.id, cents: cents, text: token,
                                snippet: match.snippet, crop: crop, rotation: rotation, rect: rect)
        return TapeEvidence(source: source, match: match, bounds: bounds)
    }

    private static func validTapeRect(_ rect: CGRect) -> Bool {
        [rect.minX, rect.minY, rect.maxX, rect.maxY].allSatisfy(\.isFinite) &&
            rect.width > 0 && rect.height > 0 && !rect.isNull && !rect.isInfinite
    }

    /// Reject multi-column or multi-line selections even if their extracted
    /// string happens to parse. PDFSelection uses Find's UTF-16 address space.
    private static func hasContinuousGlyphBounds(on page: PDFPage, text: NSString,
                                                  range: NSRange, crop: CGRect) -> Bool {
        var previous: CGRect?
        for position in range.location..<NSMaxRange(range) {
            let unit = NSRange(location: position, length: 1)
            guard let glyph = page.selection(for: unit), glyph.string == text.substring(with: unit)
            else { return false }
            let bounds = glyph.bounds(for: page)
            guard validTapeRect(bounds), crop.contains(bounds) else { return false }
            if let previous {
                let overlap = min(bounds.maxY, previous.maxY) - max(bounds.minY, previous.minY)
                let gap = bounds.minX - previous.maxX
                guard bounds.midX > previous.midX, overlap >= 0.5 * min(bounds.height, previous.height),
                      gap <= max(bounds.width, previous.width) else { return false }
            }
            previous = bounds
        }
        return true
    }

    /// Restrict the first slice to a plain signed decimal token. Account-style
    /// parentheses, grouping, currency affixes and percent notation can change
    /// its meaning. Check the actual same-line context, not the display snippet.
    private static func hasExactAmountContext(in text: NSString, range: NSRange) -> Bool {
        let line = text.lineRange(for: range)
        let before = text.substring(with: NSRange(location: line.location,
                                                  length: range.location - line.location))
        let after = text.substring(with: NSRange(location: NSMaxRange(range),
                                                 length: NSMaxRange(line) - NSMaxRange(range)))
        if let last = before.last, !last.isWhitespace, last != ":", last != ";" { return false }
        var suffix = after[...]
        if let first = suffix.first, !first.isWhitespace {
            guard ",.;:".contains(first), after.dropFirst().first?.isWhitespace ?? true else { return false }
            suffix = suffix.dropFirst()
        }
        let left = before.reversed().drop(while: \.isWhitespace)
        let right = suffix.drop(while: \.isWhitespace)
        func isAffix(_ character: Character) -> Bool {
            "+-−–—‐‒﹣－＋±∓%٪％‰‱/*×÷".contains(character) ||
                character.unicodeScalars.contains { $0.properties.generalCategory == .currencySymbol }
        }
        if left.first.map(isAffix) == true || right.first.map(isAffix) == true { return false }
        // Whitespace may be a grouping or implicit sign separator.
        if left.first?.isNumber == true || right.first?.isNumber == true { return false }
        let prefixWord = String(left.prefix(while: \.isLetter).reversed()).lowercased()
        let suffixWord = String(right.prefix(while: \.isLetter)).lowercased()
        if ["cr", "dr"].contains(prefixWord) || ["cr", "dr", "percent", "pct"].contains(suffixWord) {
            return false
        }
        if suffixWord == "per", right.dropFirst(3).drop(while: \.isWhitespace).lowercased().hasPrefix("cent") {
            return false
        }
        var depth = 0
        for character in before {
            if "(（".contains(character) { depth += 1 }
            if ")）".contains(character), depth > 0 { depth -= 1 }
        }
        return depth == 0 && right.first.map { !")）".contains($0) } != false
    }
}
