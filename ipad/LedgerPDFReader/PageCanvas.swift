import PDFKit
import SwiftUI
import UIKit

/// Synchronous, in-memory handoff from the scroll view to navigation buttons.
/// It is deliberately not Observable: reading position is not document state.
final class PageViewportStore {
    var current: NavigationViewport?
}

/// A static PDFKit rendering in a UIKit zoom surface. PDFView is deliberately
/// absent: only LocalPDF's internal GoTo links can trigger navigation.
struct PageCanvas: UIViewRepresentable {
    let besideTape: Bool
    let page: PDFPage
    let pageIndex: Int
    let links: [InternalLink]
    let findRects: [OfflineFindRect]
    let findLandingRect: OfflineFindRect?
    let selectedComment: ReaderPDFComment?
    let navigationToken: Int
    let targetAnchor: NavigationAnchor
    let viewportStore: PageViewportStore
    let labelForPage: (Int) -> String
    let onOpenLink: (InternalLink, NavigationViewport?) -> Void
    let placingNote: Bool
    let onPlaceNote: (Int, CGPoint) -> Void

    func makeUIView(context: Context) -> PDFPageCanvasView {
        PDFPageCanvasView()
    }

    func updateUIView(_ view: PDFPageCanvasView, context: Context) {
        view.besideTape = besideTape
        view.configure(page: page, pageIndex: pageIndex, links: links, findRects: findRects,
                       findLandingRect: findLandingRect, selectedComment: selectedComment,
                       navigationToken: navigationToken, targetAnchor: targetAnchor,
                       viewportStore: viewportStore, labelForPage: labelForPage,
                       onOpenLink: onOpenLink, placingNote: placingNote,
                       onPlaceNote: onPlaceNote)
    }
}

private struct LinkHit {
    let link: InternalLink
    let rect: CGRect
    let label: String
}

/// The model supplies clipped visual CropBox rectangles. This overlay has no
/// gestures and cannot dispatch any PDF annotation action.
private final class FindHighlightLayer: UIView {
    var normalizedRects: [OfflineFindRect] = [] {
        didSet { setNeedsDisplay(); refreshAccessibility() }
    }

    override init(frame: CGRect) {
        super.init(frame: frame)
        isOpaque = false
        backgroundColor = .clear
        isUserInteractionEnabled = false
        isAccessibilityElement = false
    }

    required init?(coder: NSCoder) {
        fatalError("FindHighlightLayer is created in code")
    }

    override func draw(_ rect: CGRect) {
        guard let context = UIGraphicsGetCurrentContext() else { return }
        context.setFillColor(UIColor(red: 1, green: 0.86, blue: 0.1, alpha: 0.32).cgColor)
        context.setStrokeColor(UIColor(red: 0.95, green: 0.45, blue: 0.03, alpha: 0.95).cgColor)
        context.setLineWidth(1)
        for item in normalizedRects {
            guard let box = box(for: item) else { continue }
            context.fill(box)
            context.stroke(box)
        }
    }

    private func box(for item: OfflineFindRect) -> CGRect? {
        guard item.x.isFinite, item.y.isFinite, item.width.isFinite, item.height.isFinite,
              item.width > 0, item.height > 0 else { return nil }
        let box = CGRect(x: item.x * bounds.width, y: item.y * bounds.height,
                         width: item.width * bounds.width, height: item.height * bounds.height)
            .intersection(bounds)
        return box.isNull || box.isEmpty ? nil : box
    }

    private func refreshAccessibility() {
        accessibilityElements = normalizedRects.enumerated().compactMap { index, item in
            guard let box = box(for: item) else { return nil }
            let element = UIAccessibilityElement(accessibilityContainer: self)
            element.accessibilityLabel = "Selected native text result, line \(index + 1)"
            element.accessibilityIdentifier = index == 0
                ? "reader.find.highlight" : "reader.find.highlight.\(index + 1)"
            element.accessibilityFrameInContainerSpace = box
            return element
        }
    }
}

private final class LinkAccessibilityElement: UIAccessibilityElement {
    var activateLink: (() -> Void)?

    override func accessibilityActivate() -> Bool {
        guard let activateLink else { return false }
        activateLink()
        return true
    }
}

/// Resolves overlapping 44-point hit regions against the actual printed link
/// rectangle first, then the nearest rectangle for a forgiving edge tap.
private final class InternalLinkLayer: UIView {
    var hits: [LinkHit] = [] {
        didSet { refreshAccessibility(); setNeedsDisplay() }
    }
    var zoomScale: CGFloat = 1 {
        didSet { refreshAccessibility() }
    }
    var onOpenLink: ((InternalLink) -> Void)?

    override init(frame: CGRect) {
        super.init(frame: frame)
        isOpaque = false
        backgroundColor = .clear
        isAccessibilityElement = false
        let tap = UITapGestureRecognizer(target: self, action: #selector(tapped(_:)))
        tap.cancelsTouchesInView = false
        addGestureRecognizer(tap)
    }

    required init?(coder: NSCoder) {
        fatalError("InternalLinkLayer is created in code")
    }

    override func draw(_ rect: CGRect) {
        guard let context = UIGraphicsGetCurrentContext() else { return }
        context.setLineWidth(1 / max(zoomScale, 0.1))
        for hit in hits {
            context.setFillColor(UIColor.systemBlue.withAlphaComponent(0.08).cgColor)
            context.fill(hit.rect)
            context.setStrokeColor(UIColor.systemBlue.withAlphaComponent(0.7).cgColor)
            context.stroke(hit.rect)
        }
    }

    @objc private func tapped(_ recognizer: UITapGestureRecognizer) {
        let point = recognizer.location(in: self)
        let insideExact = hits.enumerated().filter { $0.element.rect.contains(point) }
        if let match = insideExact.min(by: {
            ($0.element.rect.width * $0.element.rect.height) <
            ($1.element.rect.width * $1.element.rect.height)
        }) {
            onOpenLink?(match.element.link)
            return
        }
        let nearby = hits.enumerated().filter { expanded($0.element.rect).contains(point) }
        if let match = nearby.min(by: {
            distance(point, to: $0.element.rect) < distance(point, to: $1.element.rect)
        }) {
            onOpenLink?(match.element.link)
        }
    }

    private func distance(_ point: CGPoint, to rect: CGRect) -> CGFloat {
        let dx = max(rect.minX - point.x, 0, point.x - rect.maxX)
        let dy = max(rect.minY - point.y, 0, point.y - rect.maxY)
        return dx * dx + dy * dy
    }

    private func expanded(_ rect: CGRect) -> CGRect {
        let minimum = 44 / max(zoomScale, 0.1)
        return rect.insetBy(dx: -max(0, minimum - rect.width) / 2,
                            dy: -max(0, minimum - rect.height) / 2)
    }

    private func refreshAccessibility() {
        accessibilityElements = hits.enumerated().map { index, hit in
            let element = LinkAccessibilityElement(accessibilityContainer: self)
            element.accessibilityLabel = hit.label
            element.accessibilityIdentifier = "reader.internalLink.\(index + 1)"
            element.accessibilityTraits = [.link, .button]
            element.accessibilityFrameInContainerSpace = expanded(hit.rect)
            element.activateLink = { [weak self] in self?.onOpenLink?(hit.link) }
            return element
        }
    }
}

/// A one-shot gesture over the printed page. It is enabled only while the
/// person is placing a note; link actions remain disabled in that mode.
private final class NotePlacementLayer: UIView {
    var onTap: ((CGPoint) -> Void)?
    var onActivate: (() -> Bool)?

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .clear
        isAccessibilityElement = true
        accessibilityTraits = [.button]
        accessibilityLabel = "Tap the PDF page to place a note"
        accessibilityIdentifier = "reader.note.pageTarget"
        let recognizer = UITapGestureRecognizer(target: self, action: #selector(tapped(_:)))
        recognizer.cancelsTouchesInView = false
        addGestureRecognizer(recognizer)
    }

    required init?(coder: NSCoder) {
        fatalError("NotePlacementLayer is created in code")
    }

    @objc private func tapped(_ recognizer: UITapGestureRecognizer) {
        guard recognizer.state == .ended else { return }
        onTap?(recognizer.location(in: self))
    }

    override func accessibilityActivate() -> Bool {
        onActivate?() ?? false
    }
}

final class PDFPageCanvasView: UIView, UIScrollViewDelegate {
    private let scroll = UIScrollView()
    private let surface = UIView()
    private let image = UIImageView()
    private let findHighlight = FindHighlightLayer()
    private let commentOutline = UIView()
    private let linkLayer = InternalLinkLayer()
    private let noteLayer = NotePlacementLayer()
    private var renderedPage: PDFPage?
    private var renderedPageIndex = -1
    private var viewportStore: PageViewportStore?
    private var pageSize = CGSize(width: 1, height: 1)
    private var lastNavigationToken = -1
    private var pendingAnchor: NavigationAnchor = .page
    private var pendingFindRect: OfflineFindRect?
    private var navigationPending = false
    var besideTape = false
    private var resetZoom = true
    private var lastViewport = CGSize.zero

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = UIColor.systemGroupedBackground
        scroll.delegate = self
        scroll.backgroundColor = UIColor.systemGroupedBackground
        scroll.contentInsetAdjustmentBehavior = .never
        scroll.bouncesZoom = true
        scroll.showsHorizontalScrollIndicator = true
        scroll.showsVerticalScrollIndicator = true
        scroll.accessibilityIdentifier = "reader.scrollView"
        addSubview(scroll)
        surface.backgroundColor = .white
        surface.accessibilityIdentifier = "reader.pageSurface"
        surface.layer.shadowColor = UIColor.black.cgColor
        surface.layer.shadowOpacity = 0.16
        surface.layer.shadowRadius = 5
        surface.layer.shadowOffset = CGSize(width: 0, height: 2)
        scroll.addSubview(surface)
        image.contentMode = .scaleToFill
        image.isUserInteractionEnabled = false
        surface.addSubview(image)
        surface.addSubview(findHighlight)
        commentOutline.isUserInteractionEnabled = false
        commentOutline.isAccessibilityElement = true
        commentOutline.accessibilityIdentifier = "reader.comments.selected"
        commentOutline.layer.borderColor = UIColor.systemBlue.cgColor
        commentOutline.layer.borderWidth = 1.5
        commentOutline.layer.cornerRadius = 2
        commentOutline.isHidden = true
        surface.addSubview(commentOutline)
        surface.addSubview(linkLayer)
        surface.addSubview(noteLayer)
        noteLayer.isHidden = true
    }

    required init?(coder: NSCoder) {
        fatalError("PDFPageCanvasView is created in code")
    }

    func configure(page: PDFPage, pageIndex: Int, links: [InternalLink], findRects: [OfflineFindRect],
                   findLandingRect: OfflineFindRect?, selectedComment: ReaderPDFComment?,
                   navigationToken: Int,
                   targetAnchor: NavigationAnchor, viewportStore: PageViewportStore,
                   labelForPage: (Int) -> String,
                   onOpenLink: @escaping (InternalLink, NavigationViewport?) -> Void,
                   placingNote: Bool, onPlaceNote: @escaping (Int, CGPoint) -> Void) {
        self.viewportStore = viewportStore
        linkLayer.isUserInteractionEnabled = !placingNote
        noteLayer.isHidden = !placingNote
        noteLayer.onTap = { [weak self] visual in
            guard let self, let page = self.renderedPage else { return }
            let crop = page.bounds(for: .cropBox)
            let source = CGPoint(x: visual.x, y: self.pageSize.height - visual.y)
                .applying(page.transform(for: .cropBox).inverted())
            guard visual.x >= 0, visual.y >= 0,
                  visual.x <= self.pageSize.width, visual.y <= self.pageSize.height,
                  source.x.isFinite, source.y.isFinite, crop.contains(source) else { return }
            onPlaceNote(self.renderedPageIndex, source)
        }
        noteLayer.onActivate = { [weak self] in
            guard let self, let visible = self.captureViewport(),
                  visible.pageIndex == self.renderedPageIndex else { return false }
            onPlaceNote(visible.pageIndex, visible.center)
            return true
        }
        linkLayer.onOpenLink = { [weak self] link in
            onOpenLink(link, self?.captureViewport())
        }
        // PDFDocument may vend a different PDFPage wrapper for the same
        // physical page during a SwiftUI state update (such as arming a note).
        // Keep the person's current pan and zoom in that case.
        let changedPage = renderedPageIndex != pageIndex ||
            renderedPage?.document !== page.document
        if changedPage {
            renderedPage = page
            renderedPageIndex = pageIndex
            viewportStore.current = nil
            let box = page.bounds(for: .cropBox)
            let quarterTurn = (page.rotation % 180) != 0
            pageSize = CGSize(width: max(1, quarterTurn ? box.height : box.width),
                              height: max(1, quarterTurn ? box.width : box.height))
            // PDFKit's thumbnail includes native annotation appearances. It is
            // a rendered image only; no PDF action or source write is possible.
            let factor = min(4, 4096 / max(pageSize.width, pageSize.height))
            image.image = page.thumbnail(of: CGSize(width: pageSize.width * factor,
                                                    height: pageSize.height * factor),
                                         for: .cropBox)
            scroll.minimumZoomScale = 0.1
            scroll.zoomScale = 1
            surface.transform = .identity
            surface.frame = CGRect(origin: .zero, size: pageSize)
            image.frame = surface.bounds
            findHighlight.frame = surface.bounds
            findHighlight.normalizedRects = findRects
            linkLayer.frame = surface.bounds
            noteLayer.frame = surface.bounds
            scroll.contentSize = pageSize
            scroll.contentOffset = .zero
            resetZoom = true
        } else {
            renderedPage = page
            renderedPageIndex = pageIndex
        }

        findHighlight.normalizedRects = findRects

        let transform = page.transform(for: .cropBox)
        if let comment = selectedComment, comment.pageIndex == pageIndex {
            commentOutline.frame = pageRect(comment.rect)
            commentOutline.accessibilityLabel = "Selected \(comment.title), physical page \(pageIndex + 1), annotation \(comment.annotationIndex + 1)"
            commentOutline.accessibilityValue = comment.id
            commentOutline.isHidden = false
        } else {
            commentOutline.isHidden = true
            commentOutline.accessibilityValue = nil
        }
        linkLayer.hits = links.enumerated().compactMap { number, link in
            let converted = link.rect.applying(transform).standardized
            let rect = CGRect(x: converted.minX, y: pageSize.height - converted.maxY,
                              width: converted.width, height: converted.height)
                .intersection(CGRect(origin: .zero, size: pageSize))
            guard !rect.isNull && !rect.isEmpty else { return nil }
            let label = labelForPage(link.targetPageIndex)
            let detail = label.isEmpty ? "blank label" : "label \(label)"
            return LinkHit(link: link, rect: rect,
                           label: "Internal link \(number + 1), page \(link.targetPageIndex + 1), \(detail)")
        }
        if navigationToken != lastNavigationToken {
            lastNavigationToken = navigationToken
            pendingAnchor = targetAnchor
            pendingFindRect = findLandingRect
            navigationPending = true
        }
        setNeedsLayout()
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        guard bounds.width > 0, bounds.height > 0 else { return }
        let resizing = lastViewport != .zero && lastViewport != bounds.size && !resetZoom
        let oldZoom = max(scroll.zoomScale, 0.01)
        let visibleCenter = resizing ? CGPoint(
            x: (scroll.contentOffset.x + lastViewport.width / 2 - surface.frame.minX) / oldZoom,
            y: (scroll.contentOffset.y + lastViewport.height / 2 - surface.frame.minY) / oldZoom
        ) : nil
        scroll.frame = bounds
        if resetZoom || lastViewport != bounds.size {
            let oldMinimum = scroll.minimumZoomScale
            let widthZoom = oldZoom * pageSize.width / max(lastViewport.width, 1)
            let heightOnlyResize = !resetZoom && lastViewport != .zero &&
                abs(lastViewport.width - bounds.width) <= 1
            // A docked inspector changes page width. Keep width-fit pages readable
            // without discarding a user's manually zoomed position.
            let fittedToPage = abs(oldZoom - oldMinimum) <= max(0.001, oldMinimum * 0.001)
            let fitPage = min(bounds.width / pageSize.width, bounds.height / pageSize.height)
            let fitWidth = bounds.width / pageSize.width
            scroll.minimumZoomScale = max(0.05, fitPage)
            scroll.maximumZoomScale = max(8, fitWidth * 6)
            // Width-fit and whole-page fit coincide in a tall window. When
            // entry shortens it, keep a readable width instead of a thumbnail.
            let fitAfterResize = besideTape && bounds.height < 350 ? fitWidth : scroll.minimumZoomScale
            scroll.zoomScale = resetZoom ? min(fitWidth, scroll.maximumZoomScale)
                : min(scroll.maximumZoomScale, max(scroll.minimumZoomScale,
                                                   fittedToPage ? fitAfterResize :
                                                   heightOnlyResize ? oldZoom : widthZoom * fitWidth))
            resetZoom = false
            lastViewport = bounds.size
        }
        centerSurface()
        if let visibleCenter, !navigationPending {
            position(visibleCenter, horizontalAt: bounds.midX, verticalAt: bounds.midY)
        } else {
            setClampedOffset(scroll.contentOffset)
        }
        if navigationPending {
            navigationPending = false
            if let pendingFindRect { land(onFindRect: pendingFindRect) }
            else { land(on: pendingAnchor) }
        }
        publishViewport()
    }

    private func captureViewport() -> NavigationViewport? {
        guard !navigationPending, let page = renderedPage, renderedPageIndex >= 0,
              scroll.bounds.width > 0, scroll.bounds.height > 0,
              scroll.zoomScale.isFinite, scroll.zoomScale > 0 else { return nil }
        let zoom = scroll.zoomScale
        // UIScrollView's bounds origin already includes its content offset.
        let visual = CGPoint(
            x: (scroll.bounds.midX - surface.frame.minX) / zoom,
            y: (scroll.bounds.midY - surface.frame.minY) / zoom
        )
        let unrotated = CGPoint(x: visual.x, y: pageSize.height - visual.y)
            .applying(page.transform(for: .cropBox).inverted())
        let crop = page.bounds(for: .cropBox)
        let fitWidth = scroll.bounds.width / pageSize.width
        let relativeZoom = zoom / fitWidth
        guard unrotated.x.isFinite, unrotated.y.isFinite, relativeZoom.isFinite,
              relativeZoom > 0 else { return nil }
        let center = CGPoint(x: min(max(unrotated.x, crop.minX), crop.maxX),
                             y: min(max(unrotated.y, crop.minY), crop.maxY))
        return NavigationViewport(pageIndex: renderedPageIndex, center: center,
                                  relativeZoom: relativeZoom)
    }

    private func publishViewport() {
        viewportStore?.current = captureViewport()
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("--reader-tape-gates") {
            scroll.accessibilityValue = viewportStore?.current.map { String(describing: $0.relativeZoom) }
        } else if ProcessInfo.processInfo.arguments.contains("--reader-source-fixture") {
            scroll.accessibilityValue = viewportStore?.current.map {
                "\($0.pageIndex) \($0.relativeZoom) \($0.center.x) \($0.center.y) \(findHighlight.normalizedRects.count)"
            }
        }
        #endif
    }

    private func pagePoint(_ point: CGPoint) -> CGPoint {
        let transformed = point.applying(renderedPage?.transform(for: .cropBox) ?? .identity)
        return CGPoint(x: transformed.x, y: pageSize.height - transformed.y)
    }

    private func pageRect(_ rect: CGRect) -> CGRect {
        let transformed = rect.applying(renderedPage?.transform(for: .cropBox) ?? .identity).standardized
        return CGRect(x: transformed.minX, y: pageSize.height - transformed.maxY,
                      width: transformed.width, height: transformed.height)
            .intersection(CGRect(origin: .zero, size: pageSize))
    }

    private func setClampedOffset(_ requested: CGPoint) {
        // Content coordinates are absolute. Adding the old contentOffset to a
        // converted page point would jump past the target after panning.
        scroll.setContentOffset(CGPoint(
            x: min(max(0, requested.x), max(0, scroll.contentSize.width - bounds.width)),
            y: min(max(0, requested.y), max(0, scroll.contentSize.height - bounds.height))),
            animated: false)
    }

    private func position(_ point: CGPoint, horizontalAt x: CGFloat?, verticalAt y: CGFloat?) {
        let desired = CGPoint(
            x: x.map { surface.frame.minX + point.x * scroll.zoomScale - $0 } ?? scroll.contentOffset.x,
            y: y.map { surface.frame.minY + point.y * scroll.zoomScale - $0 } ?? scroll.contentOffset.y)
        setClampedOffset(desired)
    }

    private func zoomTo(_ value: CGFloat) {
        guard value.isFinite && value > 0 else { return }
        scroll.zoomScale = min(scroll.maximumZoomScale, max(scroll.minimumZoomScale, value))
        centerSurface()
    }

    private func alignLine(from a: CGPoint, to b: CGPoint, fit: Bool = true) {
        if abs(a.x - b.x) < abs(a.y - b.y) {
            // A quarter turn made the PDF's horizontal line vertical.
            if fit { zoomTo((bounds.height - 32) / max(1, abs(a.y - b.y))) }
            position(a, horizontalAt: 16, verticalAt: nil)
        } else {
            if fit { zoomTo((bounds.width - 32) / max(1, abs(a.x - b.x))) }
            position(a, horizontalAt: nil, verticalAt: 16)
        }
    }

    private func land(on anchor: NavigationAnchor) {
        guard let crop = renderedPage?.bounds(for: .cropBox) else { return }
        switch anchor {
        case .page:
            zoomTo(bounds.width / pageSize.width)
            #if DEBUG
            if ProcessInfo.processInfo.arguments.contains("--reader-source-fixture"),
               ProcessInfo.processInfo.arguments.contains("--reader-source-double") {
                zoomTo(2 * bounds.width / pageSize.width)
                position(pagePoint(CGPoint(x: crop.midX, y: crop.midY)),
                         horizontalAt: bounds.midX, verticalAt: bounds.midY)
                return
            }
            #endif
            setClampedOffset(.zero)
        case .fitRect(let raw):
            let rect = pageRect(raw)
            guard !rect.isNull && !rect.isEmpty else {
                setClampedOffset(.zero)
                return
            }
            zoomTo(min((bounds.width - 48) / rect.width, (bounds.height - 48) / rect.height))
            position(CGPoint(x: rect.midX, y: rect.midY),
                     horizontalAt: bounds.midX, verticalAt: bounds.midY)
        case .xyz(let left, let top):
            if let left, let top {
                position(pagePoint(CGPoint(x: left, y: top)), horizontalAt: 16, verticalAt: 16)
            } else if let left {
                alignLine(from: pagePoint(CGPoint(x: left, y: crop.minY)),
                          to: pagePoint(CGPoint(x: left, y: crop.maxY)), fit: false)
            } else if let top {
                alignLine(from: pagePoint(CGPoint(x: crop.minX, y: top)),
                          to: pagePoint(CGPoint(x: crop.maxX, y: top)), fit: false)
            }
        case .fitHorizontal(let top):
            alignLine(from: pagePoint(CGPoint(x: crop.minX, y: top)),
                      to: pagePoint(CGPoint(x: crop.maxX, y: top)))
        case .fitVertical(let left):
            alignLine(from: pagePoint(CGPoint(x: left, y: crop.minY)),
                      to: pagePoint(CGPoint(x: left, y: crop.maxY)))
        case .viewport(let center, let relativeZoom):
            zoomTo(bounds.width / pageSize.width * relativeZoom)
            position(pagePoint(center), horizontalAt: bounds.midX, verticalAt: bounds.midY)
        }
    }

    private func land(onFindRect normalized: OfflineFindRect) {
        guard normalized.x.isFinite, normalized.y.isFinite,
              normalized.width.isFinite, normalized.height.isFinite,
              normalized.width > 0, normalized.height > 0 else { return }
        let rect = CGRect(x: normalized.x * pageSize.width,
                          y: normalized.y * pageSize.height,
                          width: normalized.width * pageSize.width,
                          height: normalized.height * pageSize.height)
            .intersection(CGRect(origin: .zero, size: pageSize))
        guard !rect.isNull, !rect.isEmpty else { return }
        let fitWidth = bounds.width / pageSize.width
        zoomTo(min((bounds.width - 48) / rect.width,
                   (bounds.height - 48) / rect.height,
                   fitWidth * 1.8))
        position(CGPoint(x: rect.midX, y: rect.midY),
                 horizontalAt: bounds.midX, verticalAt: bounds.midY)
    }

    func viewForZooming(in scrollView: UIScrollView) -> UIView? { surface }

    func scrollViewDidZoom(_ scrollView: UIScrollView) {
        centerSurface()
        linkLayer.zoomScale = scrollView.zoomScale
        linkLayer.setNeedsDisplay()
        publishViewport()
    }

    func scrollViewDidScroll(_ scrollView: UIScrollView) { publishViewport() }

    private func centerSurface() {
        let insetX = max(0, (scroll.bounds.width - scroll.contentSize.width) / 2)
        let insetY = max(0, (scroll.bounds.height - scroll.contentSize.height) / 2)
        surface.frame.origin = CGPoint(x: insetX, y: insetY)
    }
}
