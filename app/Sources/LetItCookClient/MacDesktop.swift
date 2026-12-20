import AppKit

/// The app watches across connection attempts. A headless client watches its own session.
package final class MacDesktop {
    package static let unavailable = "Mac inactive. Reconnect to continue."
    package static func active() -> Bool {
        available(CGSessionCopyCurrentDictionary() as NSDictionary?)
    }

    static func available(_ session: NSDictionary?) -> Bool {
        guard let session, session[kCGSessionOnConsoleKey as String] as? Bool == true,
              session[kCGSessionLoginDoneKey as String] as? Bool == true else { return false }
        // WindowServer normally omits this flag on an unlocked desktop.
        return session["CGSSessionScreenIsLocked"] == nil || session["CGSSessionScreenIsLocked"] as? Bool == false
    }

    /// The synchronous CLI checks between lines and before each input. Once
    /// interrupted, the rest of this batch stays disabled even after unlock.
    package static func protect(_ executor: Executor, available: @escaping () -> Bool = active) -> () -> Bool {
        var allowed = true
        func check() -> Bool {
            allowed = allowed && available()
            return allowed
        }
        executor.interruption = { check() ? nil : .stopping }
        return check
    }

    private var observers = [(NotificationCenter, NSObjectProtocol)]()
    let available: () -> Bool
    let leave: () -> Void

    package init(workspace: NotificationCenter = NSWorkspace.shared.notificationCenter,
                 distributed: NotificationCenter = DistributedNotificationCenter.default(),
                 available: @escaping () -> Bool = MacDesktop.active, leave: @escaping () -> Void) {
        self.available = available
        self.leave = leave
        for (center, event) in [(workspace, NSWorkspace.sessionDidResignActiveNotification),
                                (workspace, NSWorkspace.willSleepNotification),
                                (distributed, Notification.Name("com.apple.screenIsLocked")),
                                (distributed, Notification.Name("com.apple.screensaver.didstart"))] {
            let token = center.addObserver(forName: event, object: nil, queue: .main) { [weak self] _ in self?.leave() }
            observers.append((center, token))
        }
    }

    deinit { for (center, token) in observers { center.removeObserver(token) } }

    /// Check again at the point of use in case the notification hasn't arrived.
    package func check() -> Bool {
        if available() { return true }
        leave()
        return false
    }
}
