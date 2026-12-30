#if DEBUG
import SwiftUI
import UIKit

/// Available only to the two-window simulator test. Read the attached
/// session on demand so reconnecting a scene cannot reuse stale evidence.
struct ReaderWindowProbe: UIViewRepresentable {
    final class SwitchButton: UIButton {
        private var sessions: [UISceneSession] {
            UIApplication.shared.connectedScenes.compactMap { scene in
                guard scene is UIWindowScene, scene.session.role == .windowApplication else { return nil }
                return scene.session
            }
        }

        private var failure: String?

        override func didMoveToWindow() {
            super.didMoveToWindow()
            NotificationCenter.default.removeObserver(self, name: UIScene.didActivateNotification, object: nil)
            if let scene = window?.windowScene {
                NotificationCenter.default.addObserver(self, selector: #selector(refresh),
                                                       name: UIScene.didActivateNotification, object: scene)
            }
        }

        @objc private func refresh() {
            UIAccessibility.post(notification: .layoutChanged, argument: nil)
        }

        override var accessibilityValue: String? {
            get {
                if let failure { return failure }
                guard let scene = window?.windowScene else { return nil }
                guard scene.activationState == .foregroundActive else { return "inactive" }
                let own = scene.session.persistentIdentifier
                let others = sessions.map(\.persistentIdentifier).filter { $0 != own }
                return ([own] + others).joined(separator: "|")
            }
            set { super.accessibilityValue = newValue }
        }

        @objc func switchScene() {
            let app = UIApplication.shared
            guard app.supportsMultipleScenes, let own = window?.windowScene?.session else {
                failure = "Multiple windows unavailable"
                return
            }
            let other = sessions.first { $0.persistentIdentifier != own.persistentIdentifier }
            let request = other.map { UISceneSessionActivationRequest(session: $0) }
                ?? UISceneSessionActivationRequest(role: .windowApplication)
            app.activateSceneSession(for: request) { [weak self] error in
                self?.failure = error.localizedDescription
            }
        }
    }

    func makeUIView(context: Context) -> SwitchButton {
        let button = SwitchButton(type: .system)
        button.setTitle("Window", for: .normal)
        button.accessibilityIdentifier = "gate.window"
        button.addTarget(button, action: #selector(SwitchButton.switchScene), for: .touchUpInside)
        return button
    }

    func updateUIView(_ uiView: SwitchButton, context: Context) {}
}
#endif
