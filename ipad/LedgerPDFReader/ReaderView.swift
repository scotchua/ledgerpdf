import PDFKit
import SwiftUI
import UniformTypeIdentifiers

/// The reader opens a local PDF into LocalPDF's immutable snapshot. Navigation
/// changes only in-memory state; the picked file is never modified.
struct ReaderView: View {
    #if DEBUG
    private let initialDocument: URL?
    #endif
    @State private var pdf: LocalPDF?
    @State private var fileName = ""
    @State private var currentPageIndex = 0
    @State private var pageEntry = "1"
    @State private var navigationToken = 0
    @State private var targetAnchor: NavigationAnchor = .page
    @State private var viewportStore = PageViewportStore()
    @State private var showingImporter = false
    @State private var opening = false
    @State private var openSequence = 0
    @State private var didOpenInitial = false
    @State private var message: String?
    @FocusState private var pageEntryFocused: Bool

    #if DEBUG
    init(initialDocument: URL? = nil) {
        self.initialDocument = initialDocument
    }
    #else
    init() {}
    #endif

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if let pdf {
                    controls(for: pdf)
                    Divider()
                    if let page = pdf.document.page(at: currentPageIndex) {
                        PageCanvas(
                            page: page,
                            pageIndex: currentPageIndex,
                            links: pdf.internalLinks(on: currentPageIndex),
                            navigationToken: navigationToken,
                            targetAnchor: targetAnchor,
                            viewportStore: viewportStore,
                            labelForPage: { index in pdf.page(at: index)?.label ?? "" },
                            onOpenLink: { link, viewport in
                                navigate(pdf.go(to: link, from: viewport), in: pdf)
                            }
                        )
                        .accessibilityIdentifier("reader.canvas")
                    } else {
                        ContentUnavailableView("Page unavailable", systemImage: "doc.questionmark")
                    }
                } else {
                    ContentUnavailableView {
                        Label("Read a PDF", systemImage: "doc.text.viewfinder")
                    } description: {
                        Text("Choose a saved PDF on this iPad or in Files.")
                    } actions: {
                        Button("Open PDF") { showingImporter = true }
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
            .navigationTitle("PDF reader")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        showingImporter = true
                    } label: {
                        Label("Open PDF", systemImage: "folder")
                    }
                    .keyboardShortcut("o", modifiers: .command)
                    .accessibilityIdentifier("reader.open")
                }
            }
            .fileImporter(isPresented: $showingImporter, allowedContentTypes: [.pdf]) { result in
                switch result {
                case .success(let url):
                    open(url)
                case .failure(let error):
                    if (error as? CocoaError)?.code != .userCancelled {
                        message = "Could not choose a PDF. Try Open PDF again."
                    }
                }
            }
            .onOpenURL { url in
                guard url.isFileURL else {
                    message = "Only local PDF files can be opened."
                    return
                }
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
                opening = false
            }
        }
    }

    @ViewBuilder
    private func controls(for pdf: LocalPDF) -> some View {
        VStack(spacing: 8) {
            HStack(spacing: 12) {
                Image(systemName: "doc.text")
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
                Text(fileName)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .font(.headline)
                    .accessibilityIdentifier("reader.filename")
                Spacer(minLength: 8)
                Text("Page \(currentPageIndex + 1) of \(pdf.pageCount)")
                    .font(.subheadline.monospacedDigit())
                    .accessibilityIdentifier("reader.position")
            }
            HStack(spacing: 8) {
                Button("Back", systemImage: "arrow.uturn.backward") {
                    if let target = pdf.back() { navigate(target, in: pdf) }
                }
                .frame(minHeight: 44)
                .disabled(!pdf.canGoBack)
                .accessibilityIdentifier("reader.back")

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
                TextField("Page", text: $pageEntry)
                    .keyboardType(.numberPad)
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

            if let info = pdf.page(at: currentPageIndex) {
                Text("Original label: \(info.label.isEmpty ? "(blank)" : info.label)")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .lineLimit(2)
                    .accessibilityIdentifier("reader.pageLabel")
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(.regularMaterial)
    }

    private func jump(to entry: String, in pdf: LocalPDF) {
        guard let number = Int(entry.trimmingCharacters(in: .whitespacesAndNewlines)),
              (1...pdf.pageCount).contains(number) else {
            pageEntry = String(currentPageIndex + 1)
            message = "Enter a physical page from 1 to \(pdf.pageCount)."
            return
        }
        pageEntryFocused = false
        navigate(pdf.go(toPage: number - 1, from: visibleViewport(in: pdf)), in: pdf)
    }

    private func open(_ url: URL) {
        guard url.isFileURL else {
            message = "Only local PDF files can be opened."
            return
        }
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
                    guard opened.pageCount > 0 else {
                        message = "This PDF has no pages to read."
                        return
                    }
                    pdf = opened
                    viewportStore.current = nil
                    fileName = url.lastPathComponent
                    currentPageIndex = opened.currentPageIndex
                    pageEntry = String(opened.currentPageIndex + 1)
                    targetAnchor = .page
                    navigationToken += 1
                    pageEntryFocused = false
                    message = nil
                case .failure:
                    message = "Could not open that PDF for reading. Choose another local PDF."
                }
            }
        }
    }

    private func navigate(_ target: NavigationTarget?, in pdf: LocalPDF) {
        guard let target, (0..<pdf.pageCount).contains(target.pageIndex) else { return }
        currentPageIndex = target.pageIndex
        pageEntry = String(target.pageIndex + 1)
        targetAnchor = target.anchor
        navigationToken += 1
        message = nil
    }

    private func visibleViewport(in pdf: LocalPDF) -> NavigationViewport? {
        guard let viewport = viewportStore.current,
              viewport.pageIndex == currentPageIndex,
              pdf.currentPageIndex == currentPageIndex else { return nil }
        return viewport
    }
}
