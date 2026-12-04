import Foundation
import CoreGraphics
import CryptoKit
import PDFKit
import zlib

/// An in-memory, append-only sticky-note edit for a deliberately narrow class
/// of ordinary PDFs. The caller owns source currency and exclusive publication.
struct PDFNoteCopyResult {
    let data: Data
    let sourceSHA256: String
    let outputSHA256: String
    let noteID: String
    let pageIndex: Int
    /// Unrotated source-page PDF coordinates.
    let rect: CGRect
}

struct PDFNoteCopyEligibility {
    let eligible: Bool
    let pageCount: Int
    let reason: String?
}

enum PDFNoteCopyError: LocalizedError {
    case unsupported(String)
    case invalidPage
    case invalidPoint
    case invalidContents
    case invalidHighlight
    case invalidInk
    case verificationFailed

    var errorDescription: String? {
        switch self {
        case .unsupported(let reason): return reason
        case .invalidPage: return "Choose one physical page in the opened PDF."
        case .invalidPoint: return "Tap a point inside the visible page."
        case .invalidContents: return "Enter 1–1000 printable characters for this note."
        case .invalidHighlight: return "Select 1–32 distinct text lines inside the visible page."
        case .invalidInk: return "Draw 1–24 visible strokes inside the page."
        case .verificationFailed: return "The annotated copy could not be verified."
        }
    }
}

private struct PDFSpan {
    let start: Int
    let end: Int
}

private struct PDFRef: Hashable {
    let number: Int
    let generation: Int
    var source: String { "\(number) \(generation) R" }
}

private struct PDFXRefEntry {
    let offset: Int
    let generation: Int
}

/// Tokenizes only ordinary uncompressed PDF objects. Streams are never parsed
/// as syntax, and unsupported cross-reference formats are refused.
private struct PDFCursor {
    let bytes: Data
    var position: Int
    let end: Int
    var tokens = 0
    var permitsEscapedNameValues = false

    init(_ bytes: Data, position: Int, end: Int? = nil) {
        self.bytes = bytes
        self.position = position
        self.end = end ?? bytes.count
    }

    private func blank(_ value: UInt8) -> Bool {
        value == 0 || value == 9 || value == 10 || value == 12 ||
        value == 13 || value == 32
    }
    private func delimiter(_ value: UInt8) -> Bool {
        [UInt8(ascii: "("), UInt8(ascii: ")"), UInt8(ascii: "<"),
         UInt8(ascii: ">"), UInt8(ascii: "["), UInt8(ascii: "]"),
         UInt8(ascii: "{"), UInt8(ascii: "}"), UInt8(ascii: "/"),
         UInt8(ascii: "%")].contains(value)
    }

    mutating func skip() {
        while position < end {
            if blank(bytes[position]) { position += 1; continue }
            if bytes[position] == UInt8(ascii: "%") {
                while position < end && bytes[position] != 10 && bytes[position] != 13 {
                    position += 1
                }
                continue
            }
            break
        }
    }

    mutating func word() throws -> String {
        skip()
        let start = position
        while position < end && !blank(bytes[position]) && !delimiter(bytes[position]) {
            position += 1
        }
        guard position > start, position - start <= 128,
              let value = String(bytes: bytes[start..<position], encoding: .ascii) else {
            throw PDFNoteCopyError.unsupported("This PDF uses unsupported object syntax.")
        }
        return value
    }

    mutating func expect(_ value: String) throws {
        guard try word() == value else {
            throw PDFNoteCopyError.unsupported("This PDF uses unsupported object syntax.")
        }
    }

    mutating func value(depth: Int = 0) throws -> PDFSpan {
        skip()
        tokens += 1
        guard depth <= 20 && tokens <= 100_000 && position < end else {
            throw PDFNoteCopyError.unsupported("This PDF object is too deeply nested or large.")
        }
        let start = position
        let current = bytes[position]
        if current == UInt8(ascii: "<") && position + 1 < end &&
           bytes[position + 1] == UInt8(ascii: "<") {
            _ = try dictionary(depth: depth + 1)
        } else if current == UInt8(ascii: "[") {
            position += 1
            while true {
                skip()
                guard position < end else {
                    throw PDFNoteCopyError.unsupported("This PDF has an unfinished array.")
                }
                if bytes[position] == UInt8(ascii: "]") { position += 1; break }
                _ = try value(depth: depth + 1)
            }
        } else if current == UInt8(ascii: "(") {
            position += 1
            var level = 1
            while position < end && level > 0 {
                let unit = bytes[position]
                position += 1
                if unit == UInt8(ascii: "\\") {
                    if position < end { position += 1 }
                } else if unit == UInt8(ascii: "(") {
                    level += 1
                } else if unit == UInt8(ascii: ")") {
                    level -= 1
                }
                if level > 20 {
                    throw PDFNoteCopyError.unsupported("This PDF string is too deeply nested.")
                }
            }
            guard level == 0 else {
                throw PDFNoteCopyError.unsupported("This PDF has an unfinished string.")
            }
        } else if current == UInt8(ascii: "<") {
            position += 1
            while position < end && bytes[position] != UInt8(ascii: ">") { position += 1 }
            guard position < end else {
                throw PDFNoteCopyError.unsupported("This PDF has an unfinished hex string.")
            }
            position += 1
        } else if current == UInt8(ascii: "/") {
            position += 1
            while position < end && !blank(bytes[position]) && !delimiter(bytes[position]) {
                if bytes[position] == UInt8(ascii: "#") && !permitsEscapedNameValues {
                    // PDF name escapes can alias a structural key or action
                    // under a different byte spelling. This narrow writer
                    // refuses them wherever it parses object syntax.
                    throw PDFNoteCopyError.unsupported("This PDF uses ambiguous escaped names.")
                }
                position += 1
            }
        } else {
            let first = try word()
            if Int(first) != nil {
                let saved = position
                if let second = try? word(), Int(second) != nil,
                   let marker = try? word(), marker == "R" {
                    // The three tokens form one indirect reference.
                } else {
                    position = saved
                }
            }
        }
        return PDFSpan(start: start, end: position)
    }

    mutating func dictionary(depth: Int = 0) throws -> [String: PDFSpan] {
        skip()
        guard position + 1 < end, bytes[position] == UInt8(ascii: "<"),
              bytes[position + 1] == UInt8(ascii: "<") else {
            throw PDFNoteCopyError.unsupported("This PDF object is not an ordinary dictionary.")
        }
        position += 2
        var entries: [String: PDFSpan] = [:]
        while true {
            skip()
            guard position + 1 < end else {
                throw PDFNoteCopyError.unsupported("This PDF dictionary is unfinished.")
            }
            if bytes[position] == UInt8(ascii: ">") &&
               bytes[position + 1] == UInt8(ascii: ">") {
                position += 2
                return entries
            }
            guard bytes[position] == UInt8(ascii: "/") else {
                throw PDFNoteCopyError.unsupported("This PDF dictionary has a malformed key.")
            }
            let keySpan = try value(depth: depth + 1)
            guard let key = String(bytes: bytes[keySpan.start..<keySpan.end], encoding: .ascii),
                  key.count <= 128, !key.contains("#"), entries[key] == nil else {
                throw PDFNoteCopyError.unsupported("This PDF dictionary has an unsafe key.")
            }
            entries[key] = try value(depth: depth + 1)
            if entries.count > 512 {
                throw PDFNoteCopyError.unsupported("This PDF dictionary has too many entries.")
            }
        }
    }
}

private struct PDFStructure {
    let bytes: Data
    let xrefOffset: Int
    let entries: [Int: PDFXRefEntry]
    let size: Int
    let root: PDFRef
    let info: PDFRef?
    let firstID: Data?
    var pages: [PDFRef] = []

    init(_ source: Data, attachmentIndexOnly: Bool = false) throws {
        let maximumObjects = attachmentIndexOnly ? 100_000 : 20_000
        let maximumBytes = attachmentIndexOnly ? 128 * 1024 * 1024 : 32 * 1024 * 1024
        // Share the opened snapshot's storage. Rebase a nonzero-index Data slice.
        let bytes = source.startIndex == 0 ? source : Data(source)
        guard bytes.count >= 32, bytes.count <= maximumBytes,
              bytes.starts(with: Array("%PDF-".utf8)) else {
            if attachmentIndexOnly { throw PDFBoundedAttachmentReader.ReadError.unsupportedIndex }
            throw PDFNoteCopyError.unsupported("Native annotation copies support ordinary PDFs up to 32 MiB.")
        }
        if Array(bytes.prefix(min(bytes.count, 2048)))
            .containsSubsequence(Array("/Linearized".utf8)) {
            throw PDFNoteCopyError.unsupported("Linearized PDFs need a new ordinary copy before native annotations.")
        }
        let marker = Array("startxref".utf8)
        let lower = max(0, bytes.count - 4096)
        var start: Int?
        for offset in stride(from: bytes.count - marker.count, through: lower, by: -1) {
            if Array(bytes[offset..<(offset + marker.count)]) == marker {
                start = offset + marker.count
                break
            }
        }
        guard let start else {
            throw PDFNoteCopyError.unsupported("This PDF lacks an ordinary cross-reference table.")
        }
        var trailerCursor = PDFCursor(bytes, position: start)
        let xrefOffset = try Int(trailerCursor.word()) ?? -1
        guard xrefOffset >= 0 && xrefOffset < bytes.count else {
            throw PDFNoteCopyError.unsupported("This PDF has an invalid cross-reference offset.")
        }
        var cursor = PDFCursor(bytes, position: xrefOffset)
        try cursor.expect("xref")
        var entries: [Int: PDFXRefEntry] = [:]
        var seen: Set<Int> = []
        var objectZeroIsFree = false
        while true {
            let head = try cursor.word()
            if head == "trailer" { break }
            guard let first = Int(head), let count = Int(try cursor.word()),
                  first >= 0, first < maximumObjects, count > 0,
                  count <= maximumObjects - first else {
                if attachmentIndexOnly { throw PDFBoundedAttachmentReader.ReadError.objectLimit }
                throw PDFNoteCopyError.unsupported("This PDF has an oversized cross-reference table.")
            }
            for number in first..<(first + count) {
                if attachmentIndexOnly && number.isMultiple(of: 1024) { try Task.checkCancellation() }
                guard let offset = Int(try cursor.word()), let generation = Int(try cursor.word()),
                      generation >= 0 && generation <= 65535 else {
                    throw PDFNoteCopyError.unsupported("This PDF has a malformed cross-reference entry.")
                }
                let state = try cursor.word()
                guard state == "n" || state == "f", seen.insert(number).inserted else {
                    throw PDFNoteCopyError.unsupported("This PDF has duplicate or invalid object entries.")
                }
                if number == 0 {
                    guard state == "f", generation == 65535 else {
                        throw PDFNoteCopyError.unsupported("The PDF has no valid free object-zero entry.")
                    }
                    objectZeroIsFree = true
                }
                if state == "n" {
                    guard number > 0, offset > 0 && offset < xrefOffset else {
                        throw PDFNoteCopyError.unsupported("This PDF has an invalid object offset.")
                    }
                    entries[number] = PDFXRefEntry(offset: offset, generation: generation)
                }
            }
        }
        let trailer = try cursor.dictionary()
        if attachmentIndexOnly, let span = trailer["/Size"],
           let size = Self.integer(bytes, span), size > maximumObjects {
            throw PDFBoundedAttachmentReader.ReadError.objectLimit
        }
        guard trailer["/Prev"] == nil, trailer["/XRefStm"] == nil,
              trailer["/Encrypt"] == nil,
              let sizeSpan = trailer["/Size"],
              let size = Self.integer(bytes, sizeSpan), size >= 2 && size <= maximumObjects,
              objectZeroIsFree, seen.allSatisfy({ $0 < size }),
              let rootSpan = trailer["/Root"], let root = Self.reference(bytes, rootSpan),
              root.generation == 0 else {
            throw PDFNoteCopyError.unsupported(
                "Native annotation copies require one unsigned, unencrypted, classic PDF revision."
            )
        }
        let allowedTrailer = Set(["/Size", "/Root", "/Info", "/ID"])
        guard Set(trailer.keys).isSubset(of: allowedTrailer) else {
            throw PDFNoteCopyError.unsupported("This PDF has unsupported trailer metadata.")
        }
        let info = trailer["/Info"].flatMap { Self.reference(bytes, $0) }
        if trailer["/Info"] != nil && info == nil {
            throw PDFNoteCopyError.unsupported("This PDF has an invalid Info reference.")
        }
        for (number, entry) in entries {
            var header = PDFCursor(bytes, position: entry.offset)
            guard try Int(header.word()) == number,
                  try Int(header.word()) == entry.generation,
                  try header.word() == "obj" else {
                throw PDFNoteCopyError.unsupported("An in-use PDF object header does not match its cross-reference.")
            }
        }
        let firstID: Data?
        if let span = trailer["/ID"] {
            var idCursor = PDFCursor(bytes, position: span.start, end: span.end)
            idCursor.skip()
            guard idCursor.position < span.end,
                  bytes[idCursor.position] == UInt8(ascii: "[") else {
                throw PDFNoteCopyError.unsupported("The PDF has an invalid document ID.")
            }
            idCursor.position += 1
            let first = try idCursor.value()
            let second = try idCursor.value()
            func byteString(_ span: PDFSpan) -> Bool {
                guard span.end - span.start > 2 && span.end - span.start <= 128 else { return false }
                if bytes[span.start] == UInt8(ascii: "(") {
                    return bytes[span.end - 1] == UInt8(ascii: ")")
                }
                return bytes[span.start] == UInt8(ascii: "<") &&
                    bytes[span.start + 1] != UInt8(ascii: "<") &&
                    bytes[span.end - 1] == UInt8(ascii: ">")
            }
            idCursor.skip()
            guard idCursor.position < span.end,
                  bytes[idCursor.position] == UInt8(ascii: "]"),
                  idCursor.position + 1 == span.end,
                  byteString(first), byteString(second) else {
                throw PDFNoteCopyError.unsupported("The PDF has an invalid document ID.")
            }
            firstID = Data(bytes[first.start..<first.end])
        } else {
            firstID = nil
        }
        self.bytes = bytes
        self.xrefOffset = xrefOffset
        self.entries = entries
        self.size = size
        self.root = root
        self.info = info
        self.firstID = firstID
        if attachmentIndexOnly { return }
        let catalog = try objectDictionary(root).entries
        guard name(catalog["/Type"]) == "/Catalog",
              let pageRootSpan = catalog["/Pages"],
              let pageRoot = reference(pageRootSpan) else {
            throw PDFNoteCopyError.unsupported("This PDF has no ordinary page tree.")
        }
        let forbiddenCatalog = ["/AcroForm", "/StructTreeRoot", "/MarkInfo", "/Perms",
                                "/Collection", "/AF", "/Names", "/OpenAction", "/AA",
                                "/OCProperties", "/Metadata", "/PieceInfo"]
        guard forbiddenCatalog.allSatisfy({ catalog[$0] == nil }) &&
              !catalog.keys.contains(where: { $0.hasPrefix("/WPT_") }) else {
            throw PDFNoteCopyError.unsupported(
                "Native annotation copies are unavailable for forms, tags, attachments, actions or private review PDFs."
            )
        }
        var found: [PDFRef] = []
        var visited: Set<PDFRef> = []
        try walkPages(pageRoot, parent: nil, depth: 0, visited: &visited, found: &found)
        guard !found.isEmpty && found.count <= 200 else {
            throw PDFNoteCopyError.unsupported("Native annotation copies support PDFs of 1–200 ordinary pages.")
        }
        self.pages = found
        try preflightOutlines(catalog)
        try preflightAnnotations()
        let forbiddenBytes = ["/WPT_", "/ByteRange", "/EmbeddedFile", "/Filespec",
                              "/JavaScript", "/Launch", "/RichMedia", "/XFA"]
        guard forbiddenBytes.allSatisfy({
            bytes.range(of: Data($0.utf8)) == nil
        }) else {
            throw PDFNoteCopyError.unsupported(
                "Native annotation copies are unavailable for private, signed, attached, scripted or dynamic PDFs."
            )
        }
        guard let provider = CGDataProvider(data: source as CFData),
              let core = CGPDFDocument(provider),
              core.numberOfPages == found.count && !core.isEncrypted,
              let pdf = PDFDocument(data: source),
              pdf.pageCount == found.count && !pdf.isLocked else {
            throw PDFNoteCopyError.unsupported("This PDF could not be safely reopened.")
        }
    }

    private static func integer(_ bytes: Data, _ span: PDFSpan) -> Int? {
        Int(String(decoding: bytes[span.start..<span.end], as: UTF8.self)
            .trimmingCharacters(in: .whitespacesAndNewlines))
    }
    private static func reference(_ bytes: Data, _ span: PDFSpan) -> PDFRef? {
        let parts = String(decoding: bytes[span.start..<span.end], as: UTF8.self)
            .split(whereSeparator: \.isWhitespace)
        guard parts.count == 3, parts[2] == "R",
              let number = Int(parts[0]), let generation = Int(parts[1]),
              number > 0, generation >= 0 else { return nil }
        return PDFRef(number: number, generation: generation)
    }
    func reference(_ span: PDFSpan) -> PDFRef? { Self.reference(bytes, span) }
    func integer(_ span: PDFSpan) -> Int? { Self.integer(bytes, span) }
    func name(_ span: PDFSpan?) -> String? {
        guard let span else { return nil }
        return String(bytes: bytes[span.start..<span.end], encoding: .ascii)
    }
    func raw(_ span: PDFSpan) -> Data { Data(bytes[span.start..<span.end]) }

    func objectValue(_ ref: PDFRef) throws -> PDFSpan {
        guard ref.generation == 0, let entry = entries[ref.number],
              entry.generation == ref.generation else {
            throw PDFNoteCopyError.unsupported("This PDF uses unsupported object generations.")
        }
        var cursor = PDFCursor(bytes, position: entry.offset)
        guard try Int(cursor.word()) == ref.number,
              try Int(cursor.word()) == ref.generation else {
            throw PDFNoteCopyError.unsupported("A PDF object does not match its cross-reference.")
        }
        try cursor.expect("obj")
        let value = try cursor.value()
        try cursor.expect("endobj")
        return value
    }

    func objectDictionary(_ ref: PDFRef) throws -> (span: PDFSpan, entries: [String: PDFSpan]) {
        let span = try objectValue(ref)
        var cursor = PDFCursor(bytes, position: span.start, end: span.end)
        let entries = try cursor.dictionary()
        guard cursor.position == span.end else {
            throw PDFNoteCopyError.unsupported("This PDF page dictionary is malformed.")
        }
        return (span, entries)
    }

    func arrayReferences(_ span: PDFSpan) throws -> [PDFRef] {
        var cursor = PDFCursor(bytes, position: span.start, end: span.end)
        cursor.skip()
        guard cursor.position < span.end, bytes[cursor.position] == UInt8(ascii: "[") else {
            throw PDFNoteCopyError.unsupported("This PDF has unsupported annotation or page references.")
        }
        cursor.position += 1
        var result: [PDFRef] = []
        while true {
            cursor.skip()
            guard cursor.position < span.end else {
                throw PDFNoteCopyError.unsupported("This PDF has an unfinished reference array.")
            }
            if bytes[cursor.position] == UInt8(ascii: "]") { break }
            let value = try cursor.value()
            guard let ref = reference(value), ref.generation == 0, result.count < 1000 else {
                throw PDFNoteCopyError.unsupported("This PDF has unsupported reference arrays.")
            }
            result.append(ref)
        }
        return result
    }

    private func walkPages(_ ref: PDFRef, parent: PDFRef?, depth: Int, visited: inout Set<PDFRef>,
                           found: inout [PDFRef]) throws {
        guard depth <= 20, visited.insert(ref).inserted else {
            throw PDFNoteCopyError.unsupported("This PDF has a cyclic or deep page tree.")
        }
        let dictionary = try objectDictionary(ref).entries
        guard dictionary["/Parent"].flatMap(reference) == parent,
              dictionary["/Parent"] == nil || parent != nil else {
            throw PDFNoteCopyError.unsupported("A PDF page is outside its declared page tree.")
        }
        switch name(dictionary["/Type"]) {
        case "/Page":
            guard dictionary["/AA"] == nil, dictionary["/Metadata"] == nil,
                  dictionary["/PieceInfo"] == nil,
                  !dictionary.keys.contains(where: { $0.hasPrefix("/WPT_") }) else {
                throw PDFNoteCopyError.unsupported("This PDF page has unsafe actions or private data.")
            }
            found.append(ref)
            guard found.count <= 200 else {
                throw PDFNoteCopyError.unsupported("This PDF has too many pages for native annotations.")
            }
        case "/Pages":
            guard let kidsSpan = dictionary["/Kids"],
                  let countSpan = dictionary["/Count"],
                  let count = integer(countSpan), count >= 1 && count <= 200 else {
                throw PDFNoteCopyError.unsupported("This PDF page tree has an invalid count.")
            }
            let kids = try arrayReferences(kidsSpan)
            guard !kids.isEmpty else {
                throw PDFNoteCopyError.unsupported("This PDF page tree has no children.")
            }
            let before = found.count
            for child in kids {
                try walkPages(child, parent: ref, depth: depth + 1,
                              visited: &visited, found: &found)
            }
            guard found.count - before == count else {
                throw PDFNoteCopyError.unsupported("This PDF page tree count does not match its pages.")
            }
        default:
            throw PDFNoteCopyError.unsupported("This PDF has an unsupported page tree object.")
        }
    }

    func annotations(on ref: PDFRef) throws -> [PDFRef] {
        let dictionary = try objectDictionary(ref).entries
        guard let annots = dictionary["/Annots"] else { return [] }
        if let indirect = reference(annots) {
            return try arrayReferences(objectValue(indirect))
        }
        return try arrayReferences(annots)
    }

    private func destination(_ span: PDFSpan) throws {
        var cursor = PDFCursor(bytes, position: span.start, end: span.end)
        cursor.skip()
        guard cursor.position < span.end,
              bytes[cursor.position] == UInt8(ascii: "[") else {
            throw PDFNoteCopyError.unsupported("Native annotation copies require direct local page destinations.")
        }
        cursor.position += 1
        let pageSpan = try cursor.value()
        guard let target = reference(pageSpan), pages.contains(target) else {
            throw PDFNoteCopyError.unsupported("A destination targets an unknown or remote page.")
        }
        let modeSpan = try cursor.value()
        let required: Int
        switch name(modeSpan) {
        case "/XYZ": required = 3
        case "/FitR": required = 4
        case "/FitH", "/FitV", "/FitBH", "/FitBV": required = 1
        case "/Fit", "/FitB": required = 0
        default:
            throw PDFNoteCopyError.unsupported("A destination uses an unsupported view mode.")
        }
        cursor.skip()
        // The remaining operands are explicit numeric positions or null; a
        // nested action after the mode is not a destination.
        for _ in 0..<required {
            let operand = try cursor.value()
            let text = String(decoding: bytes[operand.start..<operand.end], as: UTF8.self)
            guard text == "null" || Double(text)?.isFinite == true else {
                throw PDFNoteCopyError.unsupported("A destination has unsafe position operands.")
            }
            cursor.skip()
        }
        guard cursor.position + 1 == span.end,
              bytes[cursor.position] == UInt8(ascii: "]") else {
            throw PDFNoteCopyError.unsupported("A destination array is malformed.")
        }
    }

    private func preflightOutlines(_ catalog: [String: PDFSpan]) throws {
        guard let rootSpan = catalog["/Outlines"] else { return }
        guard let outlineRoot = reference(rootSpan) else {
            throw PDFNoteCopyError.unsupported("This PDF has an unsupported outline tree.")
        }
        let rootEntries = try objectDictionary(outlineRoot).entries
        guard name(rootEntries["/Type"]) == nil || name(rootEntries["/Type"]) == "/Outlines",
              rootEntries["/Count"].flatMap(integer).map({ (-200...200).contains($0) }) ??
                (rootEntries["/Count"] == nil),
              Set(rootEntries.keys).isSubset(of: ["/Type", "/First", "/Last", "/Count"]) else {
            throw PDFNoteCopyError.unsupported("This PDF has an unsafe outline root.")
        }
        var seen: Set<PDFRef> = []
        func walk(_ first: PDFRef, parent: PDFRef, depth: Int) throws -> PDFRef {
            guard depth <= 20 else {
                throw PDFNoteCopyError.unsupported("This PDF has a deep outline tree.")
            }
            var current = first
            var previous: PDFRef?
            while true {
                guard seen.insert(current).inserted, seen.count <= 200 else {
                    throw PDFNoteCopyError.unsupported("This PDF has cyclic or oversized outlines.")
                }
                let item = try objectDictionary(current).entries
                let title = item["/Title"]
                guard item["/Parent"].flatMap(reference) == parent,
                      let title, title.end - title.start <= 4096,
                      bytes[title.start] == UInt8(ascii: "(") ||
                        bytes[title.start] == UInt8(ascii: "<"),
                      item["/Count"].flatMap(integer).map({ (-200...200).contains($0) }) ??
                        (item["/Count"] == nil),
                      Set(item.keys).isSubset(of: ["/Title", "/Parent", "/Prev", "/Next",
                                                   "/First", "/Last", "/Count", "/Dest", "/A",
                                                   "/C", "/F"]),
                      item["/Dest"] == nil || item["/A"] == nil,
                      item["/Prev"].flatMap(reference) == previous,
                      item["/Prev"] == nil || previous != nil else {
                    throw PDFNoteCopyError.unsupported("This PDF has unsafe outline navigation.")
                }
                if let dest = item["/Dest"] { try destination(dest) }
                if let action = item["/A"] {
                    let entries: [String: PDFSpan]
                    if let indirect = reference(action) {
                        entries = try objectDictionary(indirect).entries
                    } else {
                        var cursor = PDFCursor(bytes, position: action.start, end: action.end)
                        entries = try cursor.dictionary()
                    }
                    guard name(entries["/S"]) == "/GoTo", let target = entries["/D"],
                          entries["/Type"] == nil || name(entries["/Type"]) == "/Action",
                          Set(entries.keys).isSubset(of: ["/Type", "/S", "/D"]) else {
                        throw PDFNoteCopyError.unsupported("This PDF has a dynamic outline action.")
                    }
                    try destination(target)
                }
                if let child = item["/First"] {
                    guard let childRef = reference(child), let last = item["/Last"].flatMap(reference),
                          try walk(childRef, parent: current, depth: depth + 1) == last else {
                        throw PDFNoteCopyError.unsupported("This PDF has a malformed outline branch.")
                    }
                } else if item["/Last"] != nil {
                    throw PDFNoteCopyError.unsupported("This PDF has a malformed outline branch.")
                }
                guard let next = item["/Next"] else { return current }
                guard let nextRef = reference(next) else {
                    throw PDFNoteCopyError.unsupported("This PDF has a malformed outline sibling.")
                }
                previous = current
                current = nextRef
            }
        }
        if let first = rootEntries["/First"] {
            guard let firstRef = reference(first), let last = rootEntries["/Last"].flatMap(reference),
                  try walk(firstRef, parent: outlineRoot, depth: 0) == last else {
                throw PDFNoteCopyError.unsupported("This PDF has a malformed outline tree.")
            }
        } else if rootEntries["/Last"] != nil {
            throw PDFNoteCopyError.unsupported("This PDF has a malformed outline tree.")
        }
    }

    private func preflightAnnotations() throws {
        var seen: Set<PDFRef> = []
        for page in pages {
            for annotation in try annotations(on: page) {
                let dictionary = try objectDictionary(annotation).entries
                guard seen.insert(annotation).inserted,
                      name(dictionary["/Type"]) == "/Annot",
                      let subtype = name(dictionary["/Subtype"]),
                      ["/Link", "/Text", "/Stamp", "/Ink", "/Square", "/Circle",
                       "/Highlight", "/Underline", "/StrikeOut"].contains(subtype),
                      dictionary["/AA"] == nil,
                      dictionary["/OC"] == nil,
                      dictionary["/RichContents"] == nil,
                      dictionary["/FS"] == nil,
                      !dictionary.keys.contains(where: { $0.hasPrefix("/WPT_") }),
                      dictionary["/P"].flatMap(reference).map({ $0 == page }) ??
                        (dictionary["/P"] == nil) else {
                    throw PDFNoteCopyError.unsupported(
                        "This PDF has an unsupported or dynamic annotation."
                    )
                }
                if let direct = dictionary["/Dest"] {
                    guard subtype == "/Link" else {
                        throw PDFNoteCopyError.unsupported("This PDF annotation has an unsafe destination.")
                    }
                    try destination(direct)
                }
                if let action = dictionary["/A"] {
                    guard subtype == "/Link" else {
                        throw PDFNoteCopyError.unsupported("This PDF annotation has an unsafe action.")
                    }
                    let actionEntries: [String: PDFSpan]
                    if let indirect = reference(action) {
                        actionEntries = try objectDictionary(indirect).entries
                    } else {
                        var cursor = PDFCursor(bytes, position: action.start, end: action.end)
                        actionEntries = try cursor.dictionary()
                    }
                    let kind = name(actionEntries["/S"])
                    guard ["/GoTo", "/URI"].contains(kind ?? ""),
                          actionEntries["/Type"] == nil || name(actionEntries["/Type"]) == "/Action",
                          Set(actionEntries.keys).isSubset(of: ["/Type", "/S", "/D", "/URI"]),
                          actionEntries["/Next"] == nil else {
                        throw PDFNoteCopyError.unsupported(
                            "Native annotation copies refuse scripted, remote or launch link actions."
                        )
                    }
                    if kind == "/GoTo" {
                        guard let dest = actionEntries["/D"], actionEntries["/URI"] == nil else {
                            throw PDFNoteCopyError.unsupported("This PDF has an invalid local link.")
                        }
                        try destination(dest)
                    } else {
                        guard actionEntries["/D"] == nil, let uri = actionEntries["/URI"],
                              bytes[uri.start] == UInt8(ascii: "("),
                              bytes[uri.end - 1] == UInt8(ascii: ")") else {
                            throw PDFNoteCopyError.unsupported("This PDF has an unsafe URI link.")
                        }
                        let rawURI = bytes[(uri.start + 1)..<(uri.end - 1)]
                        guard rawURI.count <= 2048,
                              rawURI.allSatisfy({ $0 >= 0x21 && $0 <= 0x7e && $0 != 0x5c }),
                              (rawURI.starts(with: Array("https://".utf8)) ||
                               rawURI.starts(with: Array("http://".utf8))) else {
                            throw PDFNoteCopyError.unsupported("Native annotation copies support only ordinary web links.")
                        }
                    }
                }
            }
        }
    }
}

private extension Array where Element == UInt8 {
    func containsSubsequence(_ sequence: [UInt8]) -> Bool {
        guard !sequence.isEmpty, sequence.count <= count else { return false }
        return indices.dropLast(sequence.count - 1).contains { index in
            self[index..<(index + sequence.count)].elementsEqual(sequence)
        }
    }
}

private struct AppendedPDFAnnotation {
    let data: Data
    let priorAnnotations: [PDFRef]
}

/// The single append path for the narrow native note and highlight writers.
/// It replaces only the chosen page dictionary's /Annots reference, then adds
/// one appearance, annotation and annotation-array object in a new revision.
/// Read the new revision itself before handing its bytes to a repair-tolerant PDF reader.
private func verifyAnnotationRevision(_ output: Data, prefix: Int, previous: Int,
                                      root: PDFRef, size: Int, bodies: [Int: Data]) throws {
    let tail = Data(output.dropFirst(prefix))
    let marker = Data("startxref\n".utf8)
    let eof = Data("%%EOF\n".utf8)
    guard tail.suffix(eof.count) == eof, let offsetField = tail.range(of: marker, options: .backwards),
          offsetField.upperBound < tail.endIndex - eof.count,
          let absolute = Int(String(decoding: tail[offsetField.upperBound..<(tail.endIndex - eof.count)],
                                    as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)),
          absolute >= prefix, absolute - prefix < offsetField.lowerBound else {
        throw PDFNoteCopyError.verificationFailed
    }
    let bytes = tail
    let xref = absolute - prefix
    var cursor = PDFCursor(bytes, position: xref, end: offsetField.lowerBound)
    try cursor.expect("xref")
    var found = Set<Int>()
    while true {
        let firstWord = try cursor.word()
        if firstWord == "trailer" { break }
        guard let first = Int(firstWord), let count = Int(try cursor.word()), first > 0,
              first < size, count > 0, count <= bodies.count, count <= size - first
        else { throw PDFNoteCopyError.verificationFailed }
        for number in first..<(first + count) {
            guard let offset = Int(try cursor.word()), offset >= prefix, offset - prefix < xref,
                  try cursor.word() == "00000", try cursor.word() == "n",
                  let body = bodies[number], found.insert(number).inserted
            else { throw PDFNoteCopyError.verificationFailed }
            let expected = Data("\(number) 0 obj\n".utf8) + body + Data("\nendobj\n".utf8)
            let relative = offset - prefix
            guard expected.count <= xref - relative,
                  tail[relative..<(relative + expected.count)].elementsEqual(expected)
            else { throw PDFNoteCopyError.verificationFailed }
        }
    }
    let trailer = try cursor.dictionary()
    func value(_ key: String) -> String? {
        trailer[key].map { String(decoding: bytes[$0.start..<$0.end], as: UTF8.self) }
    }
    cursor.skip()
    guard cursor.position == offsetField.lowerBound, found == Set(bodies.keys),
          value("/Size") == String(size), value("/Prev") == String(previous),
          value("/Root") == root.source, trailer["/ID"] != nil
    else { throw PDFNoteCopyError.verificationFailed }
}

private func appendPDFAnnotation(snapshot: Data, structure: PDFStructure,
                                 pageIndex: Int, annotationID: String,
                                 appearanceBody: Data,
                                 annotationBody: (Int, PDFRef) -> Data) throws -> AppendedPDFAnnotation {
    let pageRef = structure.pages[pageIndex]
    let originalPage = try structure.objectDictionary(pageRef)
    let priorAnnotations = try structure.annotations(on: pageRef)
    let appearanceNumber = structure.size
    let annotationNumber = structure.size + 1
    let annotsNumber = structure.size + 2
    guard annotsNumber < 20_000, pageRef.number < structure.size else {
        throw PDFNoteCopyError.unsupported("This PDF has too many objects for an annotation.")
    }
    let newAnnotsRef = PDFRef(number: annotsNumber, generation: 0)
    let pageBody: Data
    if let old = originalPage.entries["/Annots"] {
        pageBody = Data(structure.bytes[originalPage.span.start..<old.start]) +
            Data(newAnnotsRef.source.utf8) +
            Data(structure.bytes[old.end..<originalPage.span.end])
    } else {
        let end = originalPage.span.end
        pageBody = Data(structure.bytes[originalPage.span.start..<(end - 2)]) +
            Data((" /Annots " + newAnnotsRef.source + " ").utf8) +
            Data(structure.bytes[(end - 2)..<end])
    }
    let annotationRefs = (priorAnnotations + [PDFRef(number: annotationNumber, generation: 0)])
        .map(\.source).joined(separator: " ")
    let annotsBody = Data(("[ " + annotationRefs + " ]").utf8)

    var output = snapshot
    if output.last != 10 { output.append(10) }
    var offsets: [Int: Int] = [:]
    func appendObject(_ number: Int, _ body: Data) {
        offsets[number] = output.count
        output.append(Data("\(number) 0 obj\n".utf8))
        output.append(body)
        output.append(Data("\nendobj\n".utf8))
    }
    let markup = annotationBody(appearanceNumber, pageRef)
    appendObject(appearanceNumber, appearanceBody)
    appendObject(annotationNumber, markup)
    appendObject(annotsNumber, annotsBody)
    appendObject(pageRef.number, pageBody)
    let newXref = output.count
    var xref = "xref\n"
    let sorted = offsets.keys.sorted()
    var groupStart = 0
    while groupStart < sorted.count {
        var groupEnd = groupStart + 1
        while groupEnd < sorted.count && sorted[groupEnd] == sorted[groupEnd - 1] + 1 {
            groupEnd += 1
        }
        let group = sorted[groupStart..<groupEnd]
        xref += "\(group.first!) \(group.count)\n"
        for number in group {
            xref += String(format: "%010d 00000 n \n", offsets[number]!)
        }
        groupStart = groupEnd
    }
    xref += "trailer << /Size \(structure.size + 3) /Root \(structure.root.source)"
    if let info = structure.info { xref += " /Info \(info.source)" }
    var xrefBytes = Data(xref.utf8)
    let sourceSHA = SHA256.hash(data: snapshot).map { String(format: "%02x", $0) }.joined()
    xrefBytes.append(Data(" /ID [".utf8))
    xrefBytes.append(structure.firstID ?? Data("<\(sourceSHA.prefix(32))>".utf8))
    let secondID = SHA256.hash(data: Data((UUID().uuidString + annotationID + sourceSHA).utf8))
        .map { String(format: "%02x", $0) }.joined()
    xrefBytes.append(Data(" <\(secondID.prefix(32))>]".utf8))
    xrefBytes.append(Data(" /Prev \(structure.xrefOffset) >>\nstartxref\n\(newXref)\n%%EOF\n".utf8))
    output.append(xrefBytes)
    guard output.count <= 32 * 1024 * 1024 else {
        throw PDFNoteCopyError.unsupported("The annotation copy exceeds 32 MiB.")
    }
    try verifyAnnotationRevision(output, prefix: snapshot.count, previous: structure.xrefOffset,
                                 root: structure.root, size: structure.size + 3,
                                 bodies: [appearanceNumber: appearanceBody, annotationNumber: markup,
                                          annotsNumber: annotsBody, pageRef.number: pageBody])
    return AppendedPDFAnnotation(data: output, priorAnnotations: priorAnnotations)
}

enum PDFNoteCopy {
    /// CoreGraphics returns PDF names through NUL-terminated C pointers. Only
    /// permit the legacy /Dests name-key lookup when the exact opened bytes
    /// have a single, physically verifiable classic xref table. An xref stream
    /// or incremental revision could hide `#00` in a compressed object, so a
    /// raw byte search alone is insufficient. This is deliberately separate
    /// from note eligibility: reading ordinary newer PDFs remains available.
    static func hasSafeClassicNameLookup(snapshot: Data) -> Bool {
        let bytes = snapshot.startIndex == 0 ? snapshot : Data(snapshot)
        guard bytes.count >= 32, bytes.count <= 128 * 1024 * 1024,
              bytes.starts(with: Array("%PDF-".utf8)),
              snapshot.range(of: Data("#00".utf8)) == nil else { return false }
        do {
            let marker = Array("startxref".utf8)
            let lower = max(0, bytes.count - 4096)
            var start: Int?
            for offset in stride(from: bytes.count - marker.count, through: lower, by: -1) {
                if Array(bytes[offset..<(offset + marker.count)]) == marker {
                    start = offset + marker.count
                    break
                }
            }
            guard let start,
                  snapshot.range(of: Data(marker))?.lowerBound == start - marker.count else {
                return false // more than one revision or an ambiguous raw marker
            }
            var trailerCursor = PDFCursor(bytes, position: start)
            guard let xrefOffset = Int(try trailerCursor.word()),
                  xrefOffset > 0 && xrefOffset < start else { return false }
            var cursor = PDFCursor(bytes, position: xrefOffset)
            try cursor.expect("xref")
            var seen: Set<Int> = []
            var entries: [(Int, Int, Int)] = []
            var objectZeroIsFree = false
            while true {
                let head = try cursor.word()
                if head == "trailer" { break }
                guard let first = Int(head), let count = Int(try cursor.word()),
                      first >= 0 && first < 20_000, count > 0,
                      count <= 20_000 - first else { return false }
                for number in first..<(first + count) {
                    guard let offset = Int(try cursor.word()),
                          let generation = Int(try cursor.word()),
                          generation >= 0 && generation <= 65_535,
                          seen.insert(number).inserted else { return false }
                    let state = try cursor.word()
                    guard state == "n" || state == "f" else { return false }
                    if number == 0 {
                        guard state == "f" && generation == 65_535 else { return false }
                        objectZeroIsFree = true
                    }
                    if state == "n" {
                        guard number > 0 && offset > 0 && offset < xrefOffset else { return false }
                        entries.append((number, generation, offset))
                    }
                }
            }
            let trailer = try cursor.dictionary()
            guard objectZeroIsFree, !entries.isEmpty,
                  trailer["/Prev"] == nil, trailer["/XRefStm"] == nil,
                  trailer["/Encrypt"] == nil,
                  let sizeSpan = trailer["/Size"],
                  let size = Int(String(decoding: bytes[sizeSpan.start..<sizeSpan.end], as: UTF8.self)
                    .trimmingCharacters(in: .whitespacesAndNewlines)),
                  size >= 2 && size <= 20_000,
                  seen.allSatisfy({ $0 < size }), trailer["/Root"] != nil else { return false }
            for (number, generation, offset) in entries {
                var header = PDFCursor(bytes, position: offset)
                guard try Int(header.word()) == number,
                      try Int(header.word()) == generation,
                      try header.word() == "obj" else { return false }
            }
            return true
        } catch { return false }
    }

    static let iconSize: CGFloat = 24

    static func checkEligibility(snapshot: Data) -> PDFNoteCopyEligibility {
        do {
            let structure = try PDFStructure(snapshot)
            return PDFNoteCopyEligibility(eligible: true, pageCount: structure.pages.count,
                                          reason: nil)
        } catch {
            return PDFNoteCopyEligibility(
                eligible: false, pageCount: 0,
                reason: (error as? LocalizedError)?.errorDescription ??
                    "This PDF is outside the supported ordinary note-copy class."
            )
        }
    }

    static func make(snapshot: Data, pageIndex: Int, point: CGPoint,
                     contents: String) throws -> PDFNoteCopyResult {
        let structure = try PDFStructure(snapshot)
        guard pageIndex >= 0 && pageIndex < structure.pages.count else {
            throw PDFNoteCopyError.invalidPage
        }
        guard contents.count >= 1 && contents.count <= 1000 &&
              !contents.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
              contents.unicodeScalars.allSatisfy({ scalar in
                  if scalar == "\n" || scalar == "\t" { return true }
                  return !CharacterSet.controlCharacters.contains(scalar) &&
                      !CharacterSet(charactersIn: "\u{202A}\u{202B}\u{202C}\u{202D}\u{202E}\u{2066}\u{2067}\u{2068}\u{2069}")
                      .contains(scalar)
              }) else {
            throw PDFNoteCopyError.invalidContents
        }
        guard point.x.isFinite && point.y.isFinite,
              let original = PDFDocument(data: snapshot),
              let targetPage = original.page(at: pageIndex) else {
            throw PDFNoteCopyError.invalidPoint
        }
        let crop = targetPage.bounds(for: .cropBox)
        guard crop.width >= iconSize && crop.height >= iconSize,
              crop.contains(point) else { throw PDFNoteCopyError.invalidPoint }
        let x = min(max(point.x - iconSize / 2, crop.minX), crop.maxX - iconSize)
        let y = min(max(point.y - iconSize / 2, crop.minY), crop.maxY - iconSize)
        let rect = CGRect(x: x, y: y, width: iconSize, height: iconSize)
        let sourceSHA = digest(snapshot)
        var noteID = ""
        for _ in 0..<8 {
            let candidate = "wpt-note-" + UUID().uuidString.lowercased()
            if structure.bytes.range(of: Data(candidate.utf8)) == nil {
                noteID = candidate
                break
            }
        }
        guard !noteID.isEmpty else {
            throw PDFNoteCopyError.unsupported("Could not create a unique native note identifier.")
        }
        let appearance = Data([
            "q", "1 0.93 0.25 rg", "0 0 24 24 re f",
            "0.22 0.18 0.05 RG", "1 w", "0.5 0.5 23 23 re S",
            "Q", ""
        ].joined(separator: "\n").utf8)
        let appearanceBody = Data((
            "<< /Type /XObject /Subtype /Form /BBox [0 0 24 24] /Resources << >> " +
            "/Length \(appearance.count) >>\nstream\n"
        ).utf8) + appearance + Data("\nendstream".utf8)
        let rectText = [rect.minX, rect.minY, rect.maxX, rect.maxY]
            .map { pdfNumber($0) }.joined(separator: " ")
        let date = DateFormatter()
        date.locale = Locale(identifier: "en_US_POSIX")
        date.timeZone = TimeZone(secondsFromGMT: 0)
        date.dateFormat = "'D:'yyyyMMddHHmmss'Z'"
        let timestamp = date.string(from: Date())
        let appended = try appendPDFAnnotation(snapshot: snapshot, structure: structure,
            pageIndex: pageIndex, annotationID: noteID, appearanceBody: appearanceBody) {
            appearanceNumber, pageRef in
            Data((
                "<< /Type /Annot /Subtype /Text /Rect [\(rectText)] /Contents <\(unicodeHex(contents))> " +
                "/NM (\(noteID)) /P \(pageRef.source) /M (\(timestamp)) " +
                "/F 4 /Name /Note /Open false " +
                "/AP << /N \(appearanceNumber) 0 R >> >>"
            ).utf8)
        }
        try verify(source: snapshot, output: appended.data, pageIndex: pageIndex,
                   contents: contents, noteID: noteID, rect: rect,
                   priorAnnotations: appended.priorAnnotations)
        return PDFNoteCopyResult(data: appended.data, sourceSHA256: sourceSHA,
                                 outputSHA256: digest(appended.data), noteID: noteID,
                                 pageIndex: pageIndex, rect: rect)
    }

    private static func pdfNumber(_ number: CGFloat) -> String {
        String(format: "%.3f", locale: Locale(identifier: "en_US_POSIX"), Double(number))
    }

    private static func unicodeHex(_ text: String) -> String {
        var data = Data([0xFE, 0xFF])
        for unit in text.utf16 {
            data.append(UInt8(unit >> 8))
            data.append(UInt8(unit & 0xFF))
        }
        return data.map { String(format: "%02X", $0) }.joined()
    }

    private static func digest(_ bytes: Data) -> String {
        SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
    }

    private static func verify(source: Data, output: Data, pageIndex: Int,
                               contents: String, noteID: String, rect: CGRect,
                               priorAnnotations: [PDFRef]) throws {
        guard output.starts(with: source),
              let sourceProvider = CGDataProvider(data: source as CFData),
              let outputProvider = CGDataProvider(data: output as CFData),
              let originalCore = CGPDFDocument(sourceProvider),
              let copiedCore = CGPDFDocument(outputProvider),
              originalCore.numberOfPages == copiedCore.numberOfPages,
              let original = PDFDocument(data: source),
              let copied = PDFDocument(data: output),
              original.pageCount == copied.pageCount else {
            throw PDFNoteCopyError.verificationFailed
        }
        for index in 0..<original.pageCount {
            guard let prior = original.page(at: index), let saved = copied.page(at: index),
                  prior.bounds(for: .mediaBox).nearlyEquals(saved.bounds(for: .mediaBox)),
                  prior.bounds(for: .cropBox).nearlyEquals(saved.bounds(for: .cropBox)),
                  prior.rotation == saved.rotation, prior.label == saved.label,
                  prior.string == saved.string,
                  saved.annotations.count == prior.annotations.count + (index == pageIndex ? 1 : 0)
            else { throw PDFNoteCopyError.verificationFailed }
            for (before, after) in zip(prior.annotations, saved.annotations) {
                guard before.type == after.type, before.bounds.nearlyEquals(after.bounds),
                      before.contents == after.contents else {
                    throw PDFNoteCopyError.verificationFailed
                }
            }
            if index == pageIndex {
                let notes = saved.annotations.filter {
                    $0.type == "Text" &&
                    ($0.value(forAnnotationKey: .name) as? String) == noteID &&
                    $0.contents == contents && $0.bounds.nearlyEquals(rect)
                }
                guard notes.count == 1, saved.annotations.count == priorAnnotations.count + 1,
                      output.range(of: Data(("/NM (" + noteID + ")").utf8)) != nil else {
                    throw PDFNoteCopyError.verificationFailed
                }
            }
        }
    }
}

/// The caller supplies already verified, horizontal source-space text boxes.
/// No recognized text is serialized into the annotation or returned here.
struct PDFHighlightCopyResult {
    let data: Data
    let sourceSHA256: String
    let outputSHA256: String
    let pageIndex: Int
    let annotationID: String
    let lineRects: [CGRect]
}

enum PDFHighlightCopy {
    static let maximumLines = 32

    static func make(snapshot: Data, pageIndex: Int,
                     lineRects: [CGRect]) throws -> PDFHighlightCopyResult {
        let structure = try PDFStructure(snapshot)
        // A transparent Multiply appearance is outside PDF/A-1's graphics
        // model. OutputIntent documents are conservatively excluded; ordinary
        // PDF/A-1 also carries XMP /Metadata, which common preflight rejects.
        if try structure.objectDictionary(structure.root).entries["/OutputIntents"] != nil {
            throw PDFNoteCopyError.unsupported(
                "Transparent highlights are unavailable for output-intent PDFs.")
        }
        guard pageIndex >= 0 && pageIndex < structure.pages.count else {
            throw PDFNoteCopyError.invalidPage
        }
        guard let original = PDFDocument(data: snapshot),
              let targetPage = original.page(at: pageIndex) else {
            throw PDFNoteCopyError.verificationFailed
        }
        let crop = targetPage.bounds(for: .cropBox)
        guard (1...maximumLines).contains(lineRects.count),
              crop.width.isFinite, crop.height.isFinite,
              crop.width > 0, crop.height > 0 else {
            throw PDFNoteCopyError.invalidHighlight
        }
        var seen: Set<String> = []
        for rect in lineRects {
            guard rect.minX.isFinite, rect.minY.isFinite,
                  rect.maxX.isFinite, rect.maxY.isFinite,
                  rect.size.width >= 0.25, rect.size.height >= 0.25,
                  rect.minX >= crop.minX, rect.minY >= crop.minY,
                  rect.maxX <= crop.maxX, rect.maxY <= crop.maxY else {
                throw PDFNoteCopyError.invalidHighlight
            }
            let key = [rect.minX, rect.minY, rect.maxX, rect.maxY]
                .map(pdfNumber).joined(separator: " ")
            guard seen.insert(key).inserted else {
                throw PDFNoteCopyError.invalidHighlight
            }
        }
        let union = lineRects.dropFirst().reduce(lineRects[0]) { $0.union($1) }
        let rotation = ((targetPage.rotation % 360) + 360) % 360
        guard [0, 90, 180, 270].contains(rotation) else {
            throw PDFNoteCopyError.invalidHighlight
        }
        // PDF Highlight /QuadPoints are visual TL, TR, BL, BR. A page's /Rotate
        // changes which source-space corners occupy those displayed positions.
        func visualQuad(_ rect: CGRect) -> [CGFloat] {
            let l = rect.minX, r = rect.maxX, b = rect.minY, t = rect.maxY
            switch rotation {
            case 90: return [l,b, l,t, r,b, r,t]
            case 180: return [r,b, l,b, r,t, l,t]
            case 270: return [r,t, r,b, l,t, l,b]
            default: return [l,t, r,t, l,b, r,b]
            }
        }
        let quadText = lineRects.flatMap(visualQuad).map(pdfNumber).joined(separator: " ")
        let rectText = [union.minX, union.minY, union.maxX, union.maxY]
            .map(pdfNumber).joined(separator: " ")
        let appearance = Data((["q", "/GS0 gs", "1 0.91 0 rg"] + lineRects.map { rect in
            "\(pdfNumber(rect.minX)) \(pdfNumber(rect.minY)) " +
            "\(pdfNumber(rect.width)) \(pdfNumber(rect.height)) re"
        } + ["f", "Q", ""]).joined(separator: "\n").utf8)
        let appearanceBody = Data((
            "<< /Type /XObject /Subtype /Form /BBox [\(rectText)] " +
            "/Resources << /ExtGState << /GS0 << /Type /ExtGState " +
            "/ca 0.38 /BM /Multiply >> >> >> /Length \(appearance.count) >>\nstream\n"
        ).utf8) + appearance + Data("\nendstream".utf8)
        var annotationID = ""
        for _ in 0..<8 {
            let candidate = "wpt-highlight-" + UUID().uuidString.lowercased()
            if structure.bytes.range(of: Data(candidate.utf8)) == nil {
                annotationID = candidate
                break
            }
        }
        guard !annotationID.isEmpty else {
            throw PDFNoteCopyError.unsupported("Could not create a unique highlight identifier.")
        }
        let date = DateFormatter()
        date.locale = Locale(identifier: "en_US_POSIX")
        date.timeZone = TimeZone(secondsFromGMT: 0)
        date.dateFormat = "'D:'yyyyMMddHHmmss'Z'"
        let timestamp = date.string(from: Date())
        let appended = try appendPDFAnnotation(snapshot: snapshot, structure: structure,
            pageIndex: pageIndex, annotationID: annotationID,
            appearanceBody: appearanceBody) { appearanceNumber, pageRef in
            Data((
                "<< /Type /Annot /Subtype /Highlight /Rect [\(rectText)] " +
                "/QuadPoints [\(quadText)] /NM (\(annotationID)) " +
                "/P \(pageRef.source) /M (\(timestamp)) /F 4 " +
                "/C [1 0.91 0] /BM /Multiply " +
                "/AP << /N \(appearanceNumber) 0 R >> >>"
            ).utf8)
        }
        try verify(source: snapshot, output: appended.data, pageIndex: pageIndex,
                   annotationID: annotationID, rect: union,
                   priorAnnotationCount: appended.priorAnnotations.count)
        return PDFHighlightCopyResult(data: appended.data,
            sourceSHA256: digest(snapshot), outputSHA256: digest(appended.data),
            pageIndex: pageIndex, annotationID: annotationID, lineRects: lineRects)
    }

    private static func pdfNumber(_ number: CGFloat) -> String {
        String(format: "%.3f", locale: Locale(identifier: "en_US_POSIX"), Double(number))
    }

    private static func digest(_ bytes: Data) -> String {
        SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
    }

    private static func verify(source: Data, output: Data, pageIndex: Int,
                               annotationID: String, rect: CGRect,
                               priorAnnotationCount: Int) throws {
        guard output.starts(with: source),
              let sourceProvider = CGDataProvider(data: source as CFData),
              let outputProvider = CGDataProvider(data: output as CFData),
              let beforeCore = CGPDFDocument(sourceProvider),
              let afterCore = CGPDFDocument(outputProvider),
              beforeCore.numberOfPages == afterCore.numberOfPages,
              let before = PDFDocument(data: source),
              let after = PDFDocument(data: output),
              before.pageCount == after.pageCount else {
            throw PDFNoteCopyError.verificationFailed
        }
        for index in 0..<before.pageCount {
            guard let old = before.page(at: index), let new = after.page(at: index),
                  old.bounds(for: .mediaBox).nearlyEquals(new.bounds(for: .mediaBox)),
                  old.bounds(for: .cropBox).nearlyEquals(new.bounds(for: .cropBox)),
                  old.rotation == new.rotation, old.label == new.label,
                  old.string == new.string,
                  new.annotations.count == old.annotations.count + (index == pageIndex ? 1 : 0)
            else { throw PDFNoteCopyError.verificationFailed }
            for (original, saved) in zip(old.annotations, new.annotations) {
                guard original.type == saved.type,
                      original.bounds.nearlyEquals(saved.bounds),
                      original.contents == saved.contents else {
                    throw PDFNoteCopyError.verificationFailed
                }
            }
            if index == pageIndex {
                let matching = new.annotations.filter {
                    $0.type == "Highlight" &&
                    ($0.value(forAnnotationKey: .name) as? String) == annotationID &&
                    $0.bounds.nearlyEquals(rect) &&
                    ($0.contents ?? "").isEmpty
                }
                guard matching.count == 1,
                      old.annotations.count == priorAnnotationCount,
                      output.range(of: Data(("/NM (" + annotationID + ")").utf8)) != nil else {
                    throw PDFNoteCopyError.verificationFailed
                }
            }
        }
    }
}

struct PDFInkCopyResult {
    let data: Data
    let sourceSHA256: String
    let outputSHA256: String
    let pageIndex: Int
    let annotationID: String
    /// Unrotated PDF user-space rectangle, including half the 2 pt stroke.
    let rect: CGRect
    let strokes: [[CGPoint]]
}

enum PDFInkCopy {
    static let maximumStrokes = 24
    static let maximumPointsPerStroke = 2048
    static let maximumTotalPoints = 8192
    static let lineWidth: CGFloat = 2

    /// Points use the physical page's unrotated PDF user space, including its crop origin.
    static func make(snapshot: Data, pageIndex: Int,
                     strokes: [[CGPoint]]) throws -> PDFInkCopyResult {
        let structure = try PDFStructure(snapshot)
        // Adding an ordinary annotation could invalidate archival conformance.
        if try structure.objectDictionary(structure.root).entries["/OutputIntents"] != nil {
            throw PDFNoteCopyError.unsupported(
                "Ink copies are unavailable for output-intent PDFs.")
        }
        guard pageIndex >= 0 && pageIndex < structure.pages.count else {
            throw PDFNoteCopyError.invalidPage
        }
        guard let original = PDFDocument(data: snapshot), original.pageCount == structure.pages.count,
              let page = original.page(at: pageIndex) else {
            throw PDFNoteCopyError.verificationFailed
        }
        let crop = page.bounds(for: .cropBox)
        guard (1...maximumStrokes).contains(strokes.count),
              crop.width.isFinite, crop.height.isFinite,
              crop.width > lineWidth, crop.height > lineWidth,
              [0, 90, 180, 270].contains(((page.rotation % 360) + 360) % 360) else {
            throw PDFNoteCopyError.invalidInk
        }
        var canonical: [[CGPoint]] = []
        var count = 0
        var seen: Set<String> = []
        var minX = CGFloat.infinity, minY = CGFloat.infinity
        var maxX = -CGFloat.infinity, maxY = -CGFloat.infinity
        for stroke in strokes {
            guard (2...maximumPointsPerStroke).contains(stroke.count) else {
                throw PDFNoteCopyError.invalidInk
            }
            count += stroke.count
            guard count <= maximumTotalPoints else { throw PDFNoteCopyError.invalidInk }
            var points: [CGPoint] = []
            var distance: CGFloat = 0
            for source in stroke {
                guard source.x.isFinite, source.y.isFinite else {
                    throw PDFNoteCopyError.invalidInk
                }
                let point = CGPoint(x: rounded(source.x), y: rounded(source.y))
                guard point.x.isFinite, point.y.isFinite,
                      point.x - lineWidth / 2 >= crop.minX,
                      point.y - lineWidth / 2 >= crop.minY,
                      point.x + lineWidth / 2 <= crop.maxX,
                      point.y + lineWidth / 2 <= crop.maxY else {
                    throw PDFNoteCopyError.invalidInk
                }
                if let prior = points.last {
                    let segment = hypot(point.x - prior.x, point.y - prior.y)
                    guard segment >= 0.001 else { throw PDFNoteCopyError.invalidInk }
                    distance += segment
                }
                points.append(point)
                minX = min(minX, point.x); minY = min(minY, point.y)
                maxX = max(maxX, point.x); maxY = max(maxY, point.y)
            }
            guard distance >= lineWidth else { throw PDFNoteCopyError.invalidInk }
            let coordinates = points.map { "\(pdfNumber($0.x)) \(pdfNumber($0.y))" }
            let forward = coordinates.joined(separator: " ")
            let reverse = coordinates.reversed().joined(separator: " ")
            let key = min(forward, reverse)
            guard seen.insert(key).inserted else { throw PDFNoteCopyError.invalidInk }
            canonical.append(points)
        }
        let rect = CGRect(x: minX - lineWidth / 2, y: minY - lineWidth / 2,
                          width: maxX - minX + lineWidth,
                          height: maxY - minY + lineWidth)
        let rectText = [rect.minX, rect.minY, rect.maxX, rect.maxY]
            .map(pdfNumber).joined(separator: " ")
        let inkList = canonical.map { stroke in
            "[" + stroke.flatMap { [pdfNumber($0.x), pdfNumber($0.y)] }
                .joined(separator: " ") + "]"
        }.joined(separator: " ")
        var commands = ["q", "0.12 0.35 0.95 RG", "2 w", "1 J", "1 j"]
        for stroke in canonical {
            commands.append("\(pdfNumber(stroke[0].x)) \(pdfNumber(stroke[0].y)) m")
            commands += stroke.dropFirst().map {
                "\(pdfNumber($0.x)) \(pdfNumber($0.y)) l"
            }
            commands.append("S")
        }
        commands += ["Q", ""]
        let appearance = Data(commands.joined(separator: "\n").utf8)
        let appearanceBody = Data((
            "<< /Type /XObject /Subtype /Form /BBox [\(rectText)] " +
            "/Resources << >> /Length \(appearance.count) >>\nstream\n"
        ).utf8) + appearance + Data("\nendstream".utf8)
        var annotationID = ""
        for _ in 0..<8 {
            let candidate = "wpt-ink-" + UUID().uuidString.lowercased()
            if structure.bytes.range(of: Data(candidate.utf8)) == nil {
                annotationID = candidate
                break
            }
        }
        guard !annotationID.isEmpty else {
            throw PDFNoteCopyError.unsupported("Could not create a unique ink identifier.")
        }
        let date = DateFormatter()
        date.locale = Locale(identifier: "en_US_POSIX")
        date.timeZone = TimeZone(secondsFromGMT: 0)
        date.dateFormat = "'D:'yyyyMMddHHmmss'Z'"
        let timestamp = date.string(from: Date())
        let appended = try appendPDFAnnotation(snapshot: snapshot, structure: structure,
            pageIndex: pageIndex, annotationID: annotationID,
            appearanceBody: appearanceBody) { appearanceNumber, pageRef in
            Data((
                "<< /Type /Annot /Subtype /Ink /Rect [\(rectText)] " +
                "/InkList [\(inkList)] /NM (\(annotationID)) " +
                "/P \(pageRef.source) /M (\(timestamp)) /F 4 " +
                "/C [0.12 0.35 0.95] /BS << /W 2 /S /S >> " +
                "/AP << /N \(appearanceNumber) 0 R >> >>"
            ).utf8)
        }
        try verify(source: snapshot, output: appended.data, pageIndex: pageIndex,
                   annotationID: annotationID, rect: rect,
                   priorAnnotationCount: appended.priorAnnotations.count)
        return PDFInkCopyResult(data: appended.data,
            sourceSHA256: digest(snapshot), outputSHA256: digest(appended.data),
            pageIndex: pageIndex, annotationID: annotationID, rect: rect,
            strokes: canonical)
    }

    private static func pdfNumber(_ value: CGFloat) -> String {
        String(format: "%.3f", locale: Locale(identifier: "en_US_POSIX"), Double(value))
    }

    private static func rounded(_ value: CGFloat) -> CGFloat {
        CGFloat(Double(pdfNumber(value)) ?? .nan)
    }

    private static func digest(_ bytes: Data) -> String {
        SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
    }

    private static func verify(source: Data, output: Data, pageIndex: Int,
                               annotationID: String, rect: CGRect,
                               priorAnnotationCount: Int) throws {
        guard output.starts(with: source),
              let beforeCore = CGPDFDocument(CGDataProvider(data: source as CFData)!),
              let afterCore = CGPDFDocument(CGDataProvider(data: output as CFData)!),
              beforeCore.numberOfPages == afterCore.numberOfPages,
              let before = PDFDocument(data: source),
              let after = PDFDocument(data: output),
              before.pageCount == after.pageCount else {
            throw PDFNoteCopyError.verificationFailed
        }
        for index in 0..<before.pageCount {
            guard let old = before.page(at: index), let saved = after.page(at: index),
                  old.bounds(for: .mediaBox).nearlyEquals(saved.bounds(for: .mediaBox)),
                  old.bounds(for: .cropBox).nearlyEquals(saved.bounds(for: .cropBox)),
                  old.rotation == saved.rotation, old.label == saved.label,
                  old.string == saved.string,
                  saved.annotations.count == old.annotations.count + (index == pageIndex ? 1 : 0)
            else { throw PDFNoteCopyError.verificationFailed }
            for (prior, current) in zip(old.annotations, saved.annotations) {
                guard prior.type == current.type,
                      prior.bounds.nearlyEquals(current.bounds),
                      prior.contents == current.contents else {
                    throw PDFNoteCopyError.verificationFailed
                }
            }
            if index == pageIndex {
                let matching = saved.annotations.filter {
                    $0.type == "Ink" &&
                    ($0.value(forAnnotationKey: .name) as? String) == annotationID &&
                    $0.bounds.nearlyEquals(rect) && ($0.contents ?? "").isEmpty
                }
                guard matching.count == 1,
                      old.annotations.count == priorAnnotationCount,
                      output.range(of: Data(("/NM (" + annotationID + ")").utf8)) != nil else {
                    throw PDFNoteCopyError.verificationFailed
                }
            }
        }
    }
}

private extension CGRect {
    func nearlyEquals(_ other: CGRect) -> Bool {
        abs(minX - other.minX) < 0.01 && abs(minY - other.minY) < 0.01 &&
        abs(maxX - other.maxX) < 0.01 && abs(maxY - other.maxY) < 0.01
    }
}

/// Read a named embedded stream from the physical bytes of a classic PDF revision.
/// The caller supplies the path it observed in the catalog or page tree.
struct PDFBoundedAttachmentReader {
    enum ReadError: Error {
        case unsupportedIndex, objectLimit
        var reason: String {
            switch self {
            case .unsupportedIndex:
                return "its PDF structure is unsupported. Re-saving or annotating a PDF in another app can change its cross-reference table. Open a fresh editable export from LedgerPDF"
            case .objectLimit:
                return "its PDF cross-reference table is invalid or exceeds the limit of 100,000 object slots"
            }
        }
    }

    enum Step {
        case key(String)
        case index(Int)
    }

    private let pdf: PDFStructure
    private let ends: [Int: Int]
    private let limit: Int

    init(snapshot: Data, limit: Int) throws {
        self.limit = limit
        do { pdf = try PDFStructure(snapshot, attachmentIndexOnly: true) }
        catch let error as ReadError { throw error }
        catch is CancellationError { throw CancellationError() }
        catch { throw ReadError.unsupportedIndex }
        let offsets = pdf.entries.values.map(\.offset).sorted()
        guard Set(offsets).count == offsets.count else { throw Self.invalid }
        ends = Dictionary(uniqueKeysWithValues: zip(offsets, offsets.dropFirst() + [pdf.xrefOffset]))
    }

    private static var invalid: PDFNoteCopyError {
        .unsupported("Its attachment structure or size could not be verified.")
    }

    private func cursor(_ span: PDFSpan) -> PDFCursor {
        var cursor = PDFCursor(pdf.bytes, position: span.start, end: span.end)
        cursor.permitsEscapedNameValues = true // e.g. /application#2fjson; dictionary keys stay exact.
        return cursor
    }

    private func body(_ ref: PDFRef) throws -> PDFCursor {
        guard let entry = pdf.entries[ref.number], entry.generation == ref.generation,
              let end = ends[entry.offset] else { throw Self.invalid }
        var c = cursor(PDFSpan(start: entry.offset, end: end))
        try c.expect(String(ref.number))
        try c.expect(String(ref.generation))
        try c.expect("obj")
        return c
    }

    private func reference(_ span: PDFSpan) -> PDFRef? {
        guard span.end - span.start <= 48, (48...57).contains(pdf.bytes[span.start]) else { return nil }
        return pdf.reference(span)
    }

    private func child(_ step: Step, of span: PDFSpan) throws -> PDFSpan {
        var c = cursor(span)
        if let ref = reference(span) {
            var object = try body(ref)
            let value = try object.value()
            try object.expect("endobj")
            c = cursor(value)
        }
        switch step {
        case .key(let key):
            guard let entry = try c.dictionary()["/" + key] else { throw Self.invalid }
            return entry
        case .index(let index):
            guard index >= 0, c.position < c.end, c.bytes[c.position] == 91 else { throw Self.invalid }
            c.position += 1
            for _ in 0..<index { _ = try c.value() }
            return try c.value()
        }
    }

    func bytes(at pathToSpec: [Step], named filename: String) throws -> [UInt8] {
        var root = try body(pdf.root)
        var span = try root.value()
        try root.expect("endobj")
        // Cross-check the selected name against the physical tree as well as
        // CoreGraphics. Ordinary writer output uses a literal ASCII filename.
        let literal = Data(("(" + filename + ")").utf8)
        for (index, step) in pathToSpec.enumerated() {
            if index == pathToSpec.count - 1, index > 0,
               case .key("Names") = pathToSpec[index - 1], case .index(let n) = step {
                guard n > 0 else { throw Self.invalid }
                let label = try child(.index(n - 1), of: span)
                guard pdf.bytes[label.start..<label.end] == literal else { throw Self.invalid }
            }
            span = try child(step, of: span)
        }
        let specName = try (try? child(.key("UF"), of: span)) ?? child(.key("F"), of: span)
        guard pdf.bytes[specName.start..<specName.end] == literal else { throw Self.invalid }
        span = try child(.key("EF"), of: span)
        span = try child(.key("F"), of: span)
        guard let ref = reference(span) else { throw Self.invalid }
        var object = try body(ref)
        let fields = try object.dictionary()
        func integer(_ span: PDFSpan?) -> Int? {
            guard let span, span.end - span.start <= 24 else { return nil }
            return pdf.integer(span)
        }
        guard fields["/F"] == nil, fields["/DecodeParms"] == nil,
              let length = integer(fields["/Length"]), (0...limit).contains(length) else { throw Self.invalid }
        var declared: Int?
        if let params = fields["/Params"] {
            var c = cursor(params)
            let attributes = try c.dictionary()
            if let size = attributes["/Size"] {
                guard let n = integer(size), (0...limit).contains(n) else { throw Self.invalid }
                declared = n
            }
        }
        try object.expect("stream")
        if object.position < object.end && pdf.bytes[object.position] == 13 { object.position += 1 }
        guard object.position < object.end, pdf.bytes[object.position] == 10 else { throw Self.invalid }
        let start = object.position + 1
        guard length <= object.end - start else { throw Self.invalid }
        let range = start..<(start + length)
        object.position = range.upperBound
        if object.position < object.end && pdf.bytes[object.position] == 13 { object.position += 1 }
        if object.position < object.end && pdf.bytes[object.position] == 10 { object.position += 1 }
        guard pdf.bytes[object.position..<object.end].starts(with: "endstream".utf8) else { throw Self.invalid }
        try object.expect("endstream")
        try object.expect("endobj")
        object.skip()
        guard object.position == object.end else { throw Self.invalid }

        guard let filter = fields["/Filter"] else {
            guard declared == nil || declared == length else { throw Self.invalid }
            return Array(pdf.bytes[range])
        }
        guard pdf.bytes[filter.start..<filter.end].elementsEqual("/FlateDecode".utf8),
              length > 0 else { throw Self.invalid }
        // zlib receives only the located slice and a caller-owned output buffer.
        // It validates the zlib checksum and reports exactly how much input it consumed.
        var output = [UInt8](repeating: 0, count: max(1, declared ?? limit))
        var outputCount = uLongf(output.count)
        var inputCount = uLong(length)
        let result = output.withUnsafeMutableBufferPointer { dst in
            pdf.bytes.withUnsafeBytes { (src: UnsafeRawBufferPointer) in
                uncompress2(dst.baseAddress, &outputCount, src.bindMemory(to: UInt8.self).baseAddress!.advanced(by: start), &inputCount)
            }
        }
        guard result == Z_OK, inputCount == length, outputCount <= limit,
              declared == nil || declared == Int(outputCount) else { throw Self.invalid }
        return outputCount == output.count ? output : Array(output.prefix(Int(outputCount)))
    }
}
