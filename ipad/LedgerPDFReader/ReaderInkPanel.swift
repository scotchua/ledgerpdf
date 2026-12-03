import PDFKit
import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// A dedicated fitted page surface. The only touch action here is drawing;
/// the ordinary reader retains pinch/pan outside this sheet.
private struct InkDrawingSurface: UIViewRepresentable {
    let pageImage: UIImage
    let crop: CGRect
    let transform: CGAffineTransform
    let visualSize: CGSize
    let strokes: [[CGPoint]]
    let enabled: Bool
    let onStroke: ([CGPoint]) -> Void
    let onIssue: (String) -> Void

    func makeUIView(context: Context) -> InkDrawingView {
        InkDrawingView()
    }

    func updateUIView(_ view: InkDrawingView, context: Context) {
        view.configure(image: pageImage, crop: crop, transform: transform,
                       visualSize: visualSize, strokes: strokes, enabled: enabled,
                       onStroke: onStroke, onIssue: onIssue)
    }
}

/// Claims a stroke on first contact so the surrounding ScrollView cannot
/// turn a drawing drag into a sheet scroll. A second contact cancels the whole
/// sequence; the recognizer resets only after every touch is lifted.
private final class InkStrokeGesture: UIGestureRecognizer {
    weak var drawingView: InkDrawingView?
    private var firstTouch: UITouch?
    private var blocked = false

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
        let down = event.allTouches?.filter { $0.phase != .ended && $0.phase != .cancelled } ?? []
        guard !blocked, down.count == 1, let touch = touches.first,
              drawingView?.startStroke(touch) == true else {
            blocked = true
            drawingView?.interruptStroke("Use one finger or Apple Pencil to draw. Lift all fingers and try again.")
            state = state == .began || state == .changed ? .cancelled : .failed
            return
        }
        firstTouch = touch
        state = .began
    }

    override func touchesMoved(_ touches: Set<UITouch>, with event: UIEvent) {
        guard !blocked, let touch = firstTouch,
              event.allTouches?.filter({ $0.phase != .ended && $0.phase != .cancelled }).count == 1 else {
            blocked = true
            drawingView?.interruptStroke("The stroke was interrupted. Lift all fingers and draw it again.")
            state = .cancelled
            return
        }
        drawingView?.moveStroke(touch, event: event)
        state = .changed
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent) {
        if !blocked, let touch = firstTouch {
            drawingView?.finishStroke(touch)
            state = .ended
        }
    }

    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent) {
        drawingView?.interruptStroke("The stroke was interrupted. Lift all fingers and draw it again.")
        state = .cancelled
    }

    override func reset() {
        super.reset()
        firstTouch = nil
        blocked = false
    }
}

private final class InkDrawingView: UIView {
    private let image = UIImageView()
    private let ink = CAShapeLayer()
    private var crop = CGRect.zero
    private var pageTransform = CGAffineTransform.identity
    private var visualSize = CGSize(width: 1, height: 1)
    private var committed: [[CGPoint]] = []
    private var active: [CGPoint] = []
    private var activeSize = CGSize.zero
    private var rejected = false
    private var enabledForDrawing = false
    private var onStroke: (([CGPoint]) -> Void)?
    private var onIssue: ((String) -> Void)?
    private let strokeGesture = InkStrokeGesture()

    override init(frame: CGRect) {
        super.init(frame: frame)
        isMultipleTouchEnabled = true
        isExclusiveTouch = true
        backgroundColor = .white
        layer.borderColor = UIColor.secondaryLabel.cgColor
        layer.borderWidth = 1
        image.contentMode = .scaleToFill
        image.isUserInteractionEnabled = false
        addSubview(image)
        ink.fillColor = nil
        ink.strokeColor = UIColor(red: 0.12, green: 0.35, blue: 0.95, alpha: 1).cgColor
        ink.lineWidth = 2
        ink.lineCap = .round
        ink.lineJoin = .round
        layer.addSublayer(ink)
        strokeGesture.drawingView = self
        strokeGesture.cancelsTouchesInView = true
        addGestureRecognizer(strokeGesture)
        isAccessibilityElement = true
        accessibilityTraits.insert(.allowsDirectInteraction)
        accessibilityIdentifier = "reader.ink.surface"
        accessibilityLabel = "PDF drawing page. One finger or Apple Pencil draws a blue line."
    }

    required init?(coder: NSCoder) { fatalError("InkDrawingView is created in code") }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        // The sheet scrolls its controls, but a drag begun on the page is ink.
        // Do not let an ancestor scroll view cancel this view's touch sequence.
        var ancestor = superview
        while let view = ancestor {
            if let scroll = view as? UIScrollView {
                scroll.delaysContentTouches = false
                scroll.canCancelContentTouches = false
                scroll.panGestureRecognizer.require(toFail: strokeGesture)
            }
            ancestor = view.superview
        }
    }

    func configure(image: UIImage, crop: CGRect, transform: CGAffineTransform,
                   visualSize: CGSize, strokes: [[CGPoint]], enabled: Bool,
                   onStroke: @escaping ([CGPoint]) -> Void,
                   onIssue: @escaping (String) -> Void) {
        self.image.image = image
        self.crop = crop
        pageTransform = transform
        self.visualSize = visualSize
        committed = strokes
        enabledForDrawing = enabled
        self.onStroke = onStroke
        self.onIssue = onIssue
        redraw()
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        image.frame = bounds
        ink.frame = bounds
        if !active.isEmpty && bounds.size != activeSize {
            reject("The page size changed during this stroke. Draw that stroke again.")
        }
        redraw()
    }

    private func visual(_ source: CGPoint) -> CGPoint {
        let point = source.applying(pageTransform)
        return CGPoint(x: point.x / visualSize.width * bounds.width,
                       y: (visualSize.height - point.y) / visualSize.height * bounds.height)
    }

    private func source(_ touch: UITouch) -> CGPoint? {
        guard bounds.width > 0, bounds.height > 0,
              visualSize.width > 0, visualSize.height > 0 else { return nil }
        let point = touch.location(in: self)
        guard bounds.contains(point) else { return nil }
        let visualPoint = CGPoint(x: point.x / bounds.width * visualSize.width,
                                  y: visualSize.height - point.y / bounds.height * visualSize.height)
        let original = visualPoint.applying(pageTransform.inverted())
        // The writer uses 2pt round ink. Keep its full footprint inside crop.
        let safe = crop.insetBy(dx: 1.1, dy: 1.1)
        guard original.x.isFinite, original.y.isFinite, safe.contains(original) else { return nil }
        return original
    }

    private func append(_ touch: UITouch) {
        guard !rejected else { return }
        guard bounds.size == activeSize, let rawPoint = source(touch) else {
            reject("The stroke left the printable page. Draw it again inside the border.")
            return
        }
        // The writer serializes three decimal places. Only a second sample at
        // the identical serialized point is redundant; all distinct points
        // are retained, or the whole stroke is refused at its explicit cap.
        let point = CGPoint(x: (rawPoint.x * 1_000).rounded() / 1_000,
                            y: (rawPoint.y * 1_000).rounded() / 1_000)
        if active.last == point { return }
        guard active.count < PDFInkCopy.maximumPointsPerStroke else {
            reject("This stroke has too many points. Draw shorter strokes.")
            return
        }
        active.append(point)
        redraw()
    }

    private func reject(_ message: String) {
        guard !rejected else { return }
        rejected = true
        active.removeAll()
        redraw()
        onIssue?(message)
        UIAccessibility.post(notification: .announcement, argument: message)
    }

    private func redraw() {
        let path = UIBezierPath()
        for stroke in committed + (active.isEmpty ? [] : [active]) where !stroke.isEmpty {
            path.move(to: visual(stroke[0]))
            for point in stroke.dropFirst() { path.addLine(to: visual(point)) }
        }
        ink.path = path.cgPath
        ink.lineWidth = max(1, 2 * bounds.width / max(visualSize.width, 1))
        accessibilityValue = "\(committed.count) saved draft strokes, \(active.count) points in current stroke"
    }

    fileprivate func startStroke(_ touch: UITouch) -> Bool {
        guard enabledForDrawing else { return false }
        active.removeAll()
        rejected = false
        activeSize = bounds.size
        append(touch)
        return !rejected
    }

    fileprivate func moveStroke(_ touch: UITouch, event: UIEvent) {
        guard enabledForDrawing else { return }
        for sample in event.coalescedTouches(for: touch) ?? [touch] { append(sample) }
    }

    fileprivate func finishStroke(_ touch: UITouch) {
        guard enabledForDrawing else { return }
        append(touch)
        defer { active.removeAll(); rejected = false; redraw() }
        guard !rejected else { return }
        guard active.count >= 2 else {
            onIssue?("Draw a line with at least two distinct points.")
            return
        }
        let length = zip(active, active.dropFirst()).reduce(CGFloat.zero) {
            $0 + hypot($1.0.x - $1.1.x, $1.0.y - $1.1.y)
        }
        guard length >= 2 else {
            onIssue?("Draw a line at least 2 PDF points long.")
            return
        }
        onStroke?(active)
    }

    fileprivate func interruptStroke(_ message: String) {
        reject(message)
        active.removeAll()
        rejected = false
    }
}

struct ReaderInkPanel: View {
    let document: LocalPDF
    let pageIndex: Int
    let testDestination: URL?
    let onClose: () -> Void
    let onSaved: (NotePublishedCopy) -> Void

    @State private var originalImage: UIImage?
    @State private var strokes: [[CGPoint]] = []
    @State private var filename = "Ink copy.pdf"
    @State private var eligible = false
    @State private var checking = true
    @State private var previewing = false
    @State private var saving = false
    @State private var choosingFolder = false
    @State private var preview: PDFInkCopyResult?
    @State private var previewImage: UIImage?
    @State private var previewVersion: Int?
    @State private var revision = 0
    @State private var closed = false
    @State private var error: String?
    @State private var feedback: String?

    private var page: PDFPage? { document.document.page(at: pageIndex) }
    private var crop: CGRect { page?.bounds(for: .cropBox) ?? .zero }
    private var originalLabel: String {
        guard let label = document.page(at: pageIndex)?.label else { return "(unavailable)" }
        return label.isEmpty ? "(blank)" : label
    }
    private var visualSize: CGSize {
        let box = crop
        let rotated = ((page?.rotation ?? 0) % 180) != 0
        return CGSize(width: rotated ? box.height : box.width,
                      height: rotated ? box.width : box.height)
    }
    private var hasCurrentPreview: Bool {
        preview != nil && previewImage != nil && previewVersion == revision
    }
    private var pointCount: Int { strokes.reduce(0) { $0 + $1.count } }

    private func changed() {
        revision += 1
        preview = nil
        previewImage = nil
        previewVersion = nil
        error = nil
    }

    private func add(_ stroke: [CGPoint]) {
        guard eligible, !saving, !closed else { return }
        guard strokes.count < PDFInkCopy.maximumStrokes,
              pointCount + stroke.count <= PDFInkCopy.maximumTotalPoints else {
            feedback = "Ink limit reached. Undo or clear a stroke before drawing more."
            return
        }
        changed()
        strokes.append(stroke)
        feedback = "\(strokes.count) of \(PDFInkCopy.maximumStrokes) strokes drawn."
    }

    private func undo() {
        guard !strokes.isEmpty, !saving else { return }
        changed()
        strokes.removeLast()
        feedback = "Last stroke removed."
    }

    private func clear() {
        guard !strokes.isEmpty, !saving else { return }
        changed()
        strokes.removeAll()
        feedback = "All draft strokes cleared."
    }

    private func addCenteredStroke() {
        let safe = crop.insetBy(dx: 1.1, dy: 1.1)
        let halfLength = min(20, safe.width / 2 - 0.1)
        guard eligible, safe.height > 0, halfLength > 1 else {
            feedback = "This page is too narrow for a centered 2-point ink mark."
            UIAccessibility.post(notification: .announcement, argument: feedback)
            return
        }
        let midpoint = CGPoint(x: crop.midX, y: crop.midY)
        add([CGPoint(x: midpoint.x - halfLength, y: midpoint.y),
             CGPoint(x: midpoint.x + halfLength, y: midpoint.y)])
    }

    private func makePreview() async {
        guard eligible, !strokes.isEmpty, !previewing, !saving, !closed else { return }
        let requestedRevision = revision
        let requested = strokes
        previewing = true
        error = nil
        defer { previewing = false }
        do {
            let result = try await document.prepareInk(pageIndex: pageIndex, strokes: requested)
            guard requestedRevision == revision, !closed, !Task.isCancelled else { return }
            guard result.sourceSHA256 == document.sourceSHA256,
                  result.pageIndex == pageIndex,
                  let reopened = PDFDocument(data: result.data),
                  reopened.pageCount == document.pageCount,
                  let shown = reopened.page(at: pageIndex) else {
                throw PDFNoteCopyError.unsupported("The new PDF preview could not be reopened safely.")
            }
            let picture = shown.thumbnail(of: CGSize(width: visualSize.width * 2,
                                                     height: visualSize.height * 2), for: .cropBox)
            preview = result
            previewImage = picture
            previewVersion = requestedRevision
            feedback = "Actual new PDF preview is ready. Review the blue ink before saving."
        } catch {
            if requestedRevision == revision && !closed { self.error = error.localizedDescription }
        }
    }

    private func save(to folder: URL) async {
        guard hasCurrentPreview, let prepared = preview, !saving, !closed else { return }
        let requestedRevision = revision
        saving = true
        error = nil
        defer { saving = false }
        do {
            let result = try await document.publishInk(prepared, to: folder, filename: filename)
            guard requestedRevision == revision, !closed else { return }
            onSaved(result)
        } catch {
            if requestedRevision == revision && !closed { self.error = error.localizedDescription }
        }
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                HStack {
                    Button {
                        if !saving {
                            closed = true
                            changed()
                            onClose()
                        }
                    } label: {
                        Text("Cancel").frame(minWidth: 44, minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    .disabled(saving)
                    .keyboardShortcut(.escape, modifiers: [])
                    .accessibilityIdentifier("reader.ink.cancel")
                    Spacer()
                    Text("Draw on a copy")
                        .font(.headline)
                        .accessibilityIdentifier("reader.ink.panel")
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 4)
                Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Text("Physical page \(pageIndex + 1) · Original label: \(originalLabel)")
                        .font(.subheadline)
                        .accessibilityIdentifier("reader.ink.page")
                    Text("Drawing mode: one finger or Apple Pencil draws. A second finger does not pan or zoom this fitted page. Close this sheet to use the reader’s zoom.")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    if let originalImage, let page, visualSize.width > 0, visualSize.height > 0 {
                        GeometryReader { geometry in
                            let scale = min((geometry.size.width - 4) / visualSize.width,
                                            460 / visualSize.height)
                            InkDrawingSurface(pageImage: originalImage, crop: crop,
                                              transform: page.transform(for: .cropBox),
                                              visualSize: visualSize, strokes: strokes,
                                              enabled: eligible && !saving,
                                              onStroke: add, onIssue: { feedback = $0 })
                                .frame(width: visualSize.width * scale,
                                       height: visualSize.height * scale)
                                .frame(maxWidth: .infinity)
                        }
                        .frame(height: min(460, visualSize.height * min(700 / visualSize.width,
                                                                       460 / visualSize.height)))
                    } else if checking {
                        ProgressView("Checking saved PDF…")
                    } else {
                        Text("This page cannot be shown for drawing.")
                    }
                    HStack {
                        Button(action: undo) {
                            Text("Undo last stroke").frame(minHeight: 44).contentShape(Rectangle())
                        }
                            .disabled(strokes.isEmpty || saving)
                            .accessibilityIdentifier("reader.ink.undo")
                        Button(action: clear) {
                            Text("Clear draft").frame(minHeight: 44).contentShape(Rectangle())
                        }
                            .disabled(strokes.isEmpty || saving)
                            .accessibilityIdentifier("reader.ink.clear")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    Button(action: addCenteredStroke) {
                        Text("Add a short mark at page center")
                            .frame(minHeight: 44).contentShape(Rectangle())
                    }
                        .buttonStyle(.bordered)
                        .controlSize(.large)
                        .disabled(!eligible || saving)
                        .accessibilityIdentifier("reader.ink.centerStroke")
                    Text("\(strokes.count) of \(PDFInkCopy.maximumStrokes) strokes · \(pointCount) of \(PDFInkCopy.maximumTotalPoints) points")
                        .font(.caption.monospacedDigit())
                        .accessibilityIdentifier("reader.ink.count")
                    if let feedback {
                        Text(feedback).font(.footnote).foregroundStyle(.secondary)
                            .accessibilityIdentifier("reader.ink.feedback")
                    }
                    Button {
                        Task { await makePreview() }
                    } label: {
                        Text("Preview ink copy")
                            .frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    .disabled(!eligible || strokes.isEmpty || previewing || saving)
                    .accessibilityIdentifier("reader.ink.preview")
                    if hasCurrentPreview, let previewImage {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("Actual new PDF preview").font(.headline)
                            Image(uiImage: previewImage)
                                .resizable().scaledToFit()
                                .frame(maxWidth: .infinity, maxHeight: 420)
                                .accessibilityLabel("Reopened PDF page with blue ink")
                                .accessibilityIdentifier("reader.ink.previewImage")
                        }
                    }
                    TextField("New PDF filename", text: $filename)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .textFieldStyle(.roundedBorder)
                        .disabled(saving)
                        .accessibilityIdentifier("reader.ink.filename")
                    Button {
                        #if DEBUG
                        if let testDestination { Task { await save(to: testDestination) } }
                        else { choosingFolder = true }
                        #else
                        choosingFolder = true
                        #endif
                    } label: {
                        Text("Save ink copy…")
                            .frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(!hasCurrentPreview || filename.isEmpty || saving)
                    .accessibilityIdentifier("reader.ink.save")
                    Text("Saving creates a separate PDF. The source and open reader stay unchanged; this is a drawing, not a signature or redaction.")
                        .font(.footnote).foregroundStyle(.secondary)
                    if previewing || saving { ProgressView(previewing ? "Preparing true PDF preview…" : "Saving separate copy…") }
                    if let error {
                        Text(error).foregroundStyle(.red)
                            .accessibilityIdentifier("reader.ink.error")
                    }
                }
                .padding(20)
                .frame(maxWidth: 720)
                .frame(maxWidth: .infinity)
            }
            .accessibilityIdentifier("reader.ink.scroll")
            }
            .navigationTitle("Draw on a copy")
            .navigationBarTitleDisplayMode(.inline)
            .fileImporter(isPresented: $choosingFolder, allowedContentTypes: [.folder]) { result in
                switch result {
                case .success(let url): Task { await save(to: url) }
                case .failure(let failure):
                    if (failure as? CocoaError)?.code != .userCancelled {
                        error = "The destination folder could not be opened."
                    }
                }
            }
            .task {
                guard let page else { error = "This physical PDF page is unavailable."; checking = false; return }
                let size = visualSize
                originalImage = page.thumbnail(of: CGSize(width: size.width * 2,
                                                            height: size.height * 2), for: .cropBox)
                do {
                    try await document.checkNoteEligibility()
                    guard !closed else { return }
                    eligible = true
                } catch {
                    if !closed { self.error = error.localizedDescription }
                }
                if !closed { checking = false }
            }
            .onDisappear { closed = true; revision += 1 }
        }
    }
}
