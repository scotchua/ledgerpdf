import PDFKit
import SwiftUI
import UIKit
import UniformTypeIdentifiers

private struct HighlightRequest: Identifiable {
    let match: OfflineFindMatch
    var id: String { match.id }
}

private struct PageLinksRequest: Identifiable {
    let id = UUID()
    let document: LocalPDF
    let pageIndex: Int
}

/// The reader opens a local PDF into LocalPDF's immutable snapshot. Navigation
/// changes only in-memory state; the picked file is never modified.
struct ReaderView: View {
    #if DEBUG
    private let initialDocument: URL?
    @State private var testWidth: CGFloat?
    private var matrix: Bool { ProcessInfo.processInfo.arguments.contains("--reader-matrix") }
    @State private var heldSearch: (() -> Void)?
    private var testingTape: Bool { ProcessInfo.processInfo.arguments.contains("--reader-tape-gates") }

    @ViewBuilder private var gateControls: some View {
        if matrix {
            HStack(spacing: 2) {
                ForEach([375, 520, 834, 899, 900, 1210], id: \.self) { width in
                    Button(String(width)) { testWidth = CGFloat(width) }
                        .frame(width: 44, height: 44).accessibilityIdentifier("matrix.\(width)")
                }
                Button("Seed") {
                    guard !drafts.presented, !drafts.busy else { return }
                    var seed = CalculatorTape()
                    seed.begin(.stated)
                    seed.input = "250.00"
                    seed.submit()
                    seed.input = "125.50"
                    seed.submit()
                    tape = seed
                    showingTape = true
                    showReaderTools = false
                }.accessibilityIdentifier("matrix.seed")
            }
            .font(.caption).dynamicTypeSize(.large)
        } else if testingTape, let folder = initialDocument?.deletingLastPathComponent() {
            HStack {
                if ProcessInfo.processInfo.arguments.contains("--reader-window-gates") {
                    ReaderWindowProbe().frame(width: 84, height: 44)
                    Button("First") { open(folder.appendingPathComponent("Statement.pdf")) }
                        .accessibilityIdentifier("gate.first")
                }
                Button("Swap") { open(folder.appendingPathComponent("Second/Statement.pdf")) }
                    .accessibilityIdentifier("gate.replace")
                Button("Fail") { open(folder.appendingPathComponent("Missing.pdf")) }
                    .accessibilityIdentifier("gate.failed")
                if ProcessInfo.processInfo.arguments.contains("--reader-intake-gates") {
                    ForEach(["Locked", "Oversize", "Action"], id: \.self) { name in
                        Button(name) { open(folder.appendingPathComponent(name + ".pdf")) }
                            .accessibilityIdentifier("gate." + name)
                    }
                }
                Button("520") { testWidth = 520 }.accessibilityIdentifier("gate.narrow")
                Button("899") { testWidth = 899 }.accessibilityIdentifier("gate.899")
                Button("900") { testWidth = 900 }.accessibilityIdentifier("gate.900")
                Button("Full") { testWidth = nil }.accessibilityIdentifier("gate.wide")
            }.buttonStyle(.bordered).frame(height: 60)
        }
    }
    private let noteTestSourceChangeOnSave: Bool
    #endif
    private let noteTestDestination: URL?
    @State private var pdf: LocalPDF?
    @State private var tape = CalculatorTape()
    @State private var binder: ReviewBinder?
    @State private var showingBinder = false
    @AccessibilityFocusState private var binderButtonFocused: Bool
    @StateObject private var drafts = ReaderDrafts()
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.dynamicTypeSize) private var textSize
    @Environment(\.displayScale) private var displayScale
    @State private var readerWidth: CGFloat = 0
    @State private var showingTape = false
    @State private var showReaderTools = false
    @State private var drawerShare = 0.55
    @GestureState private var dragOffset: CGFloat = 0
    private struct Replacement {
        let document: LocalPDF
        let name: String
        let request: Int
    }
    @State private var pendingReplacement: Replacement?
    @State private var confirmReplacement = false
    @State private var fileName = ""
    @State private var currentPageIndex = 0
    @State private var pageEntry = "1"
    @State private var rulerEnabled = false
    @State private var rulerFraction: CGFloat = 0.5
    @State private var showingLabels = false
    @State private var showingComments = false
    @State private var pageLinksRequest: PageLinksRequest?
    @State private var pageLinksFocusDocument: LocalPDF?
    @State private var pageLinksFocusTarget: NavigationTarget?
    @State private var pageLinksRefusal: String?
    @AccessibilityFocusState private var pageLinksButtonFocused: Bool
    @State private var showingFooting = false
    @State private var footingFocusTarget: NavigationTarget?
    @State private var footingFocusDocument: LocalPDF?
    @AccessibilityFocusState private var footingButtonFocused: Bool
    @State private var showingInk = false
    @State private var selectedComment: ReaderPDFComment?
    @State private var commentFocusRevision: String?
    @State private var commentFocusTarget: NavigationTarget?
    @AccessibilityFocusState private var commentsButtonFocused: Bool
    @AccessibilityFocusState private var labelsButtonFocused: Bool
    @State private var navigationToken = 0
    @State private var targetAnchor: NavigationAnchor = .page
    @State private var viewportStore = PageViewportStore()
    @State private var showingImporter = false
    @State private var opening = false
    @State private var openSequence = 0
    @State private var didOpenInitial = false
    @State private var message: String?
    @State private var showingFind = false
    @State private var findQuery = ""
    @State private var findReport: OfflineFindReport?
    @State private var findWorker: OfflinePDFSearchWorker?
    @State private var findCancellation: OfflineFindCancellation?
    @State private var findRequest = 0
    @State private var findSearching = false
    @State private var findError: String?
    @State private var selectedFindID: String?
    @State private var findLandingRect: OfflineFindRect?
    @State private var sourceToConfirm: TapeSource?
    @State private var sourceConfirmationProblem: String?
    @State private var tapeSourceMatch: OfflineFindMatch?
    @State private var tapeJumpProblem: String?
    @State private var highlightRequest: HighlightRequest?
    @State private var showingOutline = false
    @State private var outlineSheet = false
    @State private var outlineLandscape = false
    @State private var outlineReport: OfflineOutlineReport?
    @State private var outlineWorker: OfflinePDFOutlineWorker?
    @State private var outlineRequest = 0
    @State private var outlineLoading = false
    @State private var outlineError: String?
    @State private var collapsedOutlineIDs: Set<String> = []
    @State private var outlineSheetHandoff = false
    @State private var outlineFocusRequest = 0
    @State private var noteArmed = false
    @State private var noteChecking = false
    @State private var showingNoteDraft = false
    @State private var notePageIndex: Int?
    @State private var notePoint: CGPoint?
    @State private var noteText = ""
    @State private var noteFilename = "Note copy.pdf"
    @State private var notePrepared: PDFNoteCopyResult?
    @State private var notePreviewImage: UIImage?
    @State private var noteBusy = false
    @State private var noteError: String?
    @State private var noteGeneration = 0
    @FocusState private var pageEntryFocused: Bool
    @AccessibilityFocusState private var outlineButtonFocused: Bool
    @AccessibilityFocusState private var positionAccessibilityFocused: Bool
    @AccessibilityFocusState private var draftsButtonFocused: Bool

    #if DEBUG
    init(initialDocument: URL? = nil, noteTestDestination: URL? = nil,
         noteTestSourceChangeOnSave: Bool = false) {
        self.initialDocument = initialDocument
        self.noteTestDestination = noteTestDestination
        self.noteTestSourceChangeOnSave = noteTestSourceChangeOnSave
    }
    #else
    init() { noteTestDestination = nil }
    #endif

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                #if DEBUG
                if !matrix || testingTape { gateControls }
                if let heldSearch {
                    Button("Release earlier search") {
                        self.heldSearch = nil
                        heldSearch()
                    }.accessibilityIdentifier("gate.releaseSearch")
                }
                #endif
                if let pdf {
                    controls(for: pdf)
                        .disabled(presentationBusy)
                    Divider()
                    if let page = pdf.document.page(at: currentPageIndex) {
                        GeometryReader { geometry in
                            Group {
                                if showingOutline && outlineLandscape {
                                    HStack(spacing: 0) {
                                        outlinePanel.frame(width: min(380, geometry.size.width * 0.36))
                                        Divider()
                                        canvas(page: page, in: pdf)
                                    }
                                } else if showingFind && geometry.size.width >= 900 &&
                                    geometry.size.width > geometry.size.height {
                                    HStack(spacing: 0) {
                                        canvas(page: page, in: pdf)
                                        Divider()
                                        findPanel.frame(width: min(380, geometry.size.width * 0.36))
                                    }
                                } else {
                                    VStack(spacing: 0) {
                                        workspace(page, pdf, geometry.size)
                                        if showingFind {
                                            Divider()
                                            findPanel.frame(height: min(330, max(240, geometry.size.height * 0.42)))
                                        }
                                    }
                                }
                            }
                            .onAppear { updateOutlineLayout(geometry.size) }
                            .onChange(of: geometry.size) { _, size in updateOutlineLayout(size) }
                        }
                    } else {
                        ContentUnavailableView("Page unavailable", systemImage: "doc.questionmark")
                    }
                } else {
                    ContentUnavailableView {
                        Label("Read a PDF", systemImage: "doc.text.viewfinder")
                    } description: {
                        Text("Choose a saved PDF on this iPad or in Files.")
                    } actions: {
                        Button("Open PDF", action: choosePDF)
                            .disabled(presentationBusy)
                            .buttonStyle(.borderedProminent)
                            .frame(minHeight: 44)
                            .accessibilityIdentifier("reader.openEmpty")
                    }
                }
                if let message {
                    Text(message)
                        .font(.footnote)
                        .foregroundStyle(.red)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .accessibilityIdentifier("reader.message")
                }
                if opening {
                    ProgressView("Opening PDF…")
                        .padding(8)
                        .accessibilityIdentifier("reader.opening")
                }
            }
            #if DEBUG
            .frame(maxWidth: testWidth)
            .toolbar(testingTape ? .hidden : .automatic, for: .navigationBar)
            #endif
            .navigationTitle("PDF reader")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        guard !presentationBusy, pdf != nil else { return }
                        pageEntryFocused = false
                        showingBinder = true
                    } label: {
                        Label("Binder", systemImage: "books.vertical")
                            .labelStyle(.titleAndIcon)
                            .frame(minHeight: 44)
                    }
                    .disabled(pdf == nil || presentationBusy)
                    .keyboardShortcut("b", modifiers: [.command, .shift])
                    .accessibilityIdentifier("reader.binder")
                    .accessibilityFocused($binderButtonFocused)
                }
                #if DEBUG
                if ProcessInfo.processInfo.arguments.contains("--reader-binder-gates"),
                   ProcessInfo.processInfo.arguments.contains("--reader-tape-fixture"),
                   let folder = initialDocument?.deletingLastPathComponent() {
                    ToolbarItem(placement: .principal) {
                        HStack {
                            Button("Swap") { open(folder.appendingPathComponent("Second/Statement.pdf")) }
                                .accessibilityIdentifier("gate.replace")
                            Button("Fail") { open(folder.appendingPathComponent("Missing.pdf")) }
                                .accessibilityIdentifier("gate.failed")
                        }
                    }
                }
                // Reuse the title area so the width selector does not take
                // a row of working height away from the production layout.
                if matrix && !testingTape {
                    ToolbarItem(placement: .principal) { gateControls }
                }
                #endif
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        openOutline()
                    } label: {
                        Label("Outline", systemImage: "list.bullet.indent")
                            .frame(minWidth: 44, minHeight: 44)
                    }
                    .disabled(pdf == nil || presentationBusy)
                    .keyboardShortcut("b", modifiers: .command)
                    .accessibilityFocused($outlineButtonFocused)
                    .accessibilityIdentifier("reader.outline.open")
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        beginNote()
                    } label: {
                        Label("Add note", systemImage: "note.text.badge.plus")
                            .frame(minWidth: 44, minHeight: 44)
                    }
                    .disabled(pdf == nil || presentationBusy)
                    .accessibilityIdentifier("reader.note.arm")
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button(action: openFind) {
                        Label("Find", systemImage: "magnifyingglass")
                    }
                    .disabled(pdf == nil || presentationBusy)
                    .keyboardShortcut("f", modifiers: .command)
                    .accessibilityIdentifier("reader.find.open")
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button(action: choosePDF) {
                        Label("Open PDF", systemImage: "folder")
                    }
                    .disabled(presentationBusy)
                    .keyboardShortcut("o", modifiers: .command)
                    .accessibilityIdentifier("reader.open")
                }
            }
            .alert(binder == nil ? "Discard this session’s tape?" : "Discard binder and live tape?", isPresented: $confirmReplacement, presenting: pendingReplacement) { candidate in
                Button("Keep current PDF", role: .cancel) {
                    if candidate.request == openSequence { pendingReplacement = nil }
                }
                Button("Discard and open", role: .destructive) {
                    if candidate.request == openSequence {
                        install(candidate.document, name: candidate.name)
                    }
                }
            } message: { candidate in
                if binder != nil {
                    Text("Opening \(candidate.name) will permanently discard this window’s binder, history and live tape. Saved tape drafts do not contain binder work.")
                } else {
                    Text("Open \(candidate.name)? This will remove all tape entries and unsaved input. The original PDF stays unchanged.")
                }
            }
            .fileImporter(isPresented: $showingImporter, allowedContentTypes: [.pdf]) { result in
                switch result {
                case .success(let url):
                    showingImporter = false
                    open(url)
                case .failure(let error):
                    if (error as? CocoaError)?.code != .userCancelled {
                        message = "Could not choose a PDF. Try Open PDF again."
                    }
                }
            }
            .sheet(isPresented: $showingLabels) {
                if let opened = pdf {
                    ReaderPageLabelPanel(document: opened, onSelect: { report, row in
                        guard self.pdf === opened, let viewport = visibleViewport(in: opened),
                              let target = opened.go(toLabel: row, in: report, from: viewport) else {
                            showingLabels = false
                            message = "The page or its reading position changed. Open Page labels again."
                            return
                        }
                        showingLabels = false
                        navigate(target, in: opened)
                        focusPosition(after: target, in: opened)
                    }, onClose: {
                        showingLabels = false
                        labelsButtonFocused = true
                    })
                    .id(opened.sourceSHA256)
                }
            }
            .sheet(isPresented: $showingFooting, onDismiss: {
                defer { footingFocusTarget = nil; footingFocusDocument = nil }
                guard let pdf else { return }
                if let target = footingFocusTarget, pdf === footingFocusDocument,
                   pdf.currentTarget == target {
                    focusPosition(after: target, in: pdf)
                } else {
                    footingButtonFocused = true
                }
            }) {
                if let opened = pdf {
                    ReaderFootingPanel(document: opened, onSelect: { report, row in
                        // A live row is revalidated against the exact opened bytes and
                        // the current viewport; a removed or stale row cannot move us.
                        guard self.pdf === opened, let viewport = visibleViewport(in: opened),
                              let target = opened.go(toFootingException: row, in: report, from: viewport) else {
                            message = "The finding, document or reading position changed. Open Footing exceptions again."
                            showingFooting = false
                            return
                        }
                        footingFocusDocument = opened
                        footingFocusTarget = target
                        showingFooting = false
                        navigate(target, in: opened)
                    }, onClose: {
                        showingFooting = false
                    })
                    .id(opened.sourceSHA256)
                }
            }
            .sheet(isPresented: $showingInk) {
                if let opened = pdf {
                    ReaderInkPanel(document: opened, pageIndex: currentPageIndex,
                                   testDestination: noteTestDestination,
                                   onClose: { showingInk = false }, onSaved: { result in
                        showingInk = false
                        let warning = result.cleanupWarning ? " A private temporary file also remains in the chosen folder." : ""
                        message = "Saved " + result.url.lastPathComponent + "." + warning
                    })
                    .id(opened.sourceSHA256)
                    .interactiveDismissDisabled(true)
                }
            }
            .sheet(isPresented: $showingComments, onDismiss: {
                defer { commentFocusTarget = nil; commentFocusRevision = nil }
                guard let pdf, pdf.sourceSHA256 == commentFocusRevision else { return }
                if let target = commentFocusTarget, pdf.currentTarget == target {
                    focusPosition(after: target, in: pdf)
                } else {
                    commentsButtonFocused = true
                }
            }) {
                if let opened = pdf {
                    ReaderCommentPanel(document: opened, onSelect: { report, row in
                        showingComments = false
                        guard self.pdf === opened, let viewport = visibleViewport(in: opened),
                              let target = opened.go(toComment: row, in: report, from: viewport) else {
                            message = "The document or reading position changed. Open Saved comments again."
                            return
                        }
                        navigate(target, in: opened)
                        selectedComment = row
                        commentFocusTarget = target
                    }, onClose: {
                        showingComments = false
                    })
                    .id(opened.sourceSHA256)
                }
            }
            .sheet(item: $pageLinksRequest, onDismiss: {
                defer {
                    pageLinksFocusDocument = nil
                    pageLinksFocusTarget = nil
                    pageLinksRefusal = nil
                }
                guard let pdf else { return }
                if let target = pageLinksFocusTarget, pdf === pageLinksFocusDocument,
                   pdf.currentTarget == target {
                    focusPosition(after: target, in: pdf)
                } else {
                    pageLinksButtonFocused = true
                }
            }) { request in
                    let opened = request.document
                    let pinnedPage = request.pageIndex
                    ReaderPageLinksPanel(document: opened, pageIndex: pinnedPage,
                                         staleReason: pageLinksRefusal ?? (
                            self.pdf !== opened
                                ? "The opened PDF changed. Close and open Links again."
                                : self.currentPageIndex != pinnedPage || opened.currentPageIndex != pinnedPage
                                    ? "The physical page changed. Close and open Links again."
                                    : nil),
                                         onSelect: { index, row in
                        guard self.pdf === opened, self.currentPageIndex == pinnedPage,
                              opened.currentPageIndex == pinnedPage,
                              let viewport = visibleViewport(in: opened),
                              let target = opened.go(toPageLink: row, in: index, from: viewport) else {
                            pageLinksRefusal = "The link or reading position changed. Close and open Links again."
                            return
                        }
                        pageLinksRequest = nil
                        navigate(target, in: opened)
                        pageLinksFocusDocument = opened
                        pageLinksFocusTarget = target
                    }, onClose: {
                        pageLinksRequest = nil
                    })
                    .id(request.id)
            }
            .sheet(isPresented: $outlineSheet, onDismiss: {
                if outlineSheetHandoff {
                    outlineSheetHandoff = false
                    if showingOutline && !outlineLandscape { outlineSheet = true }
                } else if !outlineLandscape {
                    showingOutline = false
                }
            }) {
                outlinePanel
                    .presentationDetents([.large])
            }
            .sheet(isPresented: $showingNoteDraft, onDismiss: cancelNote) {
                if let notePageIndex, let notePoint, let pdf {
                    ReaderNotePanel(
                        contents: $noteText, filename: $noteFilename,
                        physicalPage: notePageIndex + 1,
                        originalLabel: pdf.page(at: notePageIndex)?.label ?? "",
                        location: notePoint, previewImage: notePreviewImage,
                        hasCurrentPreview: notePrepared != nil && notePreviewImage != nil,
                        working: noteBusy, error: noteError,
                        onPreview: prepareNote, onSave: saveNoteCopy,
                        onCancel: cancelNote,
                        onFolderError: { noteError = "Could not choose a folder in Files. Try Save note copy again." },
                        testDestination: noteTestDestination
                    )
                    .interactiveDismissDisabled(noteBusy)
                }
            }
            .sheet(item: $highlightRequest) { request in
                if let pdf, request.match.sourceSHA256 == pdf.sourceSHA256 {
                    ReaderHighlightPanel(document: pdf, match: request.match,
                        testDestination: noteTestDestination,
                        onCancel: { highlightRequest = nil },
                        onSaved: { result in
                            guard highlightRequest?.id == request.id, self.pdf === pdf else { return }
                            highlightRequest = nil
                            message = result.cleanupWarning
                                ? "Highlighted copy saved as \(result.url.lastPathComponent). A temporary file may remain in the chosen folder."
                                : "Highlighted copy saved as \(result.url.lastPathComponent)."
                        })
                }
            }
            .sheet(isPresented: $showingBinder, onDismiss: { binderButtonFocused = true }) {
                if let pdf {
                    BinderPanel(binder: $binder, pdf: pdf, tape: tape, initialIndex: currentPageIndex) { index in
                        guard self.pdf === pdf, showingBinder else { return }
                        showingBinder = false
                        showingFind = false
                        closeOutline(restoreFocus: false)
                        navigate(pdf.go(toPage: index, from: visibleViewport(in: pdf)), in: pdf)
                    }
                }
            }
            .sheet(isPresented: Binding(get: { drafts.presented }, set: { open in
                if !open { drafts.close() }
            }), onDismiss: {
                draftsButtonFocused = showingTape || !drafts.visibleTickets.isEmpty
            }) {
                if let pdf {
                    DraftPanel(drafts: drafts, hasLiveWork: tapeCanBeSaved,
                               onSave: { updating in
                                   guard self.pdf === pdf, tapeCanBeSaved else { return }
                                   drafts.save(tape, for: pdf, updatingExisting: updating)
                               },
                               onResume: { resumeDraft($0, in: pdf) })
                }
            }
            .onChange(of: scenePhase, initial: true) { _, phase in
                drafts.sceneDidChange(active: phase == .active)
            }
            .onReceive(NotificationCenter.default.publisher(for: UIApplication.protectedDataWillBecomeUnavailableNotification)) { _ in
                drafts.protectedDataChanged(available: false)
            }
            .onReceive(NotificationCenter.default.publisher(for: UIApplication.protectedDataDidBecomeAvailableNotification)) { _ in
                drafts.protectedDataChanged(available: true)
            }
            .onReceive(NotificationCenter.default.publisher(for: .init("LedgerPDFDraftsExpired"))) { _ in
                drafts.refresh()
            }
            .onReceive(NotificationCenter.default.publisher(for: ReaderDrafts.changeNotification)) {
                drafts.changed($0)
            }
            .onChange(of: noteText) { old, new in
                if old != new { invalidatePreparedNote() }
            }
            .onChange(of: findQuery) { old, new in
                if old != new { invalidateFind(clearWorker: false) }
            }
            .onOpenURL { url in
                guard url.isFileURL else {
                    message = "Only local PDF files can be opened."
                    return
                }
                #if DEBUG
                // XCTest can deliver a real file URL during fixture startup.
                // The requested file takes precedence over the test seed.
                didOpenInitial = true
                if pdf == nil && opening && initialDocument != nil {
                    openSequence += 1
                    opening = false
                }
                #endif
                open(url)
            }
            .task {
                #if DEBUG
                guard !didOpenInitial else { return }
                didOpenInitial = true
                if let initialDocument { open(initialDocument) }
                #endif
            }
            .onDisappear {
                // A completed background read cannot replace a view that left.
                openSequence += 1
                pendingReplacement = nil
                confirmReplacement = false
                opening = false
                invalidateFind(clearWorker: true)
                tapeSourceMatch = nil
                tapeJumpProblem = nil
                drafts.reset()
                invalidateOutline()
                cancelNote()
                showingFooting = false
                footingFocusDocument = nil
                footingFocusTarget = nil
                pageLinksRequest = nil
                pageLinksFocusDocument = nil
                pageLinksFocusTarget = nil
                pageLinksRefusal = nil
            }
        }
    }

    private func workspace(_ page: PDFPage, _ pdf: LocalPDF, _ size: CGSize) -> some View {
        let wide = size.width >= 900
        let layout = wide ? AnyLayout(HStackLayout(spacing: 0)) : AnyLayout(VStackLayout(spacing: 0))
        let height = max(1, size.height)
        let requested = min(0.78, max(0.35, drawerShare - dragOffset / height))
        let drawerHeight = min(max(0, height - 70), max(min(350, height * 0.78), height * requested))
        let dockWidth = min(420, size.width * 0.39)
        return layout {
            canvas(page: page, in: pdf)
                .frame(width: showingTape ? size.width - (wide ? dockWidth : 0) : nil,
                       height: showingTape ? height - (wide ? 0 : drawerHeight) : nil)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .clipped()
            if showingTape {
                VStack(spacing: 0) {
                    // The drawer has no travel when the minimum and maximum
                    // heights coincide. Give that space back to the rows.
                    if !wide && height > 420 {
                        Capsule().fill(.secondary).frame(width: 48, height: 5)
                            .frame(maxWidth: .infinity, minHeight: 44).contentShape(Rectangle())
                            .gesture(DragGesture(coordinateSpace: .named("tapeViewport")).updating($dragOffset) { value, state, _ in
                                state = value.translation.height
                            }.onEnded { value in
                                drawerShare = min(0.78, max(0.35, drawerShare - value.translation.height / height))
                            })
                            .accessibilityElement()
                            .accessibilityLabel("Tape height")
                            .accessibilityIdentifier("reader.tape.handle")
                            .accessibilityValue("\(Int(drawerHeight / height * 100)) percent")
                            .accessibilityAdjustableAction { direction in
                                drawerShare = min(0.78, max(0.35, drawerShare + (direction == .increment ? 0.1 : -0.1)))
                            }
                    }
                    TapePanel(tape: tapeBinding(in: pdf), docked: wide, sourceProblem: tapeJumpProblem,
                              draftsPresented: drafts.presented,
                              onEntry: { showReaderTools = false },
                              onSource: { jump(to: $0, in: pdf) }, close: {
                                  leaveTapeSource(in: pdf)
                                  showingTape = false
                              })
                        .disabled(presentationBusy)
                }
                .frame(width: wide ? dockWidth : nil,
                       height: wide ? nil : drawerHeight)
                .background(.regularMaterial)
                .overlay(alignment: .leading) {
                    if wide {
                        Rectangle().fill(Color(uiColor: .separator))
                            .frame(width: 1 / displayScale)
                            .allowsHitTesting(false)
                            .accessibilityHidden(true)
                    }
                }
            }
        }
        .coordinateSpace(name: "tapeViewport")
    }

    private func tapeBinding(in document: LocalPDF) -> Binding<CalculatorTape> {
        Binding(get: { tape }, set: { updated in
            // Ending a UIKit edit may deliver a final value after replacement.
            guard self.pdf === document, !presentationBusy else { return }
            tapeJumpProblem = nil
            tape = updated
            if let highlighted = tapeSourceMatch, updated.statedSource?.matchID != highlighted.id,
               !updated.lines.contains(where: { $0.source?.matchID == highlighted.id }) {
                tapeSourceMatch = nil
            }
        })
    }

    private func canvas(page: PDFPage, in pdf: LocalPDF) -> some View {
        let highlightedMatch = tapeSourceMatch ?? selectedFindMatch
        return PageCanvas(
            besideTape: showingTape,
            page: page,
            pageIndex: currentPageIndex,
            links: pdf.internalLinks(on: currentPageIndex),
            findRects: highlightedMatch?.physicalPageNumber == currentPageIndex + 1
                ? highlightedMatch?.lineRects ?? [] : [],
            findLandingRect: tapeSourceMatch?.lineRects.first ?? findLandingRect,
            selectedComment: selectedComment,
            navigationToken: navigationToken,
            targetAnchor: targetAnchor,
            viewportStore: viewportStore,
            labelForPage: { index in pdf.page(at: index)?.label ?? "" },
            onOpenLink: { link, viewport in
                guard !presentationBusy, self.pdf === pdf else { return }
                navigate(pdf.go(to: link, from: viewport), in: pdf)
            },
            placingNote: noteArmed,
            onPlaceNote: { pageIndex, point in placeNote(pageIndex: pageIndex, point: point) }
        )
        .accessibilityIdentifier("reader.canvas")
        .overlay {
            if rulerEnabled && !rulerSuspended {
                ReaderRulerOverlay(fraction: $rulerFraction)
            }
        }
    }

    private var findPanel: some View {
        ZStack {
            ReaderFindPanel(query: $findQuery, report: findReport,
                        selectedMatchID: selectedFindID, isSearching: findSearching,
                        errorMessage: findError, onSubmit: { startFind($0) },
                        onReturn: { query in
                            if let report = findReport,
                               report.query == query.trimmingCharacters(in: .whitespacesAndNewlines),
                               !report.matches.isEmpty { stepFind(1) }
                            else { startFind(query) }
                        },
                        onCancel: cancelFind, onSelect: selectFindMatch,
                        onPrevious: { stepFind(-1) }, onNext: { stepFind(1) },
                        onHighlight: {
                            guard !presentationBusy, let pdf, let match = selectedFindMatch,
                                  match.sourceSHA256 == pdf.sourceSHA256,
                                  match.physicalPageNumber == currentPageIndex + 1 else { return }
                            highlightRequest = HighlightRequest(match: match)
                        },
                        onTape: previewTapeSource, onClose: closeFind)
                .disabled(presentationBusy)
                .opacity(sourceToConfirm == nil ? 1 : 0)
                .accessibilityHidden(sourceToConfirm != nil)
            if let sourceToConfirm {
                let stated = tape.stated
                TapeSourcePreview(source: sourceToConfirm, replacingStated: stated != nil,
                                  problem: sourceConfirmationProblem,
                                  onConfirm: { confirmTapeSource(sourceToConfirm, asStated: $0, shownStated: stated) },
                                  onCancel: cancelTapeSource)
                    .disabled(readerOperationBusy)
            }
        }
    }

    private var rulerSuspended: Bool {
        noteArmed || noteChecking || showingNoteDraft || showingInk || highlightRequest != nil || opening ||
            sourceToConfirm != nil
    }

    private var outlinePanel: some View {
        ReaderOutlinePanel(report: outlineReport, isLoading: outlineLoading,
                           errorMessage: outlineError, collapsed: $collapsedOutlineIDs,
                           onSelect: selectOutline, onClose: { closeOutline() })
    }

    private func updateOutlineLayout(_ size: CGSize) {
        let landscape = size.width >= 900 && size.width > size.height
        guard landscape != outlineLandscape else { return }
        if showingOutline && landscape && outlineSheet { outlineSheetHandoff = true }
        outlineLandscape = landscape
        if showingOutline { outlineSheet = !landscape }
    }

    private func openOutline() {
        guard let pdf, !presentationBusy else { return }
        cancelNote()
        showingFind = false
        leaveTapeSource(in: pdf)
        showingTape = false
        showingOutline = true
        outlineSheet = !outlineLandscape
        if let outlineWorker, outlineWorker.report.sourceSHA256 == pdf.sourceSHA256 {
            outlineLoading = false
            outlineError = nil
            outlineReport = outlineWorker.report
            return
        }
        outlineRequest += 1
        let request = outlineRequest
        outlineWorker = nil
        outlineReport = nil
        outlineLoading = true
        outlineError = nil
        pdf.makeOfflineOutlineWorker { result in
            DispatchQueue.main.async {
                guard request == outlineRequest, self.pdf === pdf else { return }
                outlineLoading = false
                switch result {
                case .success(let worker):
                    guard worker.report.sourceSHA256 == pdf.sourceSHA256 else {
                        outlineWorker = nil
                        outlineReport = nil
                        outlineError = "The outline no longer matches this PDF. Open it again."
                        return
                    }
                    outlineWorker = worker
                    outlineReport = worker.report
                case .failure:
                    outlineWorker = nil
                    outlineReport = nil
                    outlineError = "This PDF's saved bookmarks could not be read safely."
                }
            }
        }
    }

    private func closeOutline(restoreFocus: Bool = true) {
        if outlineLoading {
            outlineRequest += 1
            outlineLoading = false
            outlineWorker = nil
            outlineReport = nil
        }
        showingOutline = false
        outlineSheet = false
        outlineSheetHandoff = false
        if restoreFocus { focusOutlineButton() }
    }

    private func invalidateOutline() {
        outlineRequest += 1
        outlineFocusRequest += 1
        outlineLoading = false
        outlineWorker = nil
        outlineReport = nil
        outlineError = nil
        collapsedOutlineIDs = []
        closeOutline(restoreFocus: false)
    }

    private func selectOutline(_ row: OfflineOutlineRow) {
        guard let pdf, let report = outlineReport, let worker = outlineWorker,
              report.sourceSHA256 == pdf.sourceSHA256,
              worker.report.sourceSHA256 == report.sourceSHA256,
              report.rows.contains(where: { $0.id == row.id && $0.sourceSHA256 == row.sourceSHA256 }) else {
            outlineError = "This outline entry no longer matches the open PDF. Reopen the outline."
            return
        }
        guard let viewport = visibleViewport(in: pdf) else {
            outlineError = "The current reading position is not ready. Try this entry again."
            return
        }
        guard let target = pdf.go(toOutline: row, from: viewport) else {
            outlineError = "This outline destination is unavailable. Reopen the outline."
            return
        }
        outlineError = nil
        navigate(target, in: pdf)
        if !outlineLandscape { closeOutline(restoreFocus: false) }
        focusPosition(after: target, in: pdf)
    }

    private func focusOutlineButton() {
        outlineFocusRequest += 1
        let request = outlineFocusRequest
        outlineButtonFocused = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
            guard request == outlineFocusRequest, !showingOutline else { return }
            outlineButtonFocused = true
        }
    }

    private func focusPosition(after target: NavigationTarget, in pdf: LocalPDF) {
        outlineFocusRequest += 1
        let request = outlineFocusRequest
        positionAccessibilityFocused = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
            guard request == outlineFocusRequest, self.pdf === pdf,
                  currentPageIndex == target.pageIndex else { return }
            positionAccessibilityFocused = true
            let label = pdf.page(at: target.pageIndex)?.label ?? ""
            let suffix = label.isEmpty ? "" : ", original label \(ReaderPageLabel.display(label))"
            UIAccessibility.post(notification: .announcement,
                                 argument: "Physical page \(target.pageIndex + 1) of \(pdf.pageCount)\(suffix)")
        }
    }

    private var selectedFindMatch: OfflineFindMatch? {
        guard let selectedFindID else { return nil }
        return findReport?.matches.first { $0.id == selectedFindID }
    }

    @ViewBuilder
    private func navigationControls(_ pdf: LocalPDF) -> some View {
        HStack(spacing: 8) {
            if !showingTape || showReaderTools {
                Button("Back", systemImage: "arrow.uturn.backward") { goBack(in: pdf) }
                    .frame(minHeight: 44)
                    .disabled(!pdf.canGoBack)
                    .accessibilityIdentifier("reader.back")
            }

            Button("Previous", systemImage: "chevron.left") {
                navigate(pdf.go(toPage: currentPageIndex - 1,
                                from: visibleViewport(in: pdf)), in: pdf)
            }
            .frame(minHeight: 44)
            .disabled(currentPageIndex == 0)
            .accessibilityIdentifier("reader.previous")

            Button("Next", systemImage: "chevron.right") {
                navigate(pdf.go(toPage: currentPageIndex + 1,
                                from: visibleViewport(in: pdf)), in: pdf)
            }
            .frame(minHeight: 44)
            .disabled(currentPageIndex + 1 >= pdf.pageCount)
            .accessibilityIdentifier("reader.next")

            Spacer(minLength: 4)
            Button {
                guard !presentationBusy else { return }
                pageEntryFocused = false
                cancelNote()
                showingFind = false
                closeOutline(restoreFocus: false)
                showingInk = true
            } label: {
                Label("Draw on a copy", systemImage: "pencil.tip").labelStyle(.iconOnly)
                    .frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("reader.ink.open")
            Button {
                guard !presentationBusy else { return }
                pageEntryFocused = false
                showingFind = false
                closeOutline(restoreFocus: false)
                cancelNote()
                commentFocusRevision = pdf.sourceSHA256
                commentFocusTarget = nil
                showingComments = true
            } label: {
                Label("Saved comments", systemImage: "text.bubble").labelStyle(.iconOnly)
                    .frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .keyboardShortcut("m", modifiers: [.command, .shift])
            .accessibilityFocused($commentsButtonFocused)
            .accessibilityIdentifier("reader.comments.open")
            Button {
                guard !presentationBusy else { return }
                pageEntryFocused = false
                showingFind = false
                closeOutline(restoreFocus: false)
                cancelNote()
                showingLabels = true
            } label: {
                Text("Page labels…").frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .keyboardShortcut("l", modifiers: .command)
            .accessibilityFocused($labelsButtonFocused)
            .accessibilityIdentifier("reader.labels.open")
            TextField("Page", text: $pageEntry)
                .keyboardType(.numbersAndPunctuation)
                .submitLabel(.go)
                .multilineTextAlignment(.center)
                .textFieldStyle(.roundedBorder)
                .frame(width: 64)
                .frame(minHeight: 44)
                .focused($pageEntryFocused)
                .onSubmit { jump(to: pageEntry, in: pdf) }
                .accessibilityLabel("Physical page number")
                .accessibilityIdentifier("reader.pageEntry")
            Button("Go") { jump(to: pageEntry, in: pdf) }
                .frame(minHeight: 44)
                .accessibilityIdentifier("reader.go")
        }
        .buttonStyle(.bordered)
        .controlSize(.large)
        .frame(minHeight: 44)
    }

    private func controls(for pdf: LocalPDF) -> some View {
        VStack(spacing: 8) {
            let narrow = readerWidth < (textSize >= .xxLarge ? 980 : 700)
            let compact = readerWidth < (textSize >= .xxLarge ? 510 : 405)
            let hasDrafts = !drafts.visibleTickets.isEmpty
            let showBack = showingTape && !showReaderTools && pdf.canGoBack &&
                (tape.statedSource != nil || tape.lines.contains(where: { $0.source != nil }))
            let position = Text("Page \(currentPageIndex + 1) of \(pdf.pageCount)")
                    .font(.subheadline.monospacedDigit())
                    .accessibilityFocused($positionAccessibilityFocused)
                    .accessibilityIdentifier("reader.position")
            HStack(spacing: narrow ? 6 : 12) {
                if !narrow {
                    Image(systemName: "doc.text").foregroundStyle(.secondary).accessibilityHidden(true)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(fileName)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .font(narrow ? .subheadline.bold() : .headline)
                        .accessibilityIdentifier("reader.filename")
                    if narrow { position.lineLimit(1).minimumScaleFactor(0.8) }
                }
                Spacer(minLength: 2)
                if showBack {
                    Button {
                        goBack(in: pdf)
                    } label: {
                        Label("Back", systemImage: "arrow.uturn.backward")
                            .labelStyle(.iconOnly)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                            .background(.quaternary, in: RoundedRectangle(cornerRadius: 8))
                    }
                    .buttonStyle(.plain)
                    .accessibilityHint("Return to the previous reading position.")
                    .accessibilityIdentifier("reader.back")
                }
                Button {
                    guard !presentationBusy, self.pdf === pdf else { return }
                    pageEntryFocused = false
                    closeOutline(restoreFocus: false)
                    showingFind = false
                    cancelNote()
                    showReaderTools = false
                    if showingTape { leaveTapeSource(in: pdf) }
                    showingTape.toggle()
                } label: {
                    Group {
                        if compact {
                            Text("Tape").font(.subheadline.bold())
                        } else {
                            Label(narrow ? "Tape" : "Calculator Tape", systemImage: "plus.forwardslash.minus")
                        }
                    }
                        .lineLimit(1).frame(minWidth: 44, minHeight: 34)
                        .accessibilityLabel("Calculator Tape")
                }
                .buttonStyle(.borderedProminent)
                .tint(showingTape ? .teal : .indigo)
                .keyboardShortcut("t", modifiers: [.command, .shift])
                .accessibilityIdentifier("reader.tape")
                if showingTape || hasDrafts {
                    Button {
                        guard !presentationBusy, self.pdf === pdf else { return }
                        pageEntryFocused = false
                        drafts.open()
                    } label: {
                        Group {
                            if compact && (showBack || textSize.isAccessibilitySize) {
                                Image(systemName: hasDrafts ? "tray.full.fill" : "tray")
                            } else if compact {
                                Text("Drafts").font(.subheadline.bold())
                                    .overlay(alignment: .topTrailing) {
                                        if hasDrafts {
                                            Circle().frame(width: 7, height: 7).offset(x: 5, y: -3)
                                                .accessibilityHidden(true)
                                        }
                                    }
                            } else if narrow {
                                Text(hasDrafts ? "Saved Drafts" : "Drafts")
                            } else {
                                Label(drafts.visibleTickets.isEmpty ? "Drafts" : "Drafts available",
                                      systemImage: drafts.visibleTickets.isEmpty ? "tray" : "tray.full.fill")
                            }
                        }
                        .lineLimit(1)
                        .minimumScaleFactor(0.8)
                        .padding(.horizontal, compact ? 0 : 6)
                        .frame(minWidth: 44, minHeight: 44)
                        .fixedSize(horizontal: true, vertical: false)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.accentColor)
                    .keyboardShortcut("d", modifiers: [.command, .shift])
                    .accessibilityLabel("Drafts")
                    .accessibilityValue(drafts.visibleTickets.isEmpty ? "" : "Saved drafts available")
                    .accessibilityIdentifier("tape.drafts")
                    .accessibilityFocused($draftsButtonFocused)
                }
                if showingTape {
                    Button {
                        showReaderTools.toggle()
                    } label: {
                        Image(systemName: showReaderTools ? "chevron.up" : "ellipsis.circle")
                            .frame(width: 44, height: 44)
                    }.accessibilityLabel(showReaderTools ? "Hide reader tools" : "Show reader tools")
                }
                if !narrow { position }
            }
            .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { readerWidth = $0 }
            let collapsed = showingTape && !showReaderTools
            VStack(spacing: 8) {
                ScrollView(.horizontal) {
                    navigationControls(pdf)
                }
                .scrollBounceBehavior(.basedOnSize, axes: .horizontal)
                if let info = pdf.page(at: currentPageIndex) {
                    ScrollView(.horizontal) {
                        HStack(spacing: 12) {
                            Text("Original label: \(ReaderPageLabel.display(info.label))")
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .lineLimit(2)
                                .accessibilityIdentifier("reader.pageLabel")
                            Button {
                                pageEntryFocused = false
                                rulerEnabled.toggle()
                            } label: {
                                Label("Reading ruler", systemImage: "ruler")
                                    .labelStyle(.iconOnly)
                                    .frame(minWidth: 44, minHeight: 44)
                                    .overlay(alignment: .topTrailing) {
                                        if rulerEnabled {
                                            Image(systemName: "checkmark.circle.fill").font(.caption).accessibilityHidden(true)
                                        }
                                    }
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.bordered)
                            .tint(rulerEnabled ? .accentColor : .secondary)
                            .accessibilityLabel("Reading ruler")
                            .accessibilityValue(rulerEnabled ? (rulerSuspended ? "On, paused" : "On") : "Off")
                            .accessibilityAddTraits(rulerEnabled ? .isSelected : [])
                            .disabled(rulerSuspended)
                            .keyboardShortcut("r", modifiers: [.command, .shift])
                            .accessibilityIdentifier("reader.ruler.toggle")
                            Button {
                                guard !presentationBusy else { return }
                                pageEntryFocused = false
                                showingFind = false
                                closeOutline(restoreFocus: false)
                                cancelNote()
                                pageLinksFocusDocument = nil
                                pageLinksFocusTarget = nil
                                pageLinksRefusal = nil
                                pageLinksRequest = PageLinksRequest(document: pdf, pageIndex: currentPageIndex)
                            } label: {
                                Text("Links on this page")
                                    .frame(minHeight: 44)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.large)
                            .keyboardShortcut("k", modifiers: [.command, .shift])
                            .accessibilityFocused($pageLinksButtonFocused)
                            .accessibilityIdentifier("reader.links.open")
                            Button {
                                guard !presentationBusy else { return }
                                pageEntryFocused = false
                                showingFind = false
                                closeOutline(restoreFocus: false)
                                cancelNote()
                                footingFocusDocument = nil
                                footingFocusTarget = nil
                                showingFooting = true
                            } label: {
                                Text("Footing exceptions")
                                    .frame(minHeight: 44)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.large)
                            .keyboardShortcut("e", modifiers: [.command, .shift])
                            .accessibilityFocused($footingButtonFocused)
                            .accessibilityIdentifier("reader.footing.open")
                        }
                        .frame(minWidth: readerWidth)
                    }
                    .scrollBounceBehavior(.basedOnSize, axes: .horizontal)
                }
            }
            .frame(height: collapsed ? 0 : nil)
            .clipped()
            .allowsHitTesting(!collapsed)
            .accessibilityHidden(collapsed)
            if noteArmed {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Tap the page where the note belongs, or place it at the visible center.")
                        .accessibilityIdentifier("reader.note.placementHint")
                    HStack(spacing: 8) {
                        Button("Place at center of visible page") {
                            guard let viewport = visibleViewport(in: pdf) else {
                                message = "Wait for the page to settle, then try Place at center again."
                                return
                            }
                            placeNote(pageIndex: viewport.pageIndex, point: viewport.center)
                        }
                        .accessibilityIdentifier("reader.note.placeVisibleCenter")
                        Spacer(minLength: 4)
                        Button("Cancel note") { cancelNote() }
                            .accessibilityIdentifier("reader.note.cancelPlacement")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    .frame(minHeight: 44)
                }
                .font(.subheadline)
            }
            if noteChecking { ProgressView("Checking this PDF for notes…") }
            if !showingTape, !showingFind, let report = findReport, !report.matches.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text(findPositionText(in: report))
                        .font(.subheadline)
                        .accessibilityIdentifier("reader.find.count")
                    HStack(spacing: 8) {
                        Spacer()
                        closedFindButton(previous: true)
                        closedFindButton(previous: false)
                        Button("Show Find", action: openFind)
                            .accessibilityIdentifier("reader.find.reopen")
                    }
                }
                .buttonStyle(.bordered)
                .controlSize(.large)
                .frame(minHeight: 44)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(.regularMaterial)
    }

    private func jump(to entry: String, in pdf: LocalPDF) {
        guard !presentationBusy, self.pdf === pdf else { return }
        guard let number = Int(entry.trimmingCharacters(in: .whitespacesAndNewlines)),
              (1...pdf.pageCount).contains(number) else {
            pageEntry = String(currentPageIndex + 1)
            message = "Enter a physical page from 1 to \(pdf.pageCount)."
            return
        }
        pageEntryFocused = false
        navigate(pdf.go(toPage: number - 1, from: visibleViewport(in: pdf)), in: pdf)
    }

    private func install(_ opened: LocalPDF, name: String) {
        binder = nil
        showingBinder = false
        showingFooting = false
        footingFocusDocument = nil
        footingFocusTarget = nil
        showingInk = false
        showingLabels = false
        showingComments = false
        selectedComment = nil
        commentFocusRevision = nil
        commentFocusTarget = nil
        pageLinksRequest = nil
        pageLinksFocusTarget = nil
        pageLinksFocusDocument = nil
        pageLinksRefusal = nil
        cancelNote()
        highlightRequest = nil
        pendingReplacement = nil
        showingTape = false
        tapeSourceMatch = nil
        tapeJumpProblem = nil
        tape = CalculatorTape()
        pdf = opened
        drafts.track(session: opened.tapeSessionID, digest: opened.sourceSHA256)
        rulerEnabled = false
        rulerFraction = 0.5
        invalidateFind(clearWorker: true)
        invalidateOutline()
        findQuery = ""
        showingFind = false
        viewportStore.current = nil
        fileName = name
        currentPageIndex = opened.currentPageIndex
        pageEntry = String(opened.currentPageIndex + 1)
        targetAnchor = .page
        navigationToken += 1
        pageEntryFocused = false
        message = nil
    }

    // One presenter per reader window, including hardware-keyboard commands.
    private var presentationBusy: Bool {
        readerOperationBusy || sourceToConfirm != nil
    }

    private var readerOperationBusy: Bool {
        opening || showingImporter || confirmReplacement || pendingReplacement != nil ||
            showingLabels || showingFooting || showingInk || showingComments ||
            pageLinksRequest != nil || outlineSheet || showingNoteDraft ||
            highlightRequest != nil || noteBusy || noteChecking || drafts.presented || drafts.busy || showingBinder
    }

    private var tapeCanBeSaved: Bool { tape.hasWork || tape.editing || tape.problem != nil }

    private func resumeDraft(_ ticket: DraftTicket, in pdf: LocalPDF) {
        guard self.pdf === pdf, drafts.presented else { return }
        if tapeCanBeSaved, drafts.decision != .resume(ticket) {
            drafts.ask(.resume(ticket))
            return
        }
        drafts.resume(ticket, for: pdf) { candidate in
            guard self.pdf === pdf else { return }
            closeOutline(restoreFocus: false)
            if findSearching { cancelFind() }
            showingFind = false
            cancelNote()
            leaveTapeSource(in: pdf)
            tape = candidate
            showingTape = true
            showReaderTools = false
        }
    }

    private func choosePDF() {
        guard !presentationBusy else { return }
        showingImporter = true
    }

    // A sheet can appear while the coordinated snapshot is being read.
    // Never replace its document or present a discard alert behind it.
    private func canReplaceDocument() -> Bool {
        guard !presentationBusy else {
            message = "Finish the current reader task, then open the PDF again."
            return false
        }
        return true
    }

    private func open(_ url: URL) {
        guard canReplaceDocument() else { return }
        guard url.isFileURL else {
            message = "Only local PDF files can be opened."
            return
        }
        pendingReplacement = nil
        confirmReplacement = false
        openSequence += 1
        let request = openSequence
        opening = true
        message = nil
        // LocalPDF performs its coordinated, bounded security-scoped snapshot
        // and PDF decode here. No reading or parsing blocks the main thread.
        DispatchQueue.global(qos: .userInitiated).async {
            let result = Result { try LocalPDF.open(url: url) }
            DispatchQueue.main.async {
                guard request == openSequence else { return }
                opening = false
                switch result {
                case .success(let opened):
                    guard canReplaceDocument() else { return }
                    guard opened.pageCount > 0 else {
                        message = "This PDF has no pages to read."
                        return
                    }
                    if tapeCanBeSaved || binder != nil {
                        pendingReplacement = Replacement(document: opened, name: url.lastPathComponent, request: request)
                        confirmReplacement = true
                    } else {
                        install(opened, name: url.lastPathComponent)
                    }
                case .failure(LocalPDFError.missingFile):
                    message = "This PDF could not be found. Choose it again in Files."
                case .failure(LocalPDFError.encryptedPDF):
                    message = "This PDF is encrypted. Choose an unlocked, unencrypted copy."
                case .failure(LocalPDFError.unsafePDFAction):
                    message = "This PDF contains an unsupported document action and cannot be opened."
                case .failure(LocalPDFError.fileTooLarge):
                    message = "This PDF exceeds the iPad reader’s 128 MiB file limit."
                case .failure:
                    message = "Could not open that PDF for reading. Choose another local PDF."
                }
            }
        }
    }

    private func navigate(_ target: NavigationTarget?, in pdf: LocalPDF) {
        guard self.pdf === pdf, let target, (0..<pdf.pageCount).contains(target.pageIndex) else { return }
        cancelNote()
        selectedComment = nil
        tapeSourceMatch = nil
        tapeJumpProblem = nil
        findLandingRect = nil
        selectedFindID = nil
        currentPageIndex = target.pageIndex
        pageEntry = String(target.pageIndex + 1)
        targetAnchor = target.anchor
        navigationToken += 1
        message = nil
    }

    private func goBack(in pdf: LocalPDF) {
        guard !presentationBusy, self.pdf === pdf else { return }
        navigate(pdf.back(), in: pdf)
    }

    private func visibleViewport(in pdf: LocalPDF) -> NavigationViewport? {
        guard let viewport = viewportStore.current,
              viewport.pageIndex == currentPageIndex,
              pdf.currentPageIndex == currentPageIndex else { return nil }
        return viewport
    }

    private func findPositionText(in report: OfflineFindReport) -> String {
        let position = report.matches.firstIndex { $0.id == selectedFindID }
        let partial = report.truncated || report.cancelled ||
            !report.pagesUnreadable.isEmpty || !report.pagesSkippedForTextLimit.isEmpty ||
            !report.pagesWithoutNativeText.isEmpty || report.unlocatableNativeHits > 0
        let lowerBound = max(report.matches.count, report.hitCountLowerBound)
        guard let position else {
            return "\(partial ? "At least " : "")\(lowerBound) matches · No selection"
        }
        return "Match \(position + 1) of \(partial ? "at least " : "")\(lowerBound)\(partial ? " · partial results" : "")"
    }

    @ViewBuilder
    private func closedFindButton(previous: Bool) -> some View {
        if pageEntryFocused {
            Button(previous ? "Previous match" : "Next match",
                   systemImage: previous ? "chevron.up" : "chevron.down") {
                stepFind(previous ? -1 : 1)
            }
            .accessibilityIdentifier(previous ? "reader.find.previousClosed" : "reader.find.nextClosed")
        } else {
            Button(previous ? "Previous match" : "Next match",
                   systemImage: previous ? "chevron.up" : "chevron.down") {
                stepFind(previous ? -1 : 1)
            }
            .keyboardShortcut(.return, modifiers: previous ? .shift : [])
            .accessibilityIdentifier(previous ? "reader.find.previousClosed" : "reader.find.nextClosed")
        }
    }

    private func invalidateFind(clearWorker: Bool) {
        cancelTapeSource()
        findRequest += 1
        findCancellation?.cancel()
        findCancellation = nil
        findSearching = false
        findReport = nil
        selectedFindID = nil
        findLandingRect = nil
        findError = nil
        if clearWorker { findWorker = nil }
    }

    private func cancelFind() {
        findRequest += 1
        findCancellation?.cancel()
        findCancellation = nil
        findSearching = false
        findError = "Search canceled."
    }

    private func leaveTapeSource(in pdf: LocalPDF) {
        // Switching inspectors can recreate the landscape canvas. Start it at
        // the reader's current position, without replaying the last jump.
        if tapeSourceMatch != nil || (findReport != nil && selectedFindID == nil),
           let viewport = visibleViewport(in: pdf) {
            targetAnchor = .viewport(center: viewport.center, relativeZoom: viewport.relativeZoom)
        }
        tapeSourceMatch = nil
        tapeJumpProblem = nil
    }

    private func openFind() {
        guard let pdf, !presentationBusy else { return }
        pageEntryFocused = false
        closeOutline(restoreFocus: false)
        cancelNote()
        leaveTapeSource(in: pdf)
        showingTape = false
        showingFind = true
    }

    private func closeFind() {
        guard !presentationBusy else { return }
        if findSearching { cancelFind() }
        showingFind = false
    }

    private func startFind(_ rawQuery: String) {
        guard !presentationBusy, let pdf else { return }
        let query = rawQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else {
            findError = "Enter a word or phrase."
            return
        }
        guard query.utf16.count <= 256 else {
            findError = "Use 256 characters or fewer."
            return
        }
        invalidateFind(clearWorker: false)
        findSearching = true
        let request = findRequest
        if let findWorker {
            runFind(query, worker: findWorker, pdf: pdf, request: request)
        } else {
            pdf.makeOfflineSearchWorker { result in
                DispatchQueue.main.async {
                    guard request == findRequest, self.pdf === pdf,
                          query == findQuery.trimmingCharacters(in: .whitespacesAndNewlines) else { return }
                    switch result {
                    case .success(let worker):
                        findWorker = worker
                        runFind(query, worker: worker, pdf: pdf, request: request)
                    case .failure:
                        findSearching = false
                        findError = "This PDF could not be prepared for native text search."
                    }
                }
            }
        }
    }

    private func runFind(_ query: String, worker: OfflinePDFSearchWorker,
                         pdf: LocalPDF, request: Int) {
        findCancellation = worker.search(query) { result in
            DispatchQueue.main.async {
                let applyResult = {
                    guard request == findRequest, self.pdf === pdf,
                          query == findQuery.trimmingCharacters(in: .whitespacesAndNewlines),
                          findWorker === worker else { return }
                    findCancellation = nil
                    findSearching = false
                    switch result {
                    case .success(let report):
                        guard report.sourceSHA256 == worker.sourceSHA256,
                              report.query == query else {
                            findError = "The search result no longer matches this PDF. Search again."
                            return
                        }
                        findReport = report
                    case .failure:
                        findError = "Native text search could not read this PDF. Try another phrase."
                    }
                }
                #if DEBUG
                // Exercise a late completion after a newer search has landed.
                if query == "alpha", ProcessInfo.processInfo.arguments.contains("--reader-hold-search") {
                    heldSearch = applyResult
                    return
                }
                #endif
                applyResult()
            }
        }
    }

    private func selectFindMatch(_ match: OfflineFindMatch) {
        guard !presentationBusy, let pdf, let report = findReport, let worker = findWorker,
              report.sourceSHA256 == worker.sourceSHA256,
              match.sourceSHA256 == report.sourceSHA256,
              report.matches.contains(where: { $0.id == match.id }),
              (1...pdf.pageCount).contains(match.physicalPageNumber),
              let rect = match.lineRects.first else { return }
        let target = pdf.go(toPage: match.physicalPageNumber - 1,
                            from: visibleViewport(in: pdf), recordReadingPosition: selectedFindID != match.id)
        navigate(target, in: pdf)
        selectedFindID = match.id
        findLandingRect = rect
        findError = nil
    }

    private func stepFind(_ offset: Int) {
        guard let report = findReport, !report.matches.isEmpty else { return }
        let count = report.matches.count
        let current = report.matches.firstIndex { $0.id == selectedFindID }
        let next = current.map { ($0 + offset + count) % count }
            ?? (offset < 0 ? count - 1 : 0)
        selectFindMatch(report.matches[next])
    }

    private func previewTapeSource() {
        guard !presentationBusy, showingFind, !findSearching, let pdf,
              let match = selectedFindMatch, match.physicalPageNumber == currentPageIndex + 1,
              findReport?.query == findQuery.trimmingCharacters(in: .whitespacesAndNewlines) else { return }
        let refusal: String
        if tape.editing {
            refusal = "Finish or cancel the pending Calculator Tape entry, then select this result again."
        } else if match.isSavedOCR {
            refusal = "A saved OCR result can’t be linked. Use native text or enter the amount on the tape."
        } else if CalculatorTape.parse(match.text) == nil {
            refusal = "Select an exact amount with its sign and at most two decimal places, such as -12.34."
        } else if let source = pdf.tapeSource(for: match) {
            findError = nil
            sourceToConfirm = source
            return
        } else {
            refusal = "The whole amount or its position couldn’t be verified. Search for the full signed amount, or check the figure and enter it on the tape."
        }
        findError = refusal
        UIAccessibility.post(notification: .announcement, argument: refusal)
    }

    private func cancelTapeSource() {
        sourceToConfirm = nil
        sourceConfirmationProblem = nil
    }

    private func confirmTapeSource(_ source: TapeSource, asStated: Bool, shownStated: Int64?) {
        guard sourceToConfirm == source, !readerOperationBusy else { return }
        guard showingFind, let pdf, source.sessionID == pdf.tapeSessionID,
              selectedFindID == source.matchID, source.pageIndex == currentPageIndex,
              findReport?.query == findQuery.trimmingCharacters(in: .whitespacesAndNewlines),
              let match = pdf.verifiedTapeMatch(for: source), !match.lineRects.isEmpty else {
            refuseTapeConfirmation("The selected source changed. Cancel and select the amount again.")
            return
        }
        guard !asStated || shownStated == tape.stated else {
            refuseTapeConfirmation("The stated total changed. Review the current total before confirming again.")
            return
        }
        var candidate = tape
        let committed = asStated && shownStated != nil
            ? candidate.replaceStatedWithConfirmed(source) : candidate.addConfirmed(source, asStated: asStated)
        guard committed else {
            refuseTapeConfirmation(candidate.problem ?? "This amount could not be linked. The tape is unchanged.")
            return
        }
        tape = candidate
        cancelTapeSource()
        showingFind = false
        showingTape = true
        showReaderTools = false
        selectedFindID = nil
        findLandingRect = nil
        tapeSourceMatch = match
        // The docking layout may recreate the canvas. Keep the confirmed figure in view.
        navigationToken += 1
        message = nil
        UIAccessibility.post(notification: .announcement,
                             argument: asStated ? "Linked stated total" : "Linked amount added to Calculator Tape")
    }

    private func refuseTapeConfirmation(_ reason: String) {
        sourceConfirmationProblem = reason
        UIAccessibility.post(notification: .announcement, argument: reason)
    }

    private func jump(to source: TapeSource, in pdf: LocalPDF) {
        guard !presentationBusy, showingTape, self.pdf === pdf else { return }
        guard let viewport = visibleViewport(in: pdf) else {
            refuseTapeJump("Wait for the page to settle, then try the source link again.")
            return
        }
        guard let match = pdf.verifiedTapeMatch(for: source), !match.lineRects.isEmpty,
              let target = pdf.go(toTapeSource: source, from: viewport) else {
            refuseTapeJump("This linked amount can’t be verified in the open PDF.")
            return
        }
        navigate(target, in: pdf)
        tapeSourceMatch = match
        UIAccessibility.post(notification: .announcement,
                             argument: "Source on physical page \(source.pageIndex + 1), \(source.text)")
    }

    private func refuseTapeJump(_ reason: String) {
        tapeJumpProblem = reason
        UIAccessibility.post(notification: .announcement, argument: reason)
    }

    private func beginNote() {
        guard let pdf, !presentationBusy else { return }
        closeOutline(restoreFocus: false)
        cancelNote()
        noteChecking = true
        let generation = noteGeneration
        Task {
            do {
                try await pdf.checkNoteEligibility()
                guard self.pdf === pdf, generation == noteGeneration else { return }
                noteChecking = false
                noteArmed = true
                showingFind = false
                message = nil
            } catch {
                guard self.pdf === pdf, generation == noteGeneration else { return }
                noteChecking = false
                message = error.localizedDescription
            }
        }
    }

    private func placeNote(pageIndex: Int, point: CGPoint) {
        guard noteArmed, let pdf, pageIndex == currentPageIndex,
              pdf.page(at: pageIndex) != nil else { return }
        noteArmed = false
        notePageIndex = pageIndex
        notePoint = point
        noteText = ""
        notePrepared = nil
        notePreviewImage = nil
        noteError = nil
        let stem = URL(fileURLWithPath: fileName).deletingPathExtension().lastPathComponent
        #if DEBUG
        // Disposable UI tests can run repeatedly without clobbering an
        // earlier output. The release flow keeps a human-readable default.
        if noteTestDestination != nil {
            noteFilename = "\(stem) note copy \(UUID().uuidString.prefix(8)).pdf"
        } else {
            noteFilename = "\(stem) note copy.pdf"
        }
        #else
        noteFilename = "\(stem) note copy.pdf"
        #endif
        showingNoteDraft = true
    }

    private func invalidatePreparedNote() {
        noteGeneration += 1
        notePrepared = nil
        notePreviewImage = nil
        noteError = nil
    }

    private func cancelNote() {
        noteGeneration += 1
        noteArmed = false
        noteChecking = false
        noteBusy = false
        showingNoteDraft = false
        notePrepared = nil
        notePreviewImage = nil
        notePageIndex = nil
        notePoint = nil
        noteError = nil
    }

    private func prepareNote() {
        guard let pdf, let pageIndex = notePageIndex, let point = notePoint,
              showingNoteDraft, !noteBusy,
              !noteText.isEmpty, noteText.count <= 1000 else { return }
        invalidatePreparedNote()
        let generation = noteGeneration
        let contents = noteText
        noteBusy = true
        Task {
            do {
                let prepared = try await pdf.prepareNote(pageIndex: pageIndex, point: point, contents: contents)
                guard generation == noteGeneration, self.pdf === pdf,
                      notePageIndex == pageIndex, notePoint == point,
                      noteText == contents, showingNoteDraft else { return }
                let bytes = prepared.data
                let previewPNG = await Task.detached(priority: .userInitiated) {
                    PDFDocument(data: bytes)?.page(at: pageIndex)?
                        .thumbnail(of: CGSize(width: 700, height: 900), for: .cropBox).pngData()
                }.value
                guard generation == noteGeneration, self.pdf === pdf,
                      noteText == contents, showingNoteDraft else { return }
                notePreviewImage = previewPNG.flatMap(UIImage.init(data:))
                notePrepared = notePreviewImage == nil ? nil : prepared
                noteBusy = false
                if notePreviewImage == nil { noteError = "The note preview could not be displayed. Try Preview again." }
            } catch {
                guard generation == noteGeneration, self.pdf === pdf else { return }
                noteBusy = false
                noteError = error.localizedDescription
            }
        }
    }

    private func saveNoteCopy(to directory: URL) {
        guard let pdf, let prepared = notePrepared, let pageIndex = notePageIndex,
              let point = notePoint, showingNoteDraft, !noteBusy,
              prepared.pageIndex == pageIndex, notePreviewImage != nil else { return }
        let generation = noteGeneration
        let filename = noteFilename
        noteBusy = true
        noteError = nil
        Task {
            do {
                #if DEBUG
                if noteTestSourceChangeOnSave, let initialDocument,
                   initialDocument.lastPathComponent == "ledgerpdf-note-change-test.pdf" {
                    let handle = try FileHandle(forWritingTo: initialDocument)
                    try handle.seekToEnd()
                    try handle.write(contentsOf: Data([0x20]))
                    try handle.close()
                }
                #endif
                let published = try await pdf.publishNote(prepared, to: directory, filename: filename)
                guard generation == noteGeneration, self.pdf === pdf,
                      notePageIndex == pageIndex, notePoint == point,
                      noteFilename == filename, showingNoteDraft else { return }
                cancelNote()
                message = published.cleanupWarning
                    ? "Note copy saved as \(published.url.lastPathComponent). A temporary file may remain in the chosen folder."
                    : "Note copy saved as \(published.url.lastPathComponent)."
            } catch {
                guard generation == noteGeneration, self.pdf === pdf else { return }
                noteBusy = false
                noteError = error.localizedDescription
            }
        }
    }
}
