import SwiftUI

/// A viewport guide. Only the handle participates in hit testing.
struct ReaderRulerOverlay: View {
    @Binding var fraction: CGFloat
    @State private var dragStart: CGFloat?
    @State private var dragCancelledByResize = false
    @GestureState private var dragging = false

    private let handleSize: CGFloat = 44

    var body: some View {
        GeometryReader { geometry in
            let height = geometry.size.height
            let travel = max(0, height - handleSize)
            let centerY = min(height, handleSize) / 2 + fraction * travel
            if height >= handleSize && geometry.size.width >= handleSize {
                ZStack(alignment: .topLeading) {
                    // Contrasting edges keep the guide visible on light and dark scans.
                    VStack(spacing: 0) {
                        Rectangle().fill(.black)
                        Rectangle().fill(.yellow)
                    }
                    .frame(width: geometry.size.width, height: 3)
                    .position(x: geometry.size.width / 2, y: centerY)
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)

                    Image(systemName: "arrow.up.and.down")
                        .font(.system(size: 20, weight: .bold))
                        .foregroundStyle(.black)
                        .frame(width: handleSize, height: handleSize)
                        .background(.yellow, in: RoundedRectangle(cornerRadius: 10))
                        .overlay { RoundedRectangle(cornerRadius: 10).strokeBorder(.black) }
                        .contentShape(Rectangle())
                        .gesture(DragGesture(minimumDistance: 0, coordinateSpace: .named("readerRulerViewport"))
                            .updating($dragging) { _, active, _ in active = true }
                            .onChanged { value in
                                guard travel > 0, !dragCancelledByResize else { return }
                                let start = dragStart ?? fraction
                                dragStart = start
                                fraction = min(1, max(0, start + value.translation.height / travel))
                            })
                        .onChange(of: dragging) { _, active in
                            if !active {
                                dragStart = nil
                                dragCancelledByResize = false
                            }
                        }
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel("Reading ruler position")
                        .accessibilityValue("\(Int((fraction * 100).rounded())) percent from top")
                        .accessibilityHint("Adjust to move the guide down or up.")
                        .accessibilityAdjustableAction { action in
                            switch action {
                            case .increment: step(1, travel: travel)
                            case .decrement: step(-1, travel: travel)
                            @unknown default: break
                            }
                        }
                        .focusable()
                        .onKeyPress(.upArrow) { step(-1, travel: travel); return .handled }
                        .onKeyPress(.downArrow) { step(1, travel: travel); return .handled }
                        .accessibilityIdentifier("reader.ruler.handle")
                        .position(x: geometry.size.width - handleSize / 2, y: centerY)
                }
                .coordinateSpace(name: "readerRulerViewport")
                .onChange(of: geometry.size) { _, _ in
                    if dragStart != nil { dragCancelledByResize = true }
                }
            }
        }
    }

    private func step(_ direction: CGFloat, travel: CGFloat) {
        guard travel > 0 else { return }
        fraction = min(1, max(0, fraction + direction * 12 / travel))
    }
}
