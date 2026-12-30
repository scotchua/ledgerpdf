import Foundation
import CoreGraphics
import CryptoKit

enum ReaderFootingError: Error {
    case snapshotTooLarge
    case unreadablePDF
    case sourceChanged
}

/// What the reader may honestly say. `clean` exists only for an explicit,
/// verified, empty register. Everything uncertain is `cannotConfirm`.
enum ReaderFootingConclusion: Equatable, Sendable {
    case noSession
    case cannotConfirm
    case clean
    case outstanding
}

struct ReaderFootingFollowUp: Equatable, Sendable {
    let actor: String
    let run: String?
    let reason: String
    let by: String
    let at: String
}

enum ReaderFootingLocation: Equatable, Sendable {
    /// Zero-based physical page, resolved from the stable page ID.
    case live(pageIndex: Int)
    /// A historical snapshot. It is never matched to a current page by number or label.
    case removed(pageNumber: Int, label: String)
    case unresolved(reason: String)
}

struct ReaderFootingRow: Equatable, Identifiable, Sendable {
    /// Unique within the report; the finding ID unless the file repeats it.
    let key: String
    let ordinal: Int
    let findingID: String
    let detail: String
    let author: String?
    let actor: String
    let run: String?
    let created: String
    let followUps: [ReaderFootingFollowUp]
    let location: ReaderFootingLocation
    let navigable: Bool
    var id: Int { ordinal }
}

/// A read-only view of the footing register saved in a LedgerPDF binder. It is
/// computed from the immutable opened bytes. Findings are independent of page
/// status, marks, tapes and follow-ups: a follow-up never closes a finding.
final class ReaderFootingReport: @unchecked Sendable {
    let sourceSHA256: String
    let pageCount: Int
    let conclusion: ReaderFootingConclusion
    let headline: String
    let notices: [String]
    let rows: [ReaderFootingRow]

    fileprivate init(sourceSHA256: String, pageCount: Int, conclusion: ReaderFootingConclusion,
                     headline: String, notices: [String], rows: [ReaderFootingRow]) {
        self.sourceSHA256 = sourceSHA256
        self.pageCount = pageCount
        self.conclusion = conclusion
        self.headline = headline
        self.notices = notices
        self.rows = rows
    }

    /// Byte-exact recheck so a stale or fabricated row can never become a target.
    func containsExact(_ row: ReaderFootingRow) -> Bool {
        guard rows.indices.contains(row.ordinal), rows[row.ordinal].ordinal == row.ordinal else { return false }
        let actual = rows[row.ordinal]
        guard actual.key.utf8.elementsEqual(row.key.utf8),
              actual.findingID.utf8.elementsEqual(row.findingID.utf8),
              actual.navigable == row.navigable else { return false }
        switch (actual.location, row.location) {
        case (.live(let a), .live(let b)): return a == b
        case (.removed(let n, let l), .removed(let m, let k)): return n == m && l.utf8.elementsEqual(k.utf8)
        case (.unresolved(let a), .unresolved(let b)): return a.utf8.elementsEqual(b.utf8)
        default: return false
        }
    }
}

// MARK: - Reading

enum ReaderFootingReader {
    static let carrierName = "workpaper.session.json"
    static let maximumCarrierBytes = 16 * 1024 * 1024
    static let maximumPages = 10_000
    static let maximumFindings = 2_000
    static let maximumFollowUps = 500
    static let maximumDetailUTF16 = 20_000
    static let envelopeVersion: Int64 = 1
    static let firstFindingFormat: Int64 = 8
    static let detachedFindingFormat: Int64 = 11
    static let lastKnownFormat: Int64 = 13

    fileprivate enum Carrier {
        case absent
        case unreadable(String)
        case bytes([UInt8])
    }

    fileprivate enum Outcome {
        case absent
        case invalid(String)
        case valid(SavedSession)
    }

    fileprivate struct RemovedSnapshot {
        let pageNumber: Int
        let label: String
    }

    fileprivate struct SavedFinding {
        let id: String
        let page: String
        let removed: RemovedSnapshot?
        let detail: String
        let author: String?
        let actor: String
        let run: String?
        let created: String
        let followUps: [ReaderFootingFollowUp]
    }

    fileprivate struct SavedSession {
        let pageIDs: [String]
        let registerPresent: Bool
        let findings: [SavedFinding]
        let unreadable: Int
        let truncated: Bool
        let geometryMatches: Bool
        let payloadHash: String
        let recordedGeometry: String
        let pageToken: String?
        let identityMetadata: [[UInt8]: SHA256.Digest]
    }

    static func read(snapshot: Data, sourceSHA256: String) throws -> ReaderFootingReport {
        guard snapshot.count <= LocalPDF.maximumBytes else { throw ReaderFootingError.snapshotTooLarge }
        guard digestHex(snapshot) == sourceSHA256 else { throw ReaderFootingError.sourceChanged }
        guard let provider = CGDataProvider(data: snapshot as CFData),
              let core = CGPDFDocument(provider), core.numberOfPages > 0,
              !core.isEncrypted else { throw ReaderFootingError.unreadablePDF }
        try Task.checkCancellation()
        let pageCount = core.numberOfPages
        guard pageCount <= maximumPages else {
            return ReaderFootingReport(
                sourceSHA256: sourceSHA256, pageCount: pageCount, conclusion: .cannotConfirm,
                headline: "Cannot confirm footing status.",
                notices: ["This PDF has more than \(maximumPages) pages, beyond what the reader verifies."],
                rows: [])
        }
        var index: Result<PDFBoundedAttachmentReader, Error>?
        func embeddedBytes(at path: [PDFBoundedAttachmentReader.Step]) -> Carrier {
            if index == nil {
                index = Result { try PDFBoundedAttachmentReader(snapshot: snapshot, limit: maximumCarrierBytes) }
            }
            do {
                guard let index else { return .unreadable("its physical attachment index is unavailable") }
                return .bytes(try index.get().bytes(at: path, named: carrierName))
            } catch let error as PDFBoundedAttachmentReader.ReadError {
                return .unreadable(error.reason)
            } catch {
                return .unreadable("its attachment is damaged, exceeds 16 MiB encoded or decoded, or uses an unsupported PDF structure")
            }
        }
        let documentCarrier = readDocumentCarrier(core, read: embeddedBytes)
        let pageCarrier = try readPageCarrier(core, read: embeddedBytes)
        try Task.checkCancellation()
        var flattened = false
        if let catalog = core.catalog {
            var flag: CGPDFBoolean = 0
            flattened = CGPDFDictionaryGetBoolean(catalog, "WPT_Flattened", &flag) && flag != 0
        }
        var anyCarrier = false
        for carrier in [documentCarrier, pageCarrier] {
            if case .absent = carrier { continue }
            anyCarrier = true
        }
        guard anyCarrier else {
            return ReaderFootingReport(
                sourceSHA256: sourceSHA256, pageCount: pageCount, conclusion: .noSession,
                headline: flattened
                    ? "This is a flattened LedgerPDF copy. Its session was removed on purpose."
                    : "This PDF has no saved LedgerPDF binder session.",
                notices: ["Footing exceptions are not available, and no clean conclusion is possible."],
                rows: [])
        }
        let actual = try geometryDigest(core)
        let outcomes = [try evaluate(documentCarrier, pageCount: pageCount, actualGeometry: actual),
                        try evaluate(pageCarrier, pageCount: pageCount, actualGeometry: actual)]
        return try assemble(outcomes, names: ["document", "page"], sourceSHA256: sourceSHA256, pdf: core)
    }

    static func digestHex(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    // MARK: Carriers

    private static func text(_ string: CGPDFStringRef) -> String? {
        guard let copy = CGPDFStringCopyTextString(string) else { return nil }
        return copy as String
    }

    private static func fileName(_ spec: CGPDFDictionaryRef) -> String {
        for key in ["UF", "F"] {
            var value: CGPDFStringRef?
            if CGPDFDictionaryGetString(spec, key, &value), let value, let name = text(value), !name.isEmpty {
                return name
            }
        }
        return ""
    }

    /// Document anchor: the EmbeddedFiles name tree, found by exact key.
    private typealias Step = PDFBoundedAttachmentReader.Step
    private static func readDocumentCarrier(_ pdf: CGPDFDocument, read: ([Step]) -> Carrier) -> Carrier {
        guard let catalog = pdf.catalog else { return .unreadable("the document catalog is missing") }
        var names: CGPDFDictionaryRef?
        guard CGPDFDictionaryGetDictionary(catalog, "Names", &names), let names else { return .absent }
        var tree: CGPDFDictionaryRef?
        guard CGPDFDictionaryGetDictionary(names, "EmbeddedFiles", &tree), let tree else { return .absent }
        var matches: [[Step]] = []
        var visited = 0
        var pairs = 0
        var invalid = false
        func visit(_ node: CGPDFDictionaryRef, _ depth: Int, path: [Step]) {
            visited += 1
            guard depth <= 16, visited <= 2048, !invalid else { invalid = true; return }
            var entries: CGPDFArrayRef?
            if CGPDFDictionaryGetArray(node, "Names", &entries), let entries {
                let count = CGPDFArrayGetCount(entries)
                guard count <= 8192, count % 2 == 0 else { invalid = true; return }
                for offset in stride(from: 0, to: count, by: 2) {
                    pairs += 1
                    guard pairs <= 4096 else { invalid = true; return }
                    var label: CGPDFStringRef?
                    guard CGPDFArrayGetString(entries, offset, &label), let label,
                          let key = text(label) else { invalid = true; return }
                    guard key.utf8.elementsEqual(carrierName.utf8) else { continue }
                    var spec: CGPDFDictionaryRef?
                    guard CGPDFArrayGetDictionary(entries, offset + 1, &spec), spec != nil else {
                        invalid = true
                        return
                    }
                    matches.append(path + [.key("Names"), .index(offset + 1)])
                }
            }
            var kids: CGPDFArrayRef?
            if CGPDFDictionaryGetArray(node, "Kids", &kids), let kids {
                let count = CGPDFArrayGetCount(kids)
                guard count <= 256 else { invalid = true; return }
                for offset in 0..<count {
                    var child: CGPDFDictionaryRef?
                    guard CGPDFArrayGetDictionary(kids, offset, &child), let child else {
                        invalid = true
                        return
                    }
                    visit(child, depth + 1, path: path + [.key("Kids"), .index(offset)])
                    if invalid { return }
                }
            }
        }
        visit(tree, 0, path: [.key("Names"), .key("EmbeddedFiles")])
        if invalid { return .unreadable("the attachment list is malformed or too large to inspect") }
        if matches.count > 1 { return .unreadable("the attachment name is ambiguous") }
        guard let path = matches.first else { return .absent }
        return read(path)
    }

    /// Page anchor: the page /AF array, bounded per page. Two matches are ambiguous.
    private static func readPageCarrier(_ pdf: CGPDFDocument, read: ([Step]) -> Carrier) throws -> Carrier {
        var matches: [(page: CGPDFDictionaryRef, index: Int)] = []
        var invalid = false
        for number in 1...pdf.numberOfPages {
            if number & 0xFF == 0 { try Task.checkCancellation() }
            guard let page = pdf.page(at: number), let dictionary = page.dictionary else {
                invalid = true
                continue
            }
            var object: CGPDFObjectRef?
            guard CGPDFDictionaryGetObject(dictionary, "AF", &object), object != nil else { continue }
            var array: CGPDFArrayRef?
            guard CGPDFDictionaryGetArray(dictionary, "AF", &array), let array else {
                invalid = true
                continue
            }
            let count = CGPDFArrayGetCount(array)
            guard count <= 64 else { invalid = true; continue }
            for offset in 0..<count {
                var spec: CGPDFDictionaryRef?
                guard CGPDFArrayGetDictionary(array, offset, &spec), let spec else { continue }
                if fileName(spec).utf8.elementsEqual(carrierName.utf8) { matches.append((dictionary, offset)) }
            }
        }
        if invalid { return .unreadable("a page's attachment list is malformed") }
        if matches.count > 1 { return .unreadable("the attachment name is ambiguous") }
        guard let match = matches.first else { return .absent }
        guard let catalog = pdf.catalog, let path = pagePath(match.page, in: catalog) else {
            return .unreadable("its physical page attachment could not be located")
        }
        return read(path + [.key("AF"), .index(match.index)])
    }

    /// Recover the selected page's exact path through /Pages/.../Kids. The
    /// physical reader follows that same path from the immutable snapshot.
    private static func pagePath(_ page: CGPDFDictionaryRef, in catalog: CGPDFDictionaryRef) -> [Step]? {
        var root: CGPDFDictionaryRef?
        guard CGPDFDictionaryGetDictionary(catalog, "Pages", &root), let root else { return nil }
        var current = page
        var offsets: [Int] = []
        while current != root {
            var parent: CGPDFDictionaryRef?
            var kids: CGPDFArrayRef?
            guard offsets.count < 32, CGPDFDictionaryGetDictionary(current, "Parent", &parent), let parent,
                  CGPDFDictionaryGetArray(parent, "Kids", &kids), let kids,
                  CGPDFArrayGetCount(kids) <= maximumPages else { return nil }
            var position: Int?
            for index in 0..<CGPDFArrayGetCount(kids) {
                var child: CGPDFDictionaryRef?
                if CGPDFArrayGetDictionary(kids, index, &child), child == current {
                    guard position == nil else { return nil }
                    position = index
                }
            }
            guard let position else { return nil }
            offsets.append(position)
            current = parent
        }
        var path: [Step] = [.key("Pages")]
        for offset in offsets.reversed() { path += [.key("Kids"), .index(offset)] }
        return path
    }

    // MARK: Geometry (page-geometry-v1)

    /// Python spells `round(float(v), 3)` through `json.dumps`. A %.3f conversion
    /// is correctly rounded on the exact binary value, as Python's is, and
    /// Swift's description is the same shortest round-trip repr below 1e9.
    private static func pythonFloat(_ value: Double) -> String? {
        guard value.isFinite, abs(value) < 1e9,
              let rounded = Double(String(format: "%.3f", value)) else { return nil }
        return "\(rounded)"
    }

    /// Direct page-dictionary key only (no inheritance). `[]` for an absent key;
    /// nil when the value is something this reader cannot spell exactly.
    private static func directBox(_ dictionary: CGPDFDictionaryRef, _ key: String) -> [String]? {
        var object: CGPDFObjectRef?
        guard CGPDFDictionaryGetObject(dictionary, key, &object), object != nil else { return [] }
        var array: CGPDFArrayRef?
        guard CGPDFDictionaryGetArray(dictionary, key, &array), let array else { return nil }
        let count = CGPDFArrayGetCount(array)
        guard count == 4 else { return nil }
        var spelled: [String] = []
        for offset in 0..<count {
            var number: CGPDFReal = 0
            guard CGPDFArrayGetNumber(array, offset, &number), let text = pythonFloat(Double(number)) else { return nil }
            spelled.append(text)
        }
        return spelled
    }

    /// nil means this reader cannot reproduce the writer's fingerprint, which is
    /// treated as a mismatch and never as agreement.
    private static func geometryDigest(_ pdf: CGPDFDocument) throws -> String? {
        var hasher = SHA256()
        for index in 0..<pdf.numberOfPages {
            if index & 0xFF == 0 { try Task.checkCancellation() }
            guard let page = pdf.page(at: index + 1), let dictionary = page.dictionary,
                  let media = directBox(dictionary, "MediaBox"), !media.isEmpty,
                  let cropBox = directBox(dictionary, "CropBox") else { return nil }
            let crop = cropBox.isEmpty ? media : cropBox
            var rotation = 0
            var rotateObject: CGPDFObjectRef?
            if CGPDFDictionaryGetObject(dictionary, "Rotate", &rotateObject), rotateObject != nil {
                var value: CGPDFInteger = 0
                guard CGPDFDictionaryGetInteger(dictionary, "Rotate", &value),
                      (-999_999_999...999_999_999).contains(value) else { return nil }
                rotation = ((Int(value) % 360) + 360) % 360
            }
            let line = "{\"crop\":[\(crop.joined(separator: ","))],\"i\":\(index)," +
                "\"media\":[\(media.joined(separator: ","))],\"rotate\":\(rotation)}"
            hasher.update(data: Data(line.utf8))
        }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }

    /// Same-sized pages can change places without changing the geometry hash.
    /// Verify the desktop writer's direct page stamps in saved order. Only
    /// page-level navigation is supported here.
    private static func pageStampsMatch(_ pdf: CGPDFDocument, pageIDs: [String], token: String?) throws -> Bool {
        guard let token, isLowerHex(token, count: 32), pageIDs.count == pdf.numberOfPages else { return false }
        for (index, id) in pageIDs.enumerated() {
            if index & 0xFF == 0 { try Task.checkCancellation() }
            var stamp: CGPDFStringRef?
            guard let dictionary = pdf.page(at: index + 1)?.dictionary,
                  CGPDFDictionaryGetString(dictionary, "WPT_Page", &stamp), let stamp, let value = text(stamp),
                  value.utf8.elementsEqual("\(token):\(id)".utf8) else { return false }
        }
        return true
    }

    // MARK: Envelope and session validation

    private static func isLowerHex(_ value: String, count: Int) -> Bool {
        value.utf8.count == count && value.utf8.allSatisfy { ($0 >= 0x30 && $0 <= 0x39) || ($0 >= 0x61 && $0 <= 0x66) }
    }

    private static func evaluate(_ carrier: Carrier, pageCount: Int, actualGeometry: String?) throws -> Outcome {
        switch carrier {
        case .absent: return .absent
        case .unreadable(let reason): return .invalid(reason)
        case .bytes(let raw): return try evaluate(raw: raw, pageCount: pageCount, actualGeometry: actualGeometry)
        }
    }

    private static func evaluate(raw: [UInt8], pageCount: Int, actualGeometry: String?) throws -> Outcome {
        guard raw.count <= maximumCarrierBytes else { return .invalid("it is larger than the reader verifies") }
        guard String(bytes: raw, encoding: .utf8) != nil else { return .invalid("it is not valid UTF-8 text") }
        let document: StrictJSONDocument
        do {
            document = try StrictJSONParser.parse(raw)
        } catch is CancellationError {
            throw CancellationError()
        } catch StrictJSONError.duplicateKey {
            return .invalid("it repeats a key, so its meaning is ambiguous")
        } catch StrictJSONError.tooLarge, StrictJSONError.tooDeep {
            return .invalid("it exceeds the reader's structure limits")
        } catch {
            return .invalid("it is not readable JSON")
        }
        guard let envelope = document.root.objectValue,
              envelope.value("wpt_session_version")?.intValue == envelopeVersion else {
            return .invalid("its envelope version is unsupported")
        }
        guard let recordedHash = envelope.value("payload_sha256")?.stringValue, isLowerHex(recordedHash, count: 64),
              let fingerprint = envelope.value("binder_fingerprint")?.objectValue,
              fingerprint.value("algo")?.stringValue == "page-geometry-v1",
              let recordedGeometry = fingerprint.value("sha256")?.stringValue, isLowerHex(recordedGeometry, count: 64),
              let session = envelope.value("session")?.objectValue,
              let range = document.topLevelRanges.first(where: { $0.key.utf8.elementsEqual("session".utf8) })?.range else {
            return .invalid("its envelope is incomplete")
        }
        // The writer hashes Python's compact, sorted, ASCII-escaped session. It
        // embeds those same bytes, so the exact member bytes are hashed; a native
        // re-serialization would change float and Unicode spellings.
        guard document.nativeSessionEncoding else {
            return .invalid("its session is not in the writer's supported checksum encoding")
        }
        let digest = raw[range].withUnsafeBytes { SHA256.hash(data: $0) }
            .map { String(format: "%02x", $0) }.joined()
        guard digest == recordedHash else { return .invalid("its checksum does not match") }

        guard let version = session.value("formatVersion")?.intValue else {
            return .invalid("its format version is missing")
        }
        guard version <= lastKnownFormat else { return .invalid("it was written by a newer format (\(version))") }
        guard version >= firstFindingFormat else {
            return .invalid("it predates saved footing findings, and its legacy journal is not read here")
        }
        guard let pages = session.value("pages")?.arrayValue, pages.count <= maximumPages else {
            return .invalid("its page list is missing or too large")
        }
        var pageIDs: [String] = []
        for page in pages {
            guard let id = page.objectValue?.value("id")?.stringValue, !id.isEmpty else {
                return .invalid("a saved page has no stable ID")
            }
            pageIDs.append(id)
        }
        var findings: [SavedFinding] = []
        var unreadable = 0
        var truncated = false
        var registerPresent = false
        if let register = session.value("footingExceptions") {
            guard let items = register.arrayValue else { return .invalid("its footing register is malformed") }
            registerPresent = true
            if !items.isEmpty && pages.isEmpty { return .invalid("its findings have no page to carry them") }
            truncated = items.count > maximumFindings
            for item in items.prefix(maximumFindings) {
                if let finding = parseFinding(item), consistent(finding, version: version) {
                    findings.append(finding)
                } else {
                    unreadable += 1
                }
            }
        }
        let geometryMatches = actualGeometry != nil && recordedGeometry == actualGeometry &&
            pages.count == pageCount
        // The session checksum excludes these envelope fields. Compare their
        // exact JSON values across the two copies before trusting either one.
        var identityMetadata: [[UInt8]: SHA256.Digest] = [:]
        for member in document.topLevelRanges where member.key.utf8.elementsEqual("page_token".utf8) ||
            member.key.utf8.starts(with: "evidence_".utf8) {
            identityMetadata[Array(member.key.utf8)] = raw[member.range].withUnsafeBytes { SHA256.hash(data: $0) }
        }
        return .valid(SavedSession(
            pageIDs: pageIDs, registerPresent: registerPresent,
            findings: findings, unreadable: unreadable, truncated: truncated,
            geometryMatches: geometryMatches, payloadHash: recordedHash, recordedGeometry: recordedGeometry,
            pageToken: envelope.value("page_token")?.stringValue, identityMetadata: identityMetadata))
    }

    /// The removal snapshot is only meaningful from the detached-finding format.
    private static func consistent(_ finding: SavedFinding, version: Int64) -> Bool {
        finding.removed == nil || version >= detachedFindingFormat
    }

    private static let findingKeys: Set<String> = [
        "actor", "run", "id", "page", "removedPage", "detail", "tapeId", "markId",
        "author", "created", "followUps"
    ]
    private static let followUpKeys: Set<String> = ["actor", "run", "reason", "by", "at"]

    /// Outer nil means malformed; inner nil means absent.
    private static func optionalText(_ object: StrictJSONObject, _ key: String,
                                     nonEmpty: Bool, limit: Int) -> String?? {
        guard let value = object.value(key) else { return .some(nil) }
        guard let text = value.stringValue, text.utf16.count <= limit,
              !nonEmpty || !text.isEmpty else { return nil }
        return .some(text)
    }

    private static func trimmedNonEmpty(_ value: String) -> Bool {
        !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// Attribution is a pair: an agent has a run, a human never does.
    private static func attribution(_ object: StrictJSONObject) -> (actor: String, run: String?)? {
        guard let actor = object.value("actor")?.stringValue, actor == "human" || actor == "agent",
              let run = optionalText(object, "run", nonEmpty: true, limit: 1024),
              (actor == "agent") == (run != nil) else { return nil }
        return (actor, run)
    }

    private static func parseFinding(_ value: StrictJSON) -> SavedFinding? {
        guard let object = value.objectValue, object.hasOnlyKeys(findingKeys),
              let who = attribution(object),
              let id = object.value("id")?.stringValue, !id.isEmpty, id.utf16.count <= 1024,
              let page = object.value("page")?.stringValue, !page.isEmpty, page.utf16.count <= 1024,
              let detail = object.value("detail")?.stringValue, trimmedNonEmpty(detail),
              detail.utf16.count <= maximumDetailUTF16,
              let created = object.value("created")?.stringValue, isUTCDateTime(created),
              optionalText(object, "tapeId", nonEmpty: true, limit: 1024) != nil,
              optionalText(object, "markId", nonEmpty: true, limit: 1024) != nil,
              let author = optionalText(object, "author", nonEmpty: false, limit: 4096),
              let rawFollowUps = object.value("followUps")?.arrayValue,
              rawFollowUps.count <= maximumFollowUps else { return nil }
        var removed: RemovedSnapshot?
        if let snapshot = object.value("removedPage") {
            guard let details = snapshot.objectValue, details.hasOnlyKeys(["pageNumber", "label"]),
                  let number = details.value("pageNumber")?.intValue,
                  (1...9_007_199_254_740_991).contains(number),
                  let label = details.value("label")?.stringValue,
                  label.utf16.count <= 2048, label.unicodeScalars.count <= 1024 else { return nil }
            removed = RemovedSnapshot(pageNumber: Int(number), label: label)
        }
        var followUps: [ReaderFootingFollowUp] = []
        for raw in rawFollowUps {
            guard let item = raw.objectValue, item.hasOnlyKeys(followUpKeys), let by = attribution(item),
                  let reason = item.value("reason")?.stringValue, trimmedNonEmpty(reason),
                  reason.utf16.count <= maximumDetailUTF16,
                  let responder = item.value("by")?.stringValue, trimmedNonEmpty(responder),
                  responder.utf16.count <= 1024,
                  let at = item.value("at")?.stringValue, isUTCDateTime(at) else { return nil }
            followUps.append(ReaderFootingFollowUp(actor: by.actor, run: by.run, reason: reason,
                                                   by: responder, at: at))
        }
        return SavedFinding(id: id, page: page, removed: removed, detail: detail, author: author,
                            actor: who.actor, run: who.run, created: created, followUps: followUps)
    }

    /// `YYYY-MM-DDTHH:MM:SS[.fff]Z`, the only form the desktop schema writes.
    static func isUTCDateTime(_ value: String) -> Bool {
        let b = Array(value.utf8)
        guard b.count >= 20, b.count <= 40, b[b.count - 1] == 0x5A else { return false }
        func number(_ from: Int, _ length: Int) -> Int? {
            var result = 0
            for offset in from..<from + length {
                guard b[offset] >= 0x30, b[offset] <= 0x39 else { return nil }
                result = result * 10 + Int(b[offset] - 0x30)
            }
            return result
        }
        guard b[4] == 0x2D, b[7] == 0x2D, b[10] == 0x54, b[13] == 0x3A, b[16] == 0x3A,
              let year = number(0, 4), let month = number(5, 2), let day = number(8, 2),
              let hour = number(11, 2), let minute = number(14, 2), let second = number(17, 2),
              (1...12).contains(month), hour < 24, minute < 60, second < 60 else { return false }
        if b.count > 20 {
            guard b[19] == 0x2E, b.count >= 22 else { return false }
            guard (20..<b.count - 1).allSatisfy({ b[$0] >= 0x30 && b[$0] <= 0x39 }) else { return false }
        } else if b[19] != 0x5A { return false }
        let leap = (year % 4 == 0 && year % 100 != 0) || year % 400 == 0
        let days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
        return (1...days).contains(day)
    }

    // MARK: Assembly

    private static func assemble(_ outcomes: [Outcome], names: [String], sourceSHA256: String,
                                 pdf: CGPDFDocument) throws -> ReaderFootingReport {
        let pageCount = pdf.numberOfPages
        func report(_ conclusion: ReaderFootingConclusion, _ headline: String, _ notices: [String],
                    _ rows: [ReaderFootingRow] = []) -> ReaderFootingReport {
            ReaderFootingReport(sourceSHA256: sourceSHA256, pageCount: pageCount, conclusion: conclusion,
                                headline: headline, notices: notices, rows: rows)
        }
        var valid: [SavedSession] = []
        var failures: [String] = []
        for (outcome, name) in zip(outcomes, names) {
            switch outcome {
            case .absent: break
            case .valid(let session): valid.append(session)
            case .invalid(let reason): failures.append("The \(name) copy of the saved session is unusable: \(reason).")
            }
        }
        guard let session = valid.first else {
            return report(.cannotConfirm, "Cannot confirm footing status.", failures)
        }
        if valid.count == 2 && (valid[0].payloadHash != valid[1].payloadHash ||
                                valid[0].recordedGeometry != valid[1].recordedGeometry ||
                                valid[0].identityMetadata != valid[1].identityMetadata) {
            return report(.cannotConfirm, "Cannot confirm footing status.", [
                "The two saved copies of the session disagree.",
                "No jump or clean conclusion is offered."
            ])
        }

        var positions: [[UInt8]: [Int]] = [:]
        for (index, id) in session.pageIDs.enumerated() { positions[Array(id.utf8), default: []].append(index) }
        let pageIDsUnique = positions.values.allSatisfy { $0.count == 1 }
        let mappingTrusted = try (session.geometryMatches && pageIDsUnique &&
                                  pageStampsMatch(pdf, pageIDs: session.pageIDs, token: session.pageToken))
        var idCounts: [[UInt8]: Int] = [:]
        for finding in session.findings { idCounts[Array(finding.id.utf8), default: 0] += 1 }

        var rows: [ReaderFootingRow] = []
        for (ordinal, finding) in session.findings.enumerated() {
            let matches = positions[Array(finding.page.utf8)] ?? []
            let duplicateFinding = (idCounts[Array(finding.id.utf8)] ?? 0) > 1
            let location: ReaderFootingLocation
            if let removed = finding.removed {
                // A removal snapshot can never resolve to a current page by number or label.
                location = matches.isEmpty
                    ? .removed(pageNumber: removed.pageNumber, label: removed.label)
                    : .unresolved(reason: "This finding says its page was removed, but that page ID is still in the binder.")
            } else if matches.count == 1 {
                location = .live(pageIndex: matches[0])
            } else if matches.isEmpty {
                location = .unresolved(reason: "This finding's page is not in the saved page list.")
            } else {
                location = .unresolved(reason: "This finding's page ID is duplicated in the saved page list.")
            }
            var navigable = false
            if case .live(let index) = location {
                navigable = mappingTrusted && !duplicateFinding && index >= 0 && index < pageCount
            }
            rows.append(ReaderFootingRow(
                key: duplicateFinding ? "\(finding.id)#\(ordinal)" : finding.id, ordinal: ordinal,
                findingID: finding.id, detail: finding.detail, author: finding.author,
                actor: finding.actor, run: finding.run, created: finding.created,
                followUps: finding.followUps, location: location, navigable: navigable))
        }

        var notices = failures
        if !session.geometryMatches {
            notices.append("The binder's pages no longer match the layout saved with its findings. Jumps are turned off.")
        }
        if !pageIDsUnique {
            notices.append("The saved page list repeats a page ID. Jumps are turned off.")
        }
        if session.geometryMatches && pageIDsUnique && !mappingTrusted {
            notices.append("The saved page identities could not be verified. Jumps are turned off.")
        }
        if idCounts.values.contains(where: { $0 > 1 }) {
            notices.append("Some finding IDs are repeated. Those rows cannot be opened.")
        }
        if session.unreadable > 0 {
            notices.append("\(session.unreadable) saved \(session.unreadable == 1 ? "entry" : "entries") could not be read, so this list may be incomplete.")
        }
        if session.truncated {
            notices.append("Only the first \(maximumFindings) findings are shown.")
        }
        let unresolved = rows.filter { if case .unresolved = $0.location { return true }; return false }.count
        if unresolved > 0 {
            notices.append("\(unresolved) \(unresolved == 1 ? "finding has" : "findings have") a damaged page reference and cannot be opened.")
        }

        guard session.registerPresent else {
            return report(.cannotConfirm, "Cannot confirm footing status.",
                          ["This session has no footing register, so absence of findings is not evidence." ] + notices)
        }
        if rows.isEmpty {
            if session.unreadable > 0 || session.truncated || !mappingTrusted || !failures.isEmpty {
                return report(.cannotConfirm, "Cannot confirm footing status.", notices)
            }
            return report(.clean, "No saved footing exceptions in this binder's verified register.", notices)
        }
        let removed = rows.filter { if case .removed = $0.location { return true }; return false }.count
        let headline = "\(rows.count) saved footing \(rows.count == 1 ? "exception" : "exceptions") outstanding" +
            (removed > 0 ? " · \(removed) on a removed page" : "")
        return report(.outstanding, headline, notices, rows)
    }
}
