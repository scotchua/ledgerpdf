import CoreGraphics
import Foundation
import PDFKit

struct ReaderPageLabel: Identifiable, Sendable {
    let pageIndex: Int
    let label: String
    var id: Int { pageIndex }

    static func display(_ label: String) -> String {
        if label.isEmpty { return "(blank)" }
        let scalars = label.unicodeScalars
        let count = scalars.count
        let displayed = scalars.prefix(96).enumerated().map { index, scalar in
            let category = scalar.properties.generalCategory
            let ambiguousSpace = scalar.properties.isWhitespace && (scalar.value != 32 || index == 0 || index == count - 1)
            let marker = scalar == "[" || scalar == "]" || (index == 0 && label == "(blank)")
            if marker || ambiguousSpace || scalar.properties.isDefaultIgnorableCodePoint ||
                [.control, .format, .lineSeparator, .paragraphSeparator].contains(category) {
                return String(format: "[U+%04X]", scalar.value)
            }
            return String(scalar)
        }.joined()
        return displayed + (count > 96 ? "[…\(count - 96) more]" : "")
    }
}

struct ReaderPageLabelIndex: Sendable {
    let sourceSHA256: String
    let pageCount: Int
    let visited: Int
    let omitted: Int
    let hasOriginalLabels: Bool
    let rows: [ReaderPageLabel]

    func matches(_ query: String, blanksOnly: Bool) -> [ReaderPageLabel] {
        if blanksOnly { return rows.filter { $0.label.isEmpty } }
        if query.isEmpty { return rows }
        return rows.filter { $0.label == query }
    }

    static func read(snapshot: Data, sourceSHA256: String, limit: Int = 5_000) throws -> Self {
        guard let provider = CGDataProvider(data: snapshot as CFData), let core = CGPDFDocument(provider),
              let catalog = core.catalog, let pdf = PDFDocument(data: snapshot), !pdf.isLocked,
              pdf.pageCount > 0, core.numberOfPages == pdf.pageCount else { throw LabelError.unreadable }
        var object: CGPDFObjectRef?
        guard CGPDFDictionaryGetObject(catalog, "PageLabels", &object) else {
            return Self(sourceSHA256: sourceSHA256, pageCount: pdf.pageCount, visited: 0, omitted: 0,
                        hasOriginalLabels: false, rows: [])
        }
        var root: CGPDFDictionaryRef?
        guard CGPDFDictionaryGetDictionary(catalog, "PageLabels", &root), let root else { throw LabelError.unreadable }
        var sections: [LabelSection] = []
        var seen = Set<CGPDFDictionaryRef>()
        try LabelSection.collect(root, depth: 0, pageCount: pdf.pageCount, seen: &seen, sections: &sections)
        guard sections.first?.start == 0 else { throw LabelError.unreadable }
        let count = min(pdf.pageCount, max(0, min(limit, 5_000)))
        var rows: [ReaderPageLabel] = []
        var section = 0
        for index in 0..<count {
            try Task.checkCancellation()
            if section + 1 < sections.count && index == sections[section + 1].start { section += 1 }
            guard let expected = sections[section].label(for: index) else { continue }
            let actual = autoreleasepool { pdf.page(at: index)?.label }
            // Suppress a target if a malformed table or reader-specific fallback disagrees.
            guard let actual, actual.utf8.elementsEqual(expected.utf8) else { continue }
            rows.append(ReaderPageLabel(pageIndex: index, label: actual))
        }
        return Self(sourceSHA256: sourceSHA256, pageCount: pdf.pageCount, visited: count,
                    omitted: count - rows.count, hasOriginalLabels: true, rows: rows)
    }
}

private enum LabelError: LocalizedError {
    case unreadable
    var errorDescription: String? { "The original page-label table could not be read reliably. You can still go to a physical page." }
}

private struct LabelSection {
    let start: Int
    let first: Int
    let prefix: String
    let style: String

    func label(for index: Int) -> String? {
        let n = first + index - start
        let suffix: String
        switch style {
        case "": suffix = ""
        case "D": suffix = String(n)
        case "R", "r":
            guard n <= 3_999 else { return nil }
            var left = n
            var roman = ""
            for (value, symbol) in [(1000,"M"),(900,"CM"),(500,"D"),(400,"CD"),(100,"C"),(90,"XC"),
                                     (50,"L"),(40,"XL"),(10,"X"),(9,"IX"),(5,"V"),(4,"IV"),(1,"I")] {
                while left >= value { roman += symbol; left -= value }
            }
            suffix = style == "r" ? roman.lowercased() : roman
        case "A", "a":
            let repeatCount = (n - 1) / 26 + 1
            guard repeatCount <= 256, let letter = UnicodeScalar((style == "A" ? 65 : 97) + (n - 1) % 26) else { return nil }
            suffix = String(repeating: String(letter), count: repeatCount)
        default: return nil
        }
        return prefix + suffix
    }

    static func collect(_ node: CGPDFDictionaryRef, depth: Int, pageCount: Int, seen: inout Set<CGPDFDictionaryRef>,
                        sections: inout [Self]) throws {
        try Task.checkCancellation()
        guard depth <= 16, seen.count < 5_000, seen.insert(node).inserted else { throw LabelError.unreadable }
        var nums: CGPDFArrayRef?
        var kids: CGPDFArrayRef?
        var item: CGPDFObjectRef?
        let hasNums = CGPDFDictionaryGetObject(node, "Nums", &item)
        let hasKids = CGPDFDictionaryGetObject(node, "Kids", &item)
        guard hasNums != hasKids else { throw LabelError.unreadable }
        let initial = sections.count
        if hasKids {
            guard CGPDFDictionaryGetArray(node, "Kids", &kids), let kids,
                  (1...5_000).contains(CGPDFArrayGetCount(kids)) else { throw LabelError.unreadable }
            for i in 0..<CGPDFArrayGetCount(kids) {
                var child: CGPDFDictionaryRef?
                guard CGPDFArrayGetDictionary(kids, i, &child), let child else { throw LabelError.unreadable }
                try collect(child, depth: depth + 1, pageCount: pageCount, seen: &seen, sections: &sections)
            }
            try validateLimits(node, minimum: sections[initial].start, maximum: sections[sections.count - 1].start)
            return
        }
        guard CGPDFDictionaryGetArray(node, "Nums", &nums), let nums else { throw LabelError.unreadable }
        let count = CGPDFArrayGetCount(nums)
        guard count > 0, count.isMultiple(of: 2), count / 2 <= 5_000 - sections.count else { throw LabelError.unreadable }
        for i in stride(from: 0, to: count, by: 2) {
            try Task.checkCancellation()
            var start = 0
            var dict: CGPDFDictionaryRef?
            guard CGPDFArrayGetInteger(nums, i, &start), (0..<pageCount).contains(start),
                  start > (sections.last?.start ?? -1), CGPDFArrayGetDictionary(nums, i + 1, &dict), let dict else {
                throw LabelError.unreadable
            }
            var first = 1
            var style = ""
            var prefix = ""
            if CGPDFDictionaryGetObject(dict, "St", &item) {
                guard CGPDFDictionaryGetInteger(dict, "St", &first), (1...1_000_000_000).contains(first) else {
                    throw LabelError.unreadable
                }
            }
            if CGPDFDictionaryGetObject(dict, "S", &item) {
                var name: UnsafePointer<CChar>?
                guard CGPDFDictionaryGetName(dict, "S", &name), let name, name[0] != 0, name[1] == 0,
                      ["D","R","r","A","a"].contains(String(cString: name)) else { throw LabelError.unreadable }
                style = String(cString: name)
            }
            if CGPDFDictionaryGetObject(dict, "P", &item) {
                var raw: CGPDFStringRef?
                guard CGPDFDictionaryGetString(dict, "P", &raw), let raw,
                      CGPDFStringGetLength(raw) <= 1_024,
                      let string = CGPDFStringCopyTextString(raw) as String? else { throw LabelError.unreadable }
                prefix = string
            }
            sections.append(Self(start: start, first: first, prefix: prefix, style: style))
        }
        try validateLimits(node, minimum: sections[initial].start, maximum: sections[sections.count - 1].start)
    }

    private static func validateLimits(_ node: CGPDFDictionaryRef, minimum: Int, maximum: Int) throws {
        var entry: CGPDFObjectRef?
        guard CGPDFDictionaryGetObject(node, "Limits", &entry) else { return }
        var limits: CGPDFArrayRef?
        var low = 0
        var high = 0
        guard CGPDFDictionaryGetArray(node, "Limits", &limits), let limits, CGPDFArrayGetCount(limits) == 2,
              CGPDFArrayGetInteger(limits, 0, &low), CGPDFArrayGetInteger(limits, 1, &high),
              low == minimum, high == maximum else { throw LabelError.unreadable }
    }
}
