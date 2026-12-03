import Foundation
import CoreGraphics
import PDFKit
import CryptoKit

enum OfflineOutlineKind: Equatable {
    case destination
    case heading
    case inert
    case invalid
    case truncated
}

/// Preorder rows retain hierarchy through depth and hasChildren. IDs use the
/// physical sibling path, never a possibly duplicated title or page label.
struct OfflineOutlineRow {
    let id: String
    let sourceSHA256: String
    let title: String
    let depth: Int
    let hasChildren: Bool
    let kind: OfflineOutlineKind
    let pageIndex: Int?
    let pageLabel: String?
    let target: NavigationTarget?
}

struct OfflineOutlineReport {
    let sourceSHA256: String
    let rows: [OfflineOutlineRow]
    let truncated: Bool
    let issueCount: Int
}

enum OfflineOutlineError: Error {
    case unreadablePDF
    case snapshotTooLarge
}

/// Parses raw, immutable CGPDF dictionaries. No PDFOutline/PDFAction is ever
/// evaluated or dispatched. Initialization is intended for a background queue.
final class OfflinePDFOutlineWorker: @unchecked Sendable {
    static let maximumNodes = 1_024
    /// Maximum number of displayed hierarchy levels. Root rows have depth 0;
    /// accepted depths are 0...15, followed by a partial-coverage row.
    static let maximumDepth = 16
    static let maximumTitleBytes = 1_024
    static let maximumNamedPairs = 4_096

    let report: OfflineOutlineReport

    init(snapshot: Data) throws {
        guard !snapshot.isEmpty, snapshot.count <= LocalPDF.maximumBytes else {
            throw OfflineOutlineError.snapshotTooLarge
        }
        guard let provider = CGDataProvider(data: snapshot as CFData),
              let core = CGPDFDocument(provider), !core.isEncrypted,
              core.numberOfPages > 0, core.numberOfPages <= 10_000,
              let display = PDFDocument(data: snapshot),
              display.pageCount == core.numberOfPages, !display.isLocked else {
            throw OfflineOutlineError.unreadablePDF
        }
        let sha = SHA256.hash(data: snapshot).map { String(format: "%02x", $0) }.joined()
        let parser = OutlineParser(core: core, display: display, sourceSHA256: sha,
            legacyNameLookupSafe: LocalPDF.safeLegacyNameLookup(snapshot: snapshot, core: core))
        self.report = parser.parse()
    }
}

private final class OutlineParser {
    private let core: CGPDFDocument
    private let display: PDFDocument
    private let sourceSHA256: String
    private var pages: [CGPDFDictionaryRef: Int] = [:]
    private var named: [Data: CGPDFArrayRef] = [:]
    private var duplicateNames: Set<Data> = []
    private let legacyNameLookupSafe: Bool
    private var nameTreeIncomplete = false
    private var rows: [OfflineOutlineRow] = []
    private var seenNodes: Set<CGPDFDictionaryRef> = []
    private var truncated = false
    private var issueCount = 0

    init(core: CGPDFDocument, display: PDFDocument, sourceSHA256: String,
         legacyNameLookupSafe: Bool) {
        self.core = core
        self.display = display
        self.sourceSHA256 = sourceSHA256
        self.legacyNameLookupSafe = legacyNameLookupSafe
        for number in 1...core.numberOfPages {
            if let dictionary = core.page(at: number)?.dictionary { pages[dictionary] = number - 1 }
        }
        collectNamedDestinations()
    }

    func parse() -> OfflineOutlineReport {
        if let catalog = core.catalog {
            var outlines: CGPDFDictionaryRef?
            if CGPDFDictionaryGetDictionary(catalog, "Outlines", &outlines), let outlines {
                var first: CGPDFDictionaryRef?
                if CGPDFDictionaryGetDictionary(outlines, "First", &first), let first {
                    visitSiblings(first, depth: 0, prefix: "")
                } else if has(outlines, "First") {
                    markTruncated(depth: 0, path: "malformed")
                }
            } else if has(catalog, "Outlines") {
                markTruncated(depth: 0, path: "malformed")
            }
        }
        return OfflineOutlineReport(sourceSHA256: sourceSHA256, rows: rows,
                                    truncated: truncated, issueCount: issueCount)
    }

    private func markTruncated(depth: Int, path: String) {
        truncated = true
        issueCount += 1
        if rows.last?.kind != .truncated {
            rows.append(OfflineOutlineRow(id: "truncated:\(path)", sourceSHA256: sourceSHA256,
                title: "Additional outline entries unavailable", depth: depth,
                hasChildren: false, kind: .truncated, pageIndex: nil,
                pageLabel: nil, target: nil))
        }
    }

    private func visitSiblings(_ first: CGPDFDictionaryRef, depth: Int, prefix: String) {
        guard depth < OfflinePDFOutlineWorker.maximumDepth else {
            markTruncated(depth: depth, path: prefix)
            return
        }
        var node: CGPDFDictionaryRef? = first
        var sibling = 0
        while let current = node {
            let path = prefix.isEmpty ? String(sibling) : "\(prefix).\(sibling)"
            guard rows.count < OfflinePDFOutlineWorker.maximumNodes,
                  !seenNodes.contains(current) else {
                markTruncated(depth: depth, path: path)
                return
            }
            seenNodes.insert(current)
            let title = boundedTitle(current)
            let hasChildren = has(current, "First")
            let resolved = resolve(current)
            if resolved.kind == .invalid { issueCount += 1 }
            let pageIndex = resolved.target?.pageIndex
            let label = pageIndex.flatMap { display.page(at: $0)?.label ?? String($0 + 1) }
            rows.append(OfflineOutlineRow(id: path, sourceSHA256: sourceSHA256,
                title: title, depth: depth, hasChildren: hasChildren,
                kind: resolved.kind, pageIndex: pageIndex,
                pageLabel: label, target: resolved.target))
            if hasChildren {
                var child: CGPDFDictionaryRef?
                if CGPDFDictionaryGetDictionary(current, "First", &child), let child {
                    visitSiblings(child, depth: depth + 1, prefix: path)
                } else {
                    markTruncated(depth: depth + 1, path: path)
                }
            }
            var next: CGPDFDictionaryRef?
            if CGPDFDictionaryGetDictionary(current, "Next", &next), let next {
                node = next
            } else {
                if has(current, "Next") { markTruncated(depth: depth, path: path) }
                node = nil
            }
            sibling += 1
        }
    }

    private func boundedTitle(_ node: CGPDFDictionaryRef) -> String {
        var raw: CGPDFStringRef?
        guard CGPDFDictionaryGetString(node, "Title", &raw), let raw else {
            issueCount += 1
            return "Untitled section"
        }
        if CGPDFStringGetLength(raw) > OfflinePDFOutlineWorker.maximumTitleBytes {
            truncated = true
            issueCount += 1
            return "Long title omitted"
        }
        guard let title = CGPDFStringCopyTextString(raw) as String? else {
            issueCount += 1
            return "Unreadable title"
        }
        if title.utf8.count > OfflinePDFOutlineWorker.maximumTitleBytes {
            truncated = true
            issueCount += 1
            return "Long title omitted"
        }
        let safe = title.unicodeScalars.map { scalar -> String in
            switch scalar.properties.generalCategory {
            case .control, .format, .lineSeparator, .paragraphSeparator:
                return " "
            default:
                return String(scalar)
            }
        }.joined().trimmingCharacters(in: .whitespacesAndNewlines)
        if safe != title { issueCount += 1 }
        return safe.isEmpty ? "Untitled section" : safe
    }

    private func resolve(_ node: CGPDFDictionaryRef)
        -> (kind: OfflineOutlineKind, target: NavigationTarget?) {
        let direct = has(node, "Dest")
        let action = has(node, "A")
        if has(node, "AA") || (direct && action) { return (.invalid, nil) }
        if !direct && !action { return (.heading, nil) }
        let array: CGPDFArrayRef?
        if action {
            var actionDictionary: CGPDFDictionaryRef?
            guard CGPDFDictionaryGetDictionary(node, "A", &actionDictionary),
                  let actionDictionary else { return (.invalid, nil) }
            guard !has(actionDictionary, "Next") && !has(actionDictionary, "AA") else {
                return (.invalid, nil)
            }
            guard let kind = LocalPDF.name(actionDictionary, "S") else { return (.invalid, nil) }
            guard kind == "GoTo" else { return (.inert, nil) }
            array = destination(in: actionDictionary, key: "D")
        } else {
            array = destination(in: node, key: "Dest")
        }
        guard let array, let anchor = LocalPDF.explicitTarget(array) else { return (.invalid, nil) }
        var rawPage: CGPDFDictionaryRef?
        guard CGPDFArrayGetDictionary(array, 0, &rawPage), let page = rawPage,
              let pageIndex = pages[page],
              let crop = display.page(at: pageIndex)?.bounds(for: .cropBox) else {
            return (.invalid, nil)
        }
        let target = NavigationTarget(pageIndex: pageIndex, anchor: anchor,
                                      point: anchor.resolvedPoint(in: crop))
        return (.destination, target)
    }

    private func destination(in dictionary: CGPDFDictionaryRef, key: String) -> CGPDFArrayRef? {
        var array: CGPDFArrayRef?
        if CGPDFDictionaryGetArray(dictionary, key, &array), let array { return array }
        var name: UnsafePointer<CChar>?
        if CGPDFDictionaryGetName(dictionary, key, &name), let name,
           legacyNameLookupSafe, let bytes = rawNameBytes(name) {
            return legacyDestination(bytes)
        }
        var raw: CGPDFStringRef?
        if CGPDFDictionaryGetString(dictionary, key, &raw), let raw,
           let bytes = rawStringBytes(raw) {
            return treeDestination(bytes)
        }
        return nil
    }

    private func legacyDestination(_ key: Data) -> CGPDFArrayRef? {
        guard legacyNameLookupSafe,
              let ascii = String(data: key, encoding: .ascii),
              let catalog = core.catalog else { return nil }
        var legacyArray: CGPDFArrayRef?
        var legacy: CGPDFDictionaryRef?
        if CGPDFDictionaryGetDictionary(catalog, "Dests", &legacy), let legacy {
            if !CGPDFDictionaryGetArray(legacy, ascii, &legacyArray) {
                var wrapper: CGPDFDictionaryRef?
                if CGPDFDictionaryGetDictionary(legacy, ascii, &wrapper), let wrapper {
                    _ = CGPDFDictionaryGetArray(wrapper, "D", &legacyArray)
                }
            }
        }
        return legacyArray
    }

    private func treeDestination(_ key: Data) -> CGPDFArrayRef? {
        guard !key.isEmpty, !nameTreeIncomplete, !duplicateNames.contains(key) else { return nil }
        return named[key]
    }

    private func rawNameBytes(_ pointer: UnsafePointer<CChar>) -> Data? {
        let count = strnlen(pointer, 257)
        guard count > 0 && count <= 256 else { return nil }
        let bytes = Data(bytes: pointer, count: count)
        // CoreGraphics exposes names only through C strings. Admit the exact
        // ASCII subset that can round-trip through its dictionary key API.
        guard bytes.allSatisfy({ $0 >= 0x21 && $0 <= 0x7e }) else { return nil }
        return bytes
    }

    private func rawStringBytes(_ value: CGPDFStringRef) -> Data? {
        let count = CGPDFStringGetLength(value)
        guard count > 0 && count <= 256,
              let pointer = CGPDFStringGetBytePtr(value) else { return nil }
        return Data(bytes: pointer, count: count)
    }

    private func collectNamedDestinations() {
        guard let catalog = core.catalog else { return }
        var names: CGPDFDictionaryRef?
        var root: CGPDFDictionaryRef?
        guard CGPDFDictionaryGetDictionary(catalog, "Names", &names), let names,
              CGPDFDictionaryGetDictionary(names, "Dests", &root), let root else { return }
        var visited: Set<CGPDFDictionaryRef> = []
        var pairs = 0
        func visit(_ node: CGPDFDictionaryRef, _ depth: Int) {
            guard depth <= 16 && visited.count < 2_048 && !visited.contains(node) else {
                nameTreeIncomplete = true
                return
            }
            visited.insert(node)
            var entries: CGPDFArrayRef?
            if CGPDFDictionaryGetArray(node, "Names", &entries), let entries {
                let count = CGPDFArrayGetCount(entries)
                guard count <= 2 * OfflinePDFOutlineWorker.maximumNamedPairs,
                      count % 2 == 0 else { nameTreeIncomplete = true; return }
                for offset in stride(from: 0, to: count, by: 2) {
                    pairs += 1
                    guard pairs <= OfflinePDFOutlineWorker.maximumNamedPairs else {
                        nameTreeIncomplete = true
                        return
                    }
                    var raw: CGPDFStringRef?
                    guard CGPDFArrayGetString(entries, offset, &raw), let raw,
                          let key = rawStringBytes(raw) else {
                        nameTreeIncomplete = true
                        return
                    }
                    var array: CGPDFArrayRef?
                    if !CGPDFArrayGetArray(entries, offset + 1, &array) {
                        var wrapper: CGPDFDictionaryRef?
                        if CGPDFArrayGetDictionary(entries, offset + 1, &wrapper), let wrapper {
                            _ = CGPDFDictionaryGetArray(wrapper, "D", &array)
                        }
                    }
                    guard let array else { nameTreeIncomplete = true; return }
                    if named[key] != nil { duplicateNames.insert(key) }
                    named[key] = array
                }
            }
            var kids: CGPDFArrayRef?
            if CGPDFDictionaryGetArray(node, "Kids", &kids), let kids {
                guard CGPDFArrayGetCount(kids) <= 256 else { nameTreeIncomplete = true; return }
                for offset in 0..<CGPDFArrayGetCount(kids) {
                    var child: CGPDFDictionaryRef?
                    guard CGPDFArrayGetDictionary(kids, offset, &child), let child else {
                        nameTreeIncomplete = true
                        return
                    }
                    visit(child, depth + 1)
                }
            }
        }
        visit(root, 0)
        if nameTreeIncomplete { truncated = true; issueCount += 1 }
    }

    private func has(_ dictionary: CGPDFDictionaryRef, _ key: String) -> Bool {
        var object: CGPDFObjectRef?
        return CGPDFDictionaryGetObject(dictionary, key, &object)
    }
}
