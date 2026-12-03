import Foundation
import CryptoKit
import CoreGraphics
import PDFKit

/// Physical PDF metadata. The label is native PDF metadata and may be empty or duplicated.
struct PageInfo {
    let index: Int
    let label: String
    /// The visible CropBox in the page's unrotated PDF coordinate space.
    let cropBox: CGRect
    /// Native page rotation in degrees. A viewer applies this when drawing.
    let rotation: Int
}

/// A source-space alignment on the unrotated PDF page. Rendering applies the
/// target page's CropBox transform and rotation before placing the viewport.
enum NavigationAnchor: Equatable {
    case page
    case xyz(left: CGFloat?, top: CGFloat?)
    case fitRect(CGRect)
    case fitHorizontal(top: CGFloat)
    case fitVertical(left: CGFloat)
    /// The visible center and zoom at the moment a reader navigated away.
    /// Zoom is relative to fit width so rotation can change the viewport.
    case viewport(center: CGPoint, relativeZoom: CGFloat)

    func resolvedPoint(in crop: CGRect) -> CGPoint? {
        switch self {
        case .page: return nil
        case .xyz(let left, let top):
            guard left != nil || top != nil else { return nil }
            return CGPoint(x: left ?? crop.midX, y: top ?? crop.midY)
        case .fitRect(let rect): return CGPoint(x: rect.midX, y: rect.midY)
        case .fitHorizontal(let top): return CGPoint(x: crop.midX, y: top)
        case .fitVertical(let left): return CGPoint(x: left, y: crop.midY)
        case .viewport(let center, _): return center
        }
    }
}

/// A measured, live reading location. The UI reports this just before a
/// navigation; LocalPDF only accepts it for the page currently being read.
struct NavigationViewport: Equatable {
    let pageIndex: Int
    let center: CGPoint
    let relativeZoom: CGFloat
}

/// A local, resolved GoTo target. Coordinates remain in PDF page space.
struct NavigationTarget: Equatable {
    let pageIndex: Int
    let point: CGPoint?
    let anchor: NavigationAnchor

    init(pageIndex: Int, point: CGPoint? = nil) {
        self.pageIndex = pageIndex
        self.point = point
        self.anchor = point.map { .xyz(left: $0.x, top: $0.y) } ?? .page
    }

    init(pageIndex: Int, anchor: NavigationAnchor, point: CGPoint?) {
        self.pageIndex = pageIndex
        self.point = point
        self.anchor = anchor
    }
}

/// Only an internal page destination is representable in this public link model.
struct InternalLink {
    /// Touchable intersection of a Link annotation with the source CropBox.
    let rect: CGRect
    let targetPageIndex: Int
    let targetPoint: CGPoint?
    let targetAnchor: NavigationAnchor
}

enum LocalPDFError: Error {
    case localFileRequired
    case regularFileRequired
    case fileTooLarge
    case unreadablePDF
    case unsafePDFAction
}

/// A read-only PDF snapshot. The original URL is retained only so that an
/// explicitly requested separate copy can recheck its source revision.
/// The UI must render pages itself and use `internalLinks(on:)` for taps; handing
/// `document` to an action-enabled PDFView would bypass this link whitelist.
final class LocalPDF {
    static let maximumBytes = 128 * 1024 * 1024

    private let snapshot: Data
    private let sourceURL: URL
    let document: PDFDocument
    private let coreDocument: CGPDFDocument
    private var current: NavigationTarget
    private var backStack: [NavigationTarget] = []

    var pageCount: Int { document.pageCount }
    var currentPageIndex: Int { current.pageIndex }
    var currentTarget: NavigationTarget { current }
    var canGoBack: Bool { !backStack.isEmpty }

    /// Hash and prepare search on a background queue from the exact immutable
    /// bytes opened here. Search owns a separate PDFDocument, so the reader's
    /// displayed PDFKit objects are never used concurrently by Find.
    /// Completion runs off main; the caller must dispatch UI updates to main.
    func makeOfflineSearchWorker(
        completion: @escaping (Result<OfflinePDFSearchWorker, Error>) -> Void
    ) {
        let openedBytes = snapshot
        let callback = OfflineFindCompletionBox(completion)
        DispatchQueue.global(qos: .userInitiated).async {
            callback.run(Result { try OfflinePDFSearchWorker(snapshot: openedBytes) })
        }
    }

    func checkNoteEligibility() async throws {
        let bytes = snapshot
        let eligibility = await Task.detached(priority: .userInitiated) {
            PDFNoteCopy.checkEligibility(snapshot: bytes)
        }.value
        guard eligibility.eligible else {
            throw PDFNoteCopyError.unsupported(eligibility.reason ?? "Choose an ordinary saved PDF for a note copy.")
        }
    }

    func prepareNote(pageIndex: Int, point: CGPoint, contents: String) async throws -> PDFNoteCopyResult {
        let bytes = snapshot
        return try await Task.detached(priority: .userInitiated) {
            try PDFNoteCopy.make(snapshot: bytes, pageIndex: pageIndex, point: point, contents: contents)
        }.value
    }

    func publishNote(_ prepared: PDFNoteCopyResult, to directory: URL,
                     filename: String) async throws -> NotePublishedCopy {
        let bytes = snapshot
        let source = sourceURL
        return try await Task.detached(priority: .userInitiated) {
            let digest = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            guard digest == prepared.sourceSHA256 else { throw NotePublishError.sourceChanged }
            return try NoteFilePublisher.publish(prepared.data, source: source, expectedSourceSHA256: digest,
                                                 directory: directory, filename: filename)
        }.value
    }

    private init(snapshot: Data, document: PDFDocument, coreDocument: CGPDFDocument, sourceURL: URL) {
        self.snapshot = snapshot
        self.sourceURL = sourceURL
        self.document = document
        self.coreDocument = coreDocument
        self.current = NavigationTarget(pageIndex: 0, point: nil)
    }

    static func open(url: URL) throws -> LocalPDF {
        guard url.isFileURL else { throw LocalPDFError.localFileRequired }
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }

        var coordinatorError: NSError?
        var readResult: Result<Data, Error>?
        NSFileCoordinator(filePresenter: nil).coordinate(
            readingItemAt: url, options: .withoutChanges, error: &coordinatorError
        ) { coordinatedURL in
            readResult = Result { try readBoundedSnapshot(coordinatedURL) }
        }
        if let coordinatorError { throw coordinatorError }
        guard let readResult else { throw LocalPDFError.unreadablePDF }
        let bytes = try readResult.get()
        guard let provider = CGDataProvider(data: bytes as CFData),
              let core = CGPDFDocument(provider), core.numberOfPages > 0,
              !core.isEncrypted else { throw LocalPDFError.unreadablePDF }
        guard !hasDocumentAction(core) else { throw LocalPDFError.unsafePDFAction }
        guard let pdf = PDFDocument(data: bytes), pdf.pageCount == core.numberOfPages,
              !pdf.isLocked else { throw LocalPDFError.unreadablePDF }
        // The UI only displays a static thumbnail and dispatches our whitelisted
        // link overlay. Do not mutate non-link annotations: PDFKit may discard
        // their saved appearance when its action property is rewritten.
        for index in 0..<pdf.pageCount {
            for annotation in pdf.page(at: index)?.annotations ?? [] {
                if annotation.type == "Link" && !(annotation.action is PDFActionGoTo) {
                    annotation.action = nil
                    annotation.url = nil
                }
            }
        }
        return LocalPDF(snapshot: bytes, document: pdf, coreDocument: core, sourceURL: url)
    }

    private static func hasDocumentAction(_ pdf: CGPDFDocument) -> Bool {
        guard let catalog = pdf.catalog else { return true }
        var value: CGPDFObjectRef?
        if CGPDFDictionaryGetObject(catalog, "AA", &value) { return true }
        if CGPDFDictionaryGetObject(catalog, "OpenAction", &value) {
            // A local page destination only sets a starting view. We never
            // dispatch it, and reject scripts, remote actions and malformed
            // destinations before PDFKit sees the document.
            var array: CGPDFArrayRef?
            if CGPDFDictionaryGetArray(catalog, "OpenAction", &array), let array {
                if destinationPageIndex(array, pdf) == nil { return true }
            } else {
                var action: CGPDFDictionaryRef?
                guard CGPDFDictionaryGetDictionary(catalog, "OpenAction", &action), let action,
                      name(action, "S") == "GoTo",
                      let destination = destinationArray(action, "D", in: pdf),
                      destinationPageIndex(destination, pdf) != nil else { return true }
            }
        }
        var names: CGPDFDictionaryRef?
        if CGPDFDictionaryGetDictionary(catalog, "Names", &names), let names,
           CGPDFDictionaryGetObject(names, "JavaScript", &value) { return true }
        return false
    }

    private static func destinationPageIndex(_ destination: CGPDFArrayRef,
                                              _ pdf: CGPDFDocument) -> Int? {
        guard explicitTarget(destination) != nil else { return nil }
        var target: CGPDFDictionaryRef?
        guard CGPDFArrayGetDictionary(destination, 0, &target), let target else { return nil }
        return (1...pdf.numberOfPages).first { pdf.page(at: $0)?.dictionary == target }.map { $0 - 1 }
    }

    private static func destinationArray(_ dictionary: CGPDFDictionaryRef, _ key: String,
                                         in pdf: CGPDFDocument) -> CGPDFArrayRef? {
        var direct: CGPDFArrayRef?
        if CGPDFDictionaryGetArray(dictionary, key, &direct), let direct { return direct }
        var named: UnsafePointer<CChar>?
        if CGPDFDictionaryGetName(dictionary, key, &named), let named {
            return namedDestination(String(cString: named), in: pdf)
        }
        var text: CGPDFStringRef?
        if CGPDFDictionaryGetString(dictionary, key, &text), let text,
           let key = CGPDFStringCopyTextString(text) as String? {
            return namedDestination(key, in: pdf)
        }
        return nil
    }

    private static func namedDestination(_ key: String, in pdf: CGPDFDocument) -> CGPDFArrayRef? {
        guard !key.isEmpty && key.utf8.count <= 256, let catalog = pdf.catalog else { return nil }
        var legacy: CGPDFDictionaryRef?
        if CGPDFDictionaryGetDictionary(catalog, "Dests", &legacy), let legacy {
            var array: CGPDFArrayRef?
            if CGPDFDictionaryGetArray(legacy, key, &array), let array { return array }
            var wrapped: CGPDFDictionaryRef?
            if CGPDFDictionaryGetDictionary(legacy, key, &wrapped), let wrapped,
               CGPDFDictionaryGetArray(wrapped, "D", &array), let array { return array }
        }
        var names: CGPDFDictionaryRef?
        var tree: CGPDFDictionaryRef?
        guard CGPDFDictionaryGetDictionary(catalog, "Names", &names), let names,
              CGPDFDictionaryGetDictionary(names, "Dests", &tree), let tree else { return nil }
        var visited = 0
        var scannedPairs = 0
        func visit(_ node: CGPDFDictionaryRef, _ depth: Int) -> CGPDFArrayRef? {
            visited += 1
            guard depth <= 16 && visited <= 2048 else { return nil }
            var entries: CGPDFArrayRef?
            if CGPDFDictionaryGetArray(node, "Names", &entries), let entries {
                let count = CGPDFArrayGetCount(entries)
                guard count <= 4096 && count % 2 == 0 else { return nil }
                for offset in stride(from: 0, to: count, by: 2) {
                    scannedPairs += 1
                    guard scannedPairs <= 4096 else { return nil }
                    var label: CGPDFStringRef?
                    guard CGPDFArrayGetString(entries, offset, &label), let label,
                          let name = CGPDFStringCopyTextString(label) as String? else { return nil }
                    if name != key { continue }
                    var array: CGPDFArrayRef?
                    if CGPDFArrayGetArray(entries, offset + 1, &array), let array { return array }
                    var wrapped: CGPDFDictionaryRef?
                    if CGPDFArrayGetDictionary(entries, offset + 1, &wrapped), let wrapped,
                       CGPDFDictionaryGetArray(wrapped, "D", &array), let array { return array }
                    return nil
                }
            }
            var kids: CGPDFArrayRef?
            if CGPDFDictionaryGetArray(node, "Kids", &kids), let kids {
                guard CGPDFArrayGetCount(kids) <= 256 else { return nil }
                for offset in 0..<CGPDFArrayGetCount(kids) {
                    var child: CGPDFDictionaryRef?
                    guard CGPDFArrayGetDictionary(kids, offset, &child), let child else { return nil }
                    if let result = visit(child, depth + 1) { return result }
                }
            }
            return nil
        }
        return visit(tree, 0)
    }

    private static func readBoundedSnapshot(_ url: URL) throws -> Data {
        let attributes = try FileManager.default.attributesOfItem(atPath: url.path)
        guard attributes[.type] as? FileAttributeType == .typeRegular else {
            throw LocalPDFError.regularFileRequired
        }
        let file = try FileHandle(forReadingFrom: url)
        defer { try? file.close() }
        let length = try file.seekToEnd()
        guard length <= UInt64(maximumBytes) else { throw LocalPDFError.fileTooLarge }
        try file.seek(toOffset: 0)
        var bytes = Data()
        bytes.reserveCapacity(Int(length))
        while true {
            let remaining = maximumBytes - bytes.count
            let chunk = try file.read(upToCount: min(64 * 1024, remaining + 1)) ?? Data()
            if chunk.isEmpty { break }
            guard chunk.count <= remaining else { throw LocalPDFError.fileTooLarge }
            bytes.append(chunk)
        }
        return bytes
    }

    func page(at index: Int) -> PageInfo? {
        guard index >= 0, let page = document.page(at: index) else { return nil }
        return PageInfo(index: index, label: page.label ?? String(index + 1),
                        cropBox: page.bounds(for: .cropBox), rotation: page.rotation)
    }

    func internalLinks(on index: Int) -> [InternalLink] {
        guard index >= 0, let page = document.page(at: index) else { return [] }
        let visible = page.bounds(for: .cropBox)
        let rawLinks = explicitGoToLinks(on: index)
        return page.annotations.compactMap { annotation in
            guard annotation.type == "Link" else { return nil }
            // A URL, Launch, remote GoTo, or script action is never returned.
            let destination: PDFDestination
            if let action = annotation.action {
                guard let goTo = action as? PDFActionGoTo else { return nil }
                destination = goTo.destination
            } else if let direct = annotation.destination {
                destination = direct
            } else {
                return nil
            }
            guard let targetPage = destination.page else { return nil }
            let targetIndex = document.index(for: targetPage)
            guard targetIndex >= 0 && targetIndex < document.pageCount else { return nil }
            let candidates = rawLinks.filter { $0.rect.nearlyEquals(annotation.bounds) &&
                                               $0.pageIndex == targetIndex }
            guard candidates.count == 1 else { return nil }
            let rect = annotation.bounds.intersection(visible)
            guard !rect.isNull && !rect.isEmpty && rect.isFinite else { return nil }
            let anchor = candidates[0].target
            let targetPoint = anchor.resolvedPoint(in: document.page(at: targetIndex)!.bounds(for: .cropBox))
            return InternalLink(rect: rect, targetPageIndex: targetIndex, targetPoint: targetPoint,
                                targetAnchor: anchor)
        }
    }

    private func explicitGoToLinks(on index: Int) -> [(rect: CGRect, pageIndex: Int, target: NavigationAnchor)] {
        guard let page = coreDocument.page(at: index + 1), let dictionary = page.dictionary else { return [] }
        var annotationArray: CGPDFArrayRef?
        guard CGPDFDictionaryGetArray(dictionary, "Annots", &annotationArray),
              let annotationArray else { return [] }
        var found: [(rect: CGRect, pageIndex: Int, target: NavigationAnchor)] = []
        for offset in 0..<CGPDFArrayGetCount(annotationArray) {
            var rawAnnotation: CGPDFDictionaryRef?
            guard CGPDFArrayGetDictionary(annotationArray, offset, &rawAnnotation),
                  let rawAnnotation, Self.name(rawAnnotation, "Subtype") == "Link",
                  let rect = Self.rawRect(rawAnnotation) else { continue }
            var action: CGPDFDictionaryRef?
            var destinationArray: CGPDFArrayRef?
            if CGPDFDictionaryGetDictionary(rawAnnotation, "A", &action), let action {
                guard Self.name(action, "S") == "GoTo",
                      let resolved = Self.destinationArray(action, "D", in: coreDocument) else { continue }
                destinationArray = resolved
            } else {
                guard let resolved = Self.destinationArray(rawAnnotation, "Dest", in: coreDocument) else { continue }
                destinationArray = resolved
            }
            guard let destinationArray,
                  let pageIndex = Self.destinationPageIndex(destinationArray, coreDocument),
                  let target = Self.explicitTarget(destinationArray) else { continue }
            found.append((rect, pageIndex, target))
        }
        return found
    }

    private static func name(_ dictionary: CGPDFDictionaryRef, _ key: String) -> String? {
        var pointer: UnsafePointer<CChar>?
        guard CGPDFDictionaryGetName(dictionary, key, &pointer), let pointer else { return nil }
        return String(cString: pointer)
    }

    private static func number(_ array: CGPDFArrayRef, _ index: Int) -> CGFloat? {
        var value: CGPDFReal = 0
        guard CGPDFArrayGetNumber(array, index, &value), value.isFinite,
              abs(value) < 1_000_000_000 else { return nil }
        return CGFloat(value)
    }

    /// Outer optional distinguishes a valid PDF null from a malformed value.
    private static func nullableNumber(_ array: CGPDFArrayRef, _ index: Int) -> CGFloat?? {
        var object: CGPDFObjectRef?
        guard CGPDFArrayGetObject(array, index, &object), let object else { return nil }
        if CGPDFObjectGetType(object) == .null { return .some(nil) }
        guard let value = number(array, index) else { return nil }
        return .some(value)
    }

    private static func rawRect(_ dictionary: CGPDFDictionaryRef) -> CGRect? {
        var array: CGPDFArrayRef?
        guard CGPDFDictionaryGetArray(dictionary, "Rect", &array), let array,
              CGPDFArrayGetCount(array) == 4,
              let left = number(array, 0), let bottom = number(array, 1),
              let right = number(array, 2), let top = number(array, 3),
              right != left, top != bottom else { return nil }
        return CGRect(x: min(left, right), y: min(bottom, top),
                      width: abs(right - left), height: abs(top - bottom))
    }

    private static func explicitTarget(_ array: CGPDFArrayRef) -> NavigationAnchor? {
        guard CGPDFArrayGetCount(array) >= 2 else { return nil }
        var targetPage: CGPDFDictionaryRef?
        guard CGPDFArrayGetDictionary(array, 0, &targetPage), targetPage != nil else { return nil }
        var modePointer: UnsafePointer<CChar>?
        guard CGPDFArrayGetName(array, 1, &modePointer), let modePointer else { return nil }
        let mode = String(cString: modePointer)
        switch mode {
        case "XYZ":
            guard CGPDFArrayGetCount(array) == 5,
                  let x = nullableNumber(array, 2), let y = nullableNumber(array, 3),
                  nullableNumber(array, 4) != nil else { return nil }
            return .xyz(left: x, top: y)
        case "FitR":
            guard CGPDFArrayGetCount(array) == 6,
                  let left = number(array, 2), let bottom = number(array, 3),
                  let right = number(array, 4), let top = number(array, 5),
                  right > left, top > bottom else { return nil }
            return .fitRect(CGRect(x: left, y: bottom, width: right - left, height: top - bottom))
        case "Fit", "FitB": return .page
        case "FitH", "FitBH":
            guard let top = number(array, 2) else { return .page }
            return .fitHorizontal(top: top)
        case "FitV", "FitBV":
            guard let left = number(array, 2) else { return .page }
            return .fitVertical(left: left)
        default: return nil
        }
    }

    @discardableResult
    func go(to link: InternalLink, from viewport: NavigationViewport? = nil) -> NavigationTarget {
        let next = NavigationTarget(pageIndex: link.targetPageIndex, anchor: link.targetAnchor,
                                    point: link.targetPoint)
        if next != current {
            backStack.append(sourceForHistory(viewport))
            current = next
        }
        return current
    }

    @discardableResult
    func go(toPage index: Int, point: CGPoint? = nil,
            from viewport: NavigationViewport? = nil, recordReadingPosition: Bool = false) -> NavigationTarget? {
        guard index >= 0 && index < document.pageCount else { return nil }
        let next = NavigationTarget(pageIndex: index, point: point)
        if next != current || recordReadingPosition {
            backStack.append(sourceForHistory(viewport))
            current = next
        }
        return current
    }

    private func sourceForHistory(_ viewport: NavigationViewport?) -> NavigationTarget {
        guard let viewport, viewport.pageIndex == current.pageIndex,
              let crop = page(at: current.pageIndex)?.cropBox,
              viewport.center.x.isFinite, viewport.center.y.isFinite,
              viewport.center.x >= crop.minX, viewport.center.x <= crop.maxX,
              viewport.center.y >= crop.minY, viewport.center.y <= crop.maxY,
              viewport.relativeZoom.isFinite,
              viewport.relativeZoom > 0 else { return current }
        return NavigationTarget(pageIndex: current.pageIndex,
                                anchor: .viewport(center: viewport.center,
                                                  relativeZoom: viewport.relativeZoom),
                                point: viewport.center)
    }

    @discardableResult
    func back() -> NavigationTarget? {
        guard let previous = backStack.popLast() else { return nil }
        current = previous
        return current
    }
}

private extension CGRect {
    var isFinite: Bool {
        [minX, minY, maxX, maxY].allSatisfy(\.isFinite)
    }

    func nearlyEquals(_ other: CGRect) -> Bool {
        abs(minX - other.minX) < 0.01 && abs(minY - other.minY) < 0.01 &&
        abs(maxX - other.maxX) < 0.01 && abs(maxY - other.maxY) < 0.01
    }
}
