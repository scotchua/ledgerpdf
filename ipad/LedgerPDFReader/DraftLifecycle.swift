import UIKit

/// One coordinator for every reader window. UI shielding must also cover
/// presentations sitting above the SwiftUI root, including the draft sheet.
@MainActor
final class DraftLifecycle: NSObject, UIApplicationDelegate {
    private var shields: [ObjectIdentifier: UIWindow] = [:]
    private var wakeup: Timer?
    private var generation: UInt64 = 0
    private var locked = false

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        let center = NotificationCenter.default
        for name in [UIScene.willDeactivateNotification, UIScene.didEnterBackgroundNotification] {
            center.addObserver(self, selector: #selector(cover(_:)), name: name, object: nil)
        }
        center.addObserver(self, selector: #selector(activate(_:)), name: UIScene.didActivateNotification, object: nil)
        center.addObserver(self, selector: #selector(disconnect(_:)), name: UIScene.didDisconnectNotification, object: nil)
        center.addObserver(self, selector: #selector(lock), name: UIApplication.protectedDataWillBecomeUnavailableNotification, object: nil)
        center.addObserver(self, selector: #selector(unlock), name: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil)
        for name in [Notification.Name("LedgerPDFDraftDeadlinesChanged"), UIApplication.significantTimeChangeNotification] {
            center.addObserver(self, selector: #selector(schedule), name: name, object: nil)
        }
        locked = !application.isProtectedDataAvailable
        schedule()
        return true
    }

    @objc private func cover(_ notification: Notification) {
        if let scene = notification.object as? UIWindowScene { shield(scene) }
    }

    private func shield(_ scene: UIWindowScene) {
        let key = ObjectIdentifier(scene)
        guard shields[key] == nil else { return }
        let cover = UIWindow(windowScene: scene)
        cover.windowLevel = .alert + 1
        let controller = UIViewController()
        controller.view.backgroundColor = .systemBackground
        let label = UILabel()
        label.text = "LedgerPDF"
        label.font = .preferredFont(forTextStyle: .headline)
        label.textColor = .secondaryLabel
        label.accessibilityIdentifier = "reader.privacyShield"
        label.translatesAutoresizingMaskIntoConstraints = false
        controller.view.addSubview(label)
        NSLayoutConstraint.activate([
            label.centerXAnchor.constraint(equalTo: controller.view.centerXAnchor),
            label.centerYAnchor.constraint(equalTo: controller.view.centerYAnchor)
        ])
        cover.rootViewController = controller
        shields[key] = cover
        // Never make the cover key or disturb the reader's input focus.
        cover.isHidden = false
        cover.layoutIfNeeded()
    }

    private func removeShield(_ scene: UIWindowScene) {
        shields.removeValue(forKey: ObjectIdentifier(scene))?.isHidden = true
    }

    @objc private func disconnect(_ notification: Notification) {
        if let scene = notification.object as? UIWindowScene { removeShield(scene) }
    }

    @objc private func activate(_ notification: Notification) {
        guard let scene = notification.object as? UIWindowScene else { return }
        guard !locked, UIApplication.shared.isProtectedDataAvailable else {
            shield(scene)
            return
        }
        removeShield(scene)
        schedule()
    }

    @objc private func lock() {
        locked = true
        generation &+= 1
        wakeup?.invalidate()
        for case let scene as UIWindowScene in UIApplication.shared.connectedScenes { shield(scene) }
    }

    @objc private func unlock() {
        locked = false
        for case let scene as UIWindowScene in UIApplication.shared.connectedScenes
        where scene.activationState == .foregroundActive { removeShield(scene) }
        schedule()
    }

    /// Suspension can postpone deletion. The store checks the deadline on
    /// every access, independently of this best-effort physical cleanup.
    @objc private func schedule() {
        generation &+= 1
        let current = generation
        wakeup?.invalidate()
        guard !locked, UIApplication.shared.isProtectedDataAvailable else { return }
        Task {
            let next = await Task.detached(priority: .utility) { () -> Date? in
                do {
                    // The scan purges expired files and returns the next deadline.
                    return try DraftStore.shared.nextExpiration()
                } catch {
                    // Protected files or a transient I/O error may block cleanup.
                    return Date().addingTimeInterval(60)
                }
            }.value
            guard current == generation, !locked else { return }
            NotificationCenter.default.post(name: .init("LedgerPDFDraftsExpired"), object: nil)
            guard let next else { return }
            let timer = Timer(fireAt: max(next, Date().addingTimeInterval(1)),
                              interval: 0, target: self, selector: #selector(schedule),
                              userInfo: nil, repeats: false)
            wakeup = timer
            RunLoop.main.add(timer, forMode: .common)
        }
    }

    #if DEBUG
    func previewShield() {
        guard let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene })
            .first(where: { $0.activationState == .foregroundActive }) else { return }
        shield(scene)
        Task {
            try? await Task.sleep(for: .seconds(5))
            guard !locked, scene.activationState == .foregroundActive else { return }
            removeShield(scene)
        }
    }
    #endif
}
