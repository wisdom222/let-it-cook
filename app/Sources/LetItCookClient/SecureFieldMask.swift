import AppKit
import ApplicationServices
import Carbon
import Foundation
import LetItCookCore

/// Password fields to black out of frames before they are encoded: their
/// bounds only, never their values.
///
/// - **The focused field fails closed.** Every frame asks Accessibility for
///   the focused element: of the focused application on the whole screen (so
///   a password prompt in another process's panel counts), of the shared app
///   in Private mode. The application element gets the short messaging
///   timeout before it is asked. When that element is a password field the
///   frame is masked there.
///   When it cannot tell (an AX error other than "no value", a timeout, an
///   unreadable role, bounds that are missing, empty or not finite) or
///   Accessibility is off, the frame is held: not sent at all.
/// - **Other password fields are best effort.** A scan of the front app's
///   (or the shared app's) windows, bounded by node count, a per-element
///   messaging timeout and a deadline, refreshes asynchronously at most
///   every `ttl` seconds; frames use the last scan of the same app.
///
/// Limits: apps that do not report their fields to Accessibility, custom
/// controls, a field past the scan's budget or moved since the last scan.
/// Electron apps and Chromium browsers are asked to expose their tree
/// (AXManualAccessibility) while capture runs, and set back afterwards.
/// When a browser reports the page (AXWebArea) as the focused element, the
/// page is asked for its own focused element, then for the element at the
/// caret (the start of its selected text marker range). Web pages fail
/// closed: the frame is held when the page shows no content to
/// Accessibility (its app is then asked for AXManualAccessibility, whatever
/// it is), or when a read fails. With no precise focus, a full-screen
/// capture can mask a form only when complete checks before and after the
/// pixels agree. Private mode still requires a clean page.
public final class SecureFieldMask: @unchecked Sendable {
    public static let shared = SecureFieldMask()

    /// What to do with one frame.
    public enum Verdict: Equatable, Sendable {
        case mask([CGRect])  // black these out (Quartz global points), then send
        case hold(Hold)  // send nothing
    }

    public enum Hold: String, Equatable, Sendable {
        case captureStopped = "frame held: screen capture stopped"
        case movingDisplay = "frame held: waiting for the shared window"
        case focusedUnknown = "frame held: the focused element may be a password field and could not be checked"
        case noBounds = "frame held: focused password field has no bounds"
        case credentials = "frame held: password windows cannot be hidden"
        case noAccess = "frame held: Accessibility is off, so password fields cannot be hidden"
        case webFieldUnknown = "frame held: the focused field in a web page could not be checked"
        case webPageTooLarge = "frame held: the web page is too large to check for password fields"
        case webPageHidden = "frame held: the web page shows no content to Accessibility"

        /// What the overlay says: "a password field" only when one is focused.
        public var overlayText: String {
            switch self {
            case .captureStopped: return "Screen sharing stopped"
            case .movingDisplay: return "Waiting for the shared window"
            case .noAccess: return "Screen paused. Check \(AXPermission.settings.page) in System Settings."
            case .noBounds: return "Screen paused: a password field is focused"
            case .credentials: return "Screen paused. Close password windows or share another app."
            case .focusedUnknown: return "Let it Cook can't check the focused field for a password. Click into the app to continue."
            case .webFieldUnknown: return "Let it Cook can't check this page for password fields. Click into the page to continue."
            case .webPageTooLarge: return "This page is too large to check for password fields. Click into a field to continue."
            case .webPageHidden: return "Let it Cook can't see this page's content, so it can't check it for password fields."
            }
        }
    }

    /// Where the frame comes from.
    public enum Scope: Equatable, Sendable {
        case screen(front: pid_t?)  // the whole display; `front` is the app the scan covers
        case app(pid_t)  // Private mode: the shared app only
    }

    var trusted: () -> Bool = { AXIsProcessTrusted() }
    var focused: (Scope) -> FocusedField = { SecureFieldMask.probeFocused($0) }
    var scan: (pid_t) -> Scan = { SecureFieldMask.scanSecure(pid: $0) }
    /// Check one specific page without reading values.
    var checkPage: (Int) -> PageCheck = { SecureFieldMask.checkRememberedPage($0) }
    /// Local log lines (the client log, never the brain).
    public var onLog: ((String) -> Void)?
    private var cappedLogged = Set<pid_t>()
    var now: () -> Double = { Double(DispatchTime.now().uptimeNanoseconds) / 1e9 }
    var background: (@escaping () -> Void) -> Void = { DispatchQueue.global(qos: .utility).async(execute: $0) }
    let ttl = 0.5
    /// Private mode uses only a recent clean check, refreshed in the background.
    let pageTTL = 1.0
    let pageRefresh = 0.5

    private let lock = NSLock()
    /// The last scan: its app, when, and the password fields found.
    private var last: (pid: pid_t, started: Double, at: Double, rects: [CGRect])?
    private var scanning = false
    private var pageCheck: (id: Int, at: Double, result: PageCheck)?
    private var pageChecking = false
    private let verifier = Prober(PageCheck.failed)
    private var trust: (at: Double, ok: Bool)?

    public func verdict(_ scope: Scope, afterMove: Double? = nil, pixelsAt: Double? = nil) -> Verdict {
        guard isTrusted() else { return .hold(.noAccess) }
        var out: [CGRect]
        var pageHold: Hold?
        switch focused(scope) {
        case .none: out = []
        case .webArea(let page):
            switch pageVerdict(page, scope, pixelsAt) {
            case .mask(let fields): out = fields
            case .hold(let why): pageHold = why; out = []
            }
        case .secure(let f): out = [f]
        case .noBounds: return .hold(.noBounds)
        case .unknown: return .hold(.focusedUnknown)
        case .hiddenPage: return .hold(.webPageHidden)
        case .noAccess: return .hold(.noAccess)
        }
        let pid: pid_t?
        switch scope {
        case .screen(let front): pid = front
        case .app(let p): pid = p
        }
        guard let pid else { return pageHold.map { .hold($0) } ?? .mask(out) }
        lock.lock()
        let started = now()
        let known = last?.pid == pid ? last : nil
        // A scan that started on the old display can finish after the window moved.
        let moved = afterMove.map { (known?.started ?? -.infinity) < $0 } ?? false
        let due = !scanning && (moved || known == nil || started - (known?.at ?? 0) >= ttl)
        if due { scanning = true }
        lock.unlock()
        if due {
            let refresh: @Sendable () -> Void = { [self] in
                let found = scan(pid)
                lock.lock()
                last = (pid, started, now(), found.rects)
                scanning = false
                let first = found.capped && cappedLogged.insert(pid).inserted
                lock.unlock()
                if first {
                    onLog?("password scan of pid \(pid) stopped at its limit (1500 elements or 0.3 s): "
                        + "password fields past it are not hidden")
                }
            }
            // A background walk of our own SwiftUI tree can hold the AX lock
            // while waiting on main and block the next focus check.
            if pid == getpid() {
                DispatchQueue.main.async(execute: refresh)
            } else {
                background(refresh)
            }
        }
        if let pageHold { return .hold(pageHold) }
        if moved { return .hold(.movingDisplay) }
        out += known?.rects ?? []
        return .mask(out)
    }

    /// ScreenCaptureKit may deliver old pixels. The earlier observation must
    /// predate them, and the page and all fields must still match afterwards.
    private func pageVerdict(_ page: Int, _ scope: Scope, _ pixelsAt: Double?) -> Verdict {
        lock.lock()
        let cached = pageCheck?.id == page ? pageCheck : nil
        let t = now(), age = t - (cached?.at ?? -.infinity)
        let screen: Bool
        if case .screen = scope { screen = true } else { screen = false }
        // A quiet display can tick a little later than its one-second
        // heartbeat. Only a fresh second check may bridge that interval.
        let verify = screen && age >= 0 && age < pageTTL + pageRefresh
            && cached?.result != .failed && cached?.result != .capped
        let busy = pageChecking
        let due = !busy && !verify && age >= pageRefresh
        if due { pageChecking = true }
        lock.unlock()
        if due {
            background { [self] in
                let result = checkPage(page)
                lock.withLock {
                    pageCheck = (page, now(), result)
                    pageChecking = false
                }
            }
        }
        let unknown = Verdict.hold(.webFieldUnknown)
        guard let cached, age >= 0 else { return unknown }
        if cached.result == .capped { return .hold(.webPageTooLarge) }
        if !screen { return age < pageTTL && cached.result == .clean ? .mask([]) : unknown }
        guard verify, !busy, let pixelsAt, cached.at < pixelsAt, pixelsAt <= t, t - pixelsAt < pageTTL else {
            return unknown
        }
        let current = verifier.run(limit: Self.focusWait) { [checkPage] in checkPage(page) }
        return lock.withLock {
            guard !pageChecking, pageCheck?.id == page, pageCheck?.at == cached.at else { return unknown }
            pageCheck = (page, now(), current)  // even a failed check revokes the previous layout
            guard current == cached.result else { return unknown }
            if case .found(_, _, let fields) = current { return .mask(fields.map { $0.insetBy(dx: -4, dy: -4) }) }
            return .mask([])
        }
    }

    private func isTrusted() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        let t = now()
        if let trust, t - trust.at < 1 { return trust.ok }
        let ok = trusted()
        trust = (t, ok)
        return ok
    }

    // MARK: - The focused element

    /// What the focused element is, for masking.
    public enum FocusedField: Equatable, Sendable {
        case none  // nothing focused, or not a password field
        case webArea(page: Int)  // a web page (its identity) whose focused element could not be found
        case hiddenPage  // a web page with no children: its content is not shown to Accessibility
        case secure(CGRect)
        case noBounds  // a password field whose bounds are missing, empty or not finite
        case unknown  // an AX error, a timeout or an unreadable role: cannot tell
        case noAccess  // kAXErrorAPIDisabled: no Accessibility permission
    }

    /// One attribute read. `absent` is only kAXErrorNoValue or
    /// kAXErrorAttributeUnsupported; every other error is `failed`.
    public enum AXRead<T> {
        case value(T)
        case absent
        case failed(AXError)

        init(_ err: AXError, _ value: T?) {
            switch err {
            case .success: self = value.map { .value($0) } ?? .failed(.failure)
            case .noValue, .attributeUnsupported: self = .absent
            default: self = .failed(err)
            }
        }
    }

    /// The decision from the answers, kept pure so every error class is tested.
    public static func classify<E>(focus: AXRead<E>, role: (E) -> AXRead<String>, subrole: (E) -> AXRead<String>,
                                   frame: (E) -> AXRead<CGRect>) -> FocusedField {
        func failed(_ e: AXError) -> FocusedField { e == .apiDisabled ? .noAccess : .unknown }
        let element: E
        switch focus {
        case .value(let e): element = e
        case .absent: return .none
        case .failed(let e): return failed(e)
        }
        let r = role(element)
        if case .failed(let error) = r { return failed(error) }
        guard case .value(let name) = r, !name.isEmpty, name != "AXUnknown" else { return .unknown }
        let sub: String
        switch subrole(element) {
        case .value(let s): sub = s
        case .absent: sub = ""
        case .failed(let e): return failed(e)
        }
        guard ElementContext.isSecure(role: name, subrole: sub) else { return .none }
        switch frame(element) {
        case .value(let f):
            return valid(f) ? .secure(f) : .noBounds
        case .absent: return .noBounds
        case .failed(let e): return e == .apiDisabled ? .noAccess : .noBounds
        }
    }

    static func valid(_ rect: CGRect) -> Bool {
        !rect.isInfinite && rect.size.width > 0 && rect.size.height > 0 && rect.minX.isFinite && rect.minY.isFinite
            && rect.maxX.isFinite && rect.maxY.isFinite
    }

    /// AX messaging timeout for every element these checks touch, so a hung
    /// app cannot stall capture. Never set on the system-wide element: that
    /// would change it for every AX call in the app.
    static let messagingTimeout: Float = 0.08
    /// The longest a frame waits for the focused-element answer.
    static let focusWait = 0.1
    private static let prober = Prober(FocusedField.unknown)

    /// The Accessibility reads the probe makes, as closures so every answer
    /// (and every error) can be stubbed in tests.
    struct AXOps<E> {
        var focusedApp: () -> AXRead<E>  // the system-wide element's focused application
        var frontOnTop: (pid_t) -> Bool
        var frontOwns: (E, pid_t) -> Bool
        var secureInput: () -> Bool
        var app: (pid_t) -> E
        var setTimeout: (E) -> Void
        var focused: (E) -> AXRead<E>  // kAXFocusedUIElementAttribute
        var role: (E) -> AXRead<String>
        var subrole: (E) -> AXRead<String>
        var frame: (E) -> AXRead<CGRect>
        var caret: (E) -> AXRead<E>  // a web area's element at the start of its selection
        var parent: (E) -> AXRead<E>
        var childCount: (E) -> AXRead<Int>
        var same: (E, E) -> Bool
        var onPage: (E) -> Int  // remember this specific page for the check
        var emptyPage: (E) -> Void  // the app element, when its focused page shows no content
        var children: (E) -> AXRead<[E]>
        var search: (E) -> AXRead<[E]>  // text fields under a page; absent when the browser does not support it
        var now: () -> Double
        var window: (E) -> AXRead<E>
    }

    /// The focused field for `scope`. The whole screen asks the focused
    /// application, never the system-wide element for the focused element:
    /// the application element gets the messaging timeout first, so a hung
    /// app answers within it (the system-wide element keeps the default).
    ///
    /// If the system-wide read cannot complete, ask the front app only
    /// when it owns the top window and we can identify its focused control.
    /// A launcher or password panel can own focus without becoming frontmost.
    static func focusedField<E>(_ scope: Scope, _ ax: AXOps<E>) -> FocusedField {
        var app: AXRead<E>
        var fallback: pid_t?
        switch scope {
        case .screen(let front):
            app = ax.focusedApp()
            if case .failed(.cannotComplete) = app, let front, ax.frontOnTop(front) {
                app = .value(ax.app(front))
                fallback = front
            }
        case .app(let pid): app = .value(ax.app(pid))
        }
        let focus: AXRead<E>
        switch app {
        case .value(let a):
            ax.setTimeout(a)
            focus = ax.focused(a)
        case .absent: focus = .absent
        case .failed(let e): focus = .failed(e)
        }
        if case .value(let e) = focus { ax.setTimeout(e) }
        switch webFocus(focus, ax) {
        case .element(let resolved):
            if let pid = fallback {
                if case .failed(.apiDisabled) = resolved { return .noAccess }
                guard case .value(let e) = resolved, ax.frontOwns(e, pid) else { return .unknown }
            }
            let field = classify(focus: resolved, role: ax.role, subrole: ax.subrole, frame: ax.frame)
            if fallback != nil && field == .none && ax.secureInput() { return .unknown }
            return field
        case .page(let page):
            guard fallback == nil else { return .unknown }
            return .webArea(page: ax.onPage(page))
        case .emptyPage:
            // Its web content is not exposed: ask that app for its tree,
            // whatever it is (a browser this app does not list).
            if case .value(let a) = app { ax.emptyPage(a) }
            return .hiddenPage
        case .failed(let e): return e == .apiDisabled ? .noAccess : .unknown
        }
    }

    /// What the web path found: an element to classify, a page that would
    /// not say where its focus is, a page with no children, or a failure
    /// (both held as unknown).
    enum WebFocus<E> {
        case element(AXRead<E>)
        case page(E)
        case emptyPage
        case failed(AXError)
    }
    struct WebReadFailed: Error { let error: AXError }

    /// A browser may report the page (AXWebArea) as the focused element. Ask
    /// the page for its focused element (a frame's page is asked in turn), then
    /// for the element at the caret. A caret element inside a password field
    /// counts as that field. Fails closed: a page with no children (its web
    /// content is not exposed, or not built yet), any read that fails (not
    /// merely absent) and frames nested past four levels are `failed`.
    static func webFocus<E>(_ focus: AXRead<E>, _ ax: AXOps<E>) -> WebFocus<E> {
        func get<T>(_ r: AXRead<T>) throws -> T? {
            switch r {
            case .value(let v): return v
            case .absent: return nil
            case .failed(let e): throw WebReadFailed(error: e)
            }
        }
        func role(_ e: E) throws -> String {
            guard let name = try get(ax.role(e)), !name.isEmpty, name != "AXUnknown" else {
                throw WebReadFailed(error: .failure)
            }
            return name
        }
        // The caret may sit in a part of the field (its text): up to three parents.
        func field(_ e: E) throws -> E {
            var cur = e
            for _ in 0..<3 {
                guard let p = try get(ax.parent(cur)) else { break }
                ax.setTimeout(p)
                let name = try role(p)
                if name == "AXWebArea" { break }
                if ElementContext.isSecure(role: name, subrole: try get(ax.subrole(p)) ?? "") { return p }
                cur = p
            }
            return e
        }
        do {
            guard case .value(let top) = focus, try role(top) == "AXWebArea" else { return .element(focus) }
            var area = top
            for _ in 0..<4 {  // nested frames
                guard let n = try get(ax.childCount(area)), n > 0 else { return .emptyPage }
                var inner: E?
                if let f = try get(ax.focused(area)), !ax.same(f, area) {
                    ax.setTimeout(f)
                    if try role(f) != "AXWebArea" { return .element(.value(try field(f))) }
                    inner = f
                }
                if let c = try get(ax.caret(area)), !ax.same(c, area) {
                    ax.setTimeout(c)
                    if try role(c) != "AXWebArea" { return .element(.value(try field(c))) }
                }
                guard let next = inner else { return .page(area) }
                area = next
            }
            return .failed(.failure)
        } catch let f as WebReadFailed {
            return .failed(f.error)
        } catch {
            return .failed(.failure)
        }
    }

    /// Require the exact sealed-system executable as well as the window owner name.
    static let nonFocusOwners: [String: Set<String>] = {
        let windowServer: Set<String> = [
            "/System/Library/PrivateFrameworks/SkyLight.framework/Versions/A/Resources/WindowServer",
            "/System/Library/PrivateFrameworks/SkyLight.framework/Resources/WindowServer",
        ]
        return [
            "Dock": ["/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock"],
            "SystemUIServer": ["/System/Library/CoreServices/SystemUIServer.app/Contents/MacOS/SystemUIServer"],
            "Control Center": ["/System/Library/CoreServices/ControlCenter.app/Contents/MacOS/ControlCenter"],
            "Window Server": windowServer,
            "WindowServer": windowServer,
        ]
    }()

    /// The executable of a process (proc_pidpath); nil when it cannot be read.
    static func processPath(_ pid: pid_t) -> String? {
        var buf = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))
        guard proc_pidpath(pid, &buf, UInt32(buf.count)) > 0 else { return nil }
        return String(cString: buf)
    }

    static func isSystemNonFocusOwner(name: String?, pid: pid_t, path: (pid_t) -> String?) -> Bool {
        guard let name, let allowed = nonFocusOwners[name], let p = path(pid) else { return false }
        return allowed.contains(p)
    }

    /// Front-to-back, across all window levels. Skip only verified overlays,
    /// invisible windows, system chrome and menu bar icons. Unknown data holds.
    static func frontIsOnTop(_ windows: [[String: Any]], front: pid_t, excluding own: pid_t,
                             overlays: Set<Int> = [], menuBars: [CGRect] = [], path: (pid_t) -> String? = processPath) -> Bool {
        guard front > 0, front != own else { return false }
        for w in windows {
            guard let pid = w[kCGWindowOwnerPID as String] as? pid_t, pid > 0,
                  let alpha = w[kCGWindowAlpha as String] as? Double, (0...1).contains(alpha) else { return false }
            if alpha == 0 { continue }
            guard let b = w[kCGWindowBounds as String] as? [String: CGFloat],
                  let x = b["X"], let y = b["Y"], let width = b["Width"], let height = b["Height"],
                  x.isFinite, y.isFinite, width.isFinite, height.isFinite, width >= 0, height >= 0 else { return false }
            if width == 0 || height == 0 || (width <= 1 && height <= 1) { continue }
            if pid == own, let id = w[kCGWindowNumber as String] as? Int, overlays.contains(id) { continue }
            let rect = CGRect(x: x, y: y, width: width, height: height)
            guard let layer = w[kCGWindowLayer as String] as? Int else { return false }
            if isStatusItem(layer: layer, rect: rect, menuBars: menuBars) { continue }
            if isSystemNonFocusOwner(name: w[kCGWindowOwnerName as String] as? String, pid: pid, path: path) { continue }
            return pid == front && layer == Int(CGWindowLevelForKey(.normalWindow))
        }
        return false
    }

    /// Accept small icons only. A wide text panel can be the same height as the bar.
    static func isStatusItem(layer: Int, rect: CGRect, menuBars: [CGRect]) -> Bool {
        guard layer == Int(CGWindowLevelForKey(.statusWindow)) else { return false }
        let slack: CGFloat = 0.5
        return menuBars.contains { bar in
            bar.height > 0 && rect.width <= bar.height * 4 && abs(rect.minY - bar.minY) <= slack
                && rect.maxY <= bar.maxY + slack
                && rect.minX >= bar.minX - slack && rect.maxX <= bar.maxX + slack
        }
    }

    /// Each screen's menu bar strip in Quartz global points (origin at the
    /// top left of the main screen): the band between the screen's top and
    /// its visible frame. A hidden menu bar has none.
    @MainActor static func menuBarStrips() -> [CGRect] {
        guard let main = NSScreen.screens.first else { return [] }
        let top = main.frame.maxY
        return NSScreen.screens.compactMap { s in
            let height = s.frame.maxY - s.visibleFrame.maxY
            guard height > 0 else { return nil }
            return CGRect(x: s.frame.minX, y: top - s.frame.maxY, width: s.frame.width, height: height)
        }
    }

    /// Read NSScreen only on main. Until then no menu bar is exempted.
    final class MenuBars: @unchecked Sendable {
        static let shared = MenuBars()
        private let lock = NSLock()
        private var strips: [CGRect] = []
        var current: [CGRect] { lock.withLock { strips } }

        private init() {
            Task { @MainActor in
                refresh()
                _ = NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification,
                                                           object: nil, queue: .main) { _ in
                    MainActor.assumeIsolated { self.refresh() }
                }
            }
        }

        @MainActor private func refresh() {
            let read = SecureFieldMask.menuBarStrips()
            lock.withLock { strips = read }
        }
    }

    static let liveAX = AXOps<AXUIElement>(
        focusedApp: { element(AXUIElementCreateSystemWide(), kAXFocusedApplicationAttribute) },
        frontOnTop: { front in
            let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
            return frontIsOnTop(info as? [[String: Any]] ?? [], front: front,
                                excluding: getpid(), overlays: OwnWindows.snapshot().clickThrough, menuBars: MenuBars.shared.current)
        },
        frontOwns: { element, expected in
            var pid: pid_t = 0
            return AXUIElementGetPid(element, &pid) == .success && pid == expected && Apps.frontmost?.processIdentifier == pid
        },
        secureInput: { IsSecureEventInputEnabled() },
        app: { AXUIElementCreateApplication($0) },
        setTimeout: { AXUIElementSetMessagingTimeout($0, messagingTimeout) },
        focused: { element($0, kAXFocusedUIElementAttribute) },
        role: { string($0, kAXRoleAttribute) },
        subrole: { node in
            guard let sub = AXNode(node).read(AXNode.privacyKeys).flatMap(AXNode.maskSubrole) else { return .failed(.cannotComplete) }
            return .value(sub)
        },
        frame: { frame($0) },
        caret: { caretElement($0) },
        parent: { element($0, kAXParentAttribute) },
        childCount: { el in
            var n: CFIndex = 0
            let err = AXUIElementGetAttributeValueCount(el, kAXChildrenAttribute as CFString, &n)
            return AXRead(err, err == .success ? Int(n) : nil)
        },
        same: { CFEqual($0, $1) },
        onPage: rememberPage,
        emptyPage: { app in
            var pid: pid_t = 0
            if AXUIElementGetPid(app, &pid) == .success { enableManualAccessibility(pid: pid, force: true) }
        },
        children: { el in
            var v: CFTypeRef?
            let err = AXUIElementCopyAttributeValue(el, kAXChildrenAttribute as CFString, &v)
            guard err == .success else { return AXRead(err, nil) }
            guard let arr = v as? [AXUIElement] else { return .failed(.illegalArgument) }
            return .value(arr)
        },
        search: { searchTextFields($0) },
        now: { ProcessInfo.processInfo.systemUptime },
        window: { element($0, kAXWindowAttribute) })

    // MARK: - One web page

    /// What a check of one page found.
    public enum PageCheck: Equatable, Sendable {
        case clean  // no password field in the page
        case found(window: CGRect, page: CGRect, fields: [CGRect])
        case capped  // stopped at its limit: fields past it are not known
        case failed  // a read failed or timed out
    }

    /// Text fields at most: a search that returns this many may have more.
    static let searchLimit = 1000

    /// Search and fallback traversal have the same budget. Inspect every field,
    /// never its contents. A partial list cannot be used to redact a frame.
    static func checkPage<E>(_ page: E, _ ax: AXOps<E>, maxNodes: Int = 3000, deadline: Double = 0.3) -> PageCheck {
        let end = ax.now() + deadline
        ax.setTimeout(page)
        let walk: Bool
        var stack: [E]
        switch ax.search(page) {
        case .value(let fields):
            guard fields.count < searchLimit else { return .capped }
            stack = fields
            walk = false
        case .failed: return .failed
        case .absent:
            stack = [page]
            walk = true
        }
        var remaining = maxNodes, fields = [CGRect]()
        while let el = stack.popLast() {
            guard stack.count < remaining, ax.now() < end else { return .capped }
            remaining -= 1
            ax.setTimeout(el)
            switch classify(focus: .value(el), role: ax.role, subrole: ax.subrole, frame: ax.frame) {
            case .secure(let rect):
                fields.append(rect)
            case .none:
                guard walk else { continue }
                switch ax.children(el) {
                case .value(let kids):
                    guard kids.count <= remaining - stack.count else { return .capped }
                    stack += kids
                case .absent: break
                case .failed: return .failed
                }
            default: return .failed
            }
        }
        guard ax.now() < end else { return .capped }
        guard !fields.isEmpty else { return .clean }
        guard case .value(let win) = ax.window(page) else { return .failed }
        ax.setTimeout(win)
        guard case .value(let w) = ax.frame(win), case .value(let p) = ax.frame(page),
              valid(w), valid(p), w.intersects(p) else { return .failed }
        return ax.now() < end ? .found(window: w, page: p, fields: fields) : .capped
    }

    /// AXUIElementsForSearchPredicate with the text-field search key, from
    /// the start of the page. Absent when the browser does not support it.
    static func searchTextFields(_ page: AXUIElement) -> AXRead<[AXUIElement]> {
        let predicate: [String: Any] = [
            "AXSearchKey": "AXTextFieldSearchKey", "AXResultsLimit": searchLimit, "AXDirection": "AXDirectionNext",
            "AXVisibleOnly": false, "AXImmediateDescendantsOnly": false,
        ]
        var v: CFTypeRef?
        let err = AXUIElementCopyParameterizedAttributeValue(page, "AXUIElementsForSearchPredicate" as CFString,
                                                             predicate as CFDictionary, &v)
        switch err {
        case .success:
            guard let arr = v as? [AXUIElement] else { return .absent }  // an answer it cannot give: walk
            return .value(arr)
        case .parameterizedAttributeUnsupported, .attributeUnsupported, .illegalArgument, .noValue:
            return .absent
        default:
            return .failed(err)
        }
    }

    // Hash equality cannot establish that two AX elements are the same page.
    // Keep only the last one. A late job for a replaced page must fail.
    private static let pagesLock = NSLock()
    nonisolated(unsafe) private static var remembered: AXUIElement?
    nonisolated(unsafe) private static var pageID = 0

    static func rememberPage(_ page: AXUIElement) -> Int {
        pagesLock.withLock {
            if let remembered, CFEqual(remembered, page) { return pageID }
            remembered = page
            pageID &+= 1
            return pageID
        }
    }

    static func checkRememberedPage(_ id: Int) -> PageCheck {
        guard let page = pagesLock.withLock({ id == pageID ? remembered : nil }) else { return .failed }
        guard case .value("AXWebArea") = liveAX.role(page),
              case .value(let count) = liveAX.childCount(page), count > 0 else { return .failed }
        let result = checkPage(page, liveAX)
        return pagesLock.withLock { id == pageID ? result : .failed }
    }

    /// The live probe: the focused application's focus on the whole screen,
    /// the shared app's focus in Private mode, at most `focusWait` seconds.
    static func probeFocused(_ scope: Scope) -> FocusedField {
        prober.run(limit: focusWait) {
            switch scope {
            case .screen(let front): if let front { enableManualAccessibility(pid: front) }
            case .app(let pid): enableManualAccessibility(pid: pid)
            }
            return focusedField(scope, liveAX)
        }
    }

    /// The element at the start of a web area's selection (the caret):
    /// AXSelectedTextMarkerRange, then AXUIElementForTextMarker on its start.
    static func caretElement(_ area: AXUIElement) -> AXRead<AXUIElement> {
        var range: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(area, "AXSelectedTextMarkerRange" as CFString, &range)
        guard err == .success, let range else { return AXRead(err, nil) }
        guard CFGetTypeID(range) == AXTextMarkerRangeGetTypeID() else { return .failed(.illegalArgument) }
        let start = AXTextMarkerRangeCopyStartMarker(range as! AXTextMarkerRange)
        var el: CFTypeRef?
        let e2 = AXUIElementCopyParameterizedAttributeValue(area, "AXUIElementForTextMarker" as CFString, start, &el)
        guard e2 == .success, let el else { return AXRead(e2, nil) }
        guard CFGetTypeID(el) == AXUIElementGetTypeID() else { return .failed(.illegalArgument) }
        return .value(el as! AXUIElement)
    }

    static func element(_ el: AXUIElement, _ name: String) -> AXRead<AXUIElement> {
        var v: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(el, name as CFString, &v)
        guard err == .success, let v else { return AXRead(err, nil) }
        guard CFGetTypeID(v) == AXUIElementGetTypeID() else { return .failed(.illegalArgument) }
        return .value(v as! AXUIElement)
    }

    static func string(_ el: AXUIElement, _ name: String) -> AXRead<String> {
        var v: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(el, name as CFString, &v)
        guard err == .success else { return AXRead(err, nil) }
        guard let s = v as? String else { return .failed(.illegalArgument) }  // an unreadable role
        return .value(s)
    }

    static func frame(_ el: AXUIElement) -> AXRead<CGRect> {
        var p: CFTypeRef?, s: CFTypeRef?
        let pe = AXUIElementCopyAttributeValue(el, kAXPositionAttribute as CFString, &p)
        guard pe == .success else { return AXRead(pe, nil) }
        let se = AXUIElementCopyAttributeValue(el, kAXSizeAttribute as CFString, &s)
        guard se == .success else { return AXRead(se, nil) }
        guard let frame = AXNode.rect(p, s) else { return .failed(.illegalArgument) }
        return .value(frame)
    }

    // MARK: - The scan (best effort)

    /// Secure fields in `pid`'s windows: bounds only, never values. Every
    /// element gets the messaging timeout, and the walk stops at `maxNodes`
    /// or after `deadline` seconds, so a hung app cannot stall later scans.
    public struct Scan: Equatable, Sendable {
        public var rects: [CGRect]
        public var capped = false  // stopped at maxNodes or the deadline: fields past it are not found
    }

    static func scanSecure(pid: pid_t, maxNodes: Int = 1500, deadline: Double = 0.3) -> Scan {
        enableManualAccessibility(pid: pid)
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, messagingTimeout)
        let end = ProcessInfo.processInfo.systemUptime + deadline
        func late() -> Bool { ProcessInfo.processInfo.systemUptime >= end }
        func text(_ r: AXRead<String>) -> String { if case .value(let s) = r { return s }; return "" }
        var out = Scan(rects: [])
        // (element, role): the role is read when an element is pushed, so web
        // areas can go on top and be walked before their siblings.
        func tagged(_ els: [AXUIElement]) -> [(AXUIElement, String)] {
            var tagged: [(AXUIElement, String)] = []
            for el in els {
                if late() { out.capped = true; break }
                AXUIElementSetMessagingTimeout(el, messagingTimeout)
                tagged.append((el, text(string(el, kAXRoleAttribute))))
            }
            return tagged.filter { $0.1 != "AXWebArea" } + tagged.filter { $0.1 == "AXWebArea" }
        }
        var stack = tagged(elements(app, kAXWindowsAttribute))
        var seen = 0
        while let (el, role) = stack.popLast() {
            guard seen < maxNodes, !late() else { out.capped = true; break }
            seen += 1
            if ElementContext.isSecure(role: role, subrole: AXNode(el).subrole) {
                if case .value(let f) = frame(el), valid(f) { out.rects.append(f) }
                continue  // nothing under a password field is read
            }
            stack += tagged(elements(el, kAXChildrenAttribute))
        }
        return out
    }

    static func elements(_ el: AXUIElement, _ name: String) -> [AXUIElement] {
        var v: CFTypeRef?
        guard AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success, let arr = v as? [AXUIElement] else { return [] }
        return arr
    }

    // MARK: - Electron apps and Chromium browsers

    private static let manualLock = NSLock()
    nonisolated(unsafe) private static var manual = ManualLedger()
    /// Writes the flipped list in order, off the probe's lock.
    private static let saveQueue = DispatchQueue(label: "letitcook.manual-accessibility-save")
    /// Where the flipped list is kept, so a crash or a forced quit cannot
    /// leave apps changed: set back at the next launch. Set by the app; nil
    /// (tests, tools) keeps the list in memory only.
    nonisolated(unsafe) public static var manualStateFile: URL?

    /// What became of asking one process for the flag.
    enum FlagOutcome: Equatable {
        case flipped  // it was off and this app turned it on: ours to set back
        case alreadyOn  // another assistive app, or the user: not ours to turn off
        case failed  // the set failed: asked again later
    }

    /// Which processes (by process instance, not pid: a process that reuses a
    /// pid is asked again) were asked, skipped, refused the flag, or had it
    /// turned on by this app. Kept apart from AX so its rules are tested.
    struct ManualLedger {
        var asked = Set<ProcessIdentity>()
        /// Checked and not listed (not Electron, not a known Chromium browser).
        var skipped = Set<ProcessIdentity>()
        var failedAt: [ProcessIdentity: Double] = [:]
        /// Turned on by this app: set back when capture stops and when the app quits.
        var flipped: [ProcessIdentity] = []
        /// A process whose set failed is asked again after this many seconds.
        static let retryAfter = 2.0

        func due(_ id: ProcessIdentity, now: Double) -> Bool {
            guard !asked.contains(id) else { return false }
            return failedAt[id].map { now - $0 >= Self.retryAfter } ?? true
        }

        /// Record an answer. True when the flipped list changed.
        mutating func record(_ id: ProcessIdentity, _ outcome: FlagOutcome, now: Double) -> Bool {
            switch outcome {
            case .flipped, .alreadyOn:
                asked.insert(id)
                failedAt[id] = nil
                guard outcome == .flipped else { return false }
                flipped.append(id)
                return true
            case .failed:
                failedAt[id] = now
                return false
            }
        }
    }

    /// Chromium browsers by bundle id: like Electron apps, they build the
    /// accessibility tree of their web content only when asked.
    static let chromiumBrowsers: Set<String> = [
        "com.google.Chrome", "com.google.Chrome.beta", "com.google.Chrome.dev", "com.google.Chrome.canary",
        "org.chromium.Chromium",
        "com.microsoft.edgemac", "com.microsoft.edgemac.Beta", "com.microsoft.edgemac.Dev", "com.microsoft.edgemac.Canary",
        "com.brave.Browser", "com.brave.Browser.beta", "com.brave.Browser.nightly",
        "company.thebrowser.Browser",  // Arc
        "com.vivaldi.Vivaldi",
        "com.operasoftware.Opera", "com.operasoftware.OperaGX",
    ]

    /// Is this app asked for AXManualAccessibility: a Chromium browser, or an
    /// app built on Electron.
    static func wantsManualAccessibility(bundleID: String?, electron: Bool) -> Bool {
        electron || bundleID.map(chromiumBrowsers.contains) ?? false
    }

    /// Turn the flag on unless it already is.
    static func turnOn<E>(_ app: E, read: (E) -> AXRead<Bool>, set: (E) -> Bool) -> FlagOutcome {
        if case .value(true) = read(app) { return .alreadyOn }
        return set(app) ? .flipped : .failed
    }

    /// Electron apps and Chromium browsers build their accessibility tree only
    /// when asked, through AXManualAccessibility. That costs the app some
    /// memory and CPU while on, so the value is read first, set only when off,
    /// and set back afterwards (`restoreManualAccessibility`). Once per
    /// process, or again after `ManualLedger.retryAfter` when the set failed.
    /// (AXEnhancedUserInterface is never set: it changes window behaviour.)
    /// `force`: whatever the app (its focused page showed no content).
    static func enableManualAccessibility(pid: pid_t, force: Bool = false) {
        // Our own native UI never needs the Chromium flag or the lock below.
        guard pid != getpid() else { return }
        manualLock.lock()
        defer { manualLock.unlock() }
        let now = ProcessInfo.processInfo.systemUptime
        guard let id = ProcessIdentity.of(pid), manual.due(id, now: now) else { return }
        if !force {
            guard !manual.skipped.contains(id) else { return }
            let running = NSRunningApplication(processIdentifier: pid)
            let framework = running?.bundleURL?.appendingPathComponent("Contents/Frameworks/Electron Framework.framework")
            guard wantsManualAccessibility(bundleID: running?.bundleIdentifier,
                                           electron: framework.map { FileManager.default.fileExists(atPath: $0.path) } ?? false)
            else {
                manual.skipped.insert(id)
                return
            }
        }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, messagingTimeout)
        let outcome = turnOn(app, read: { el in
            var current: CFTypeRef?
            let err = AXUIElementCopyAttributeValue(el, manualAccessibility, &current)
            return AXRead(err, current as? Bool)
        }, set: { AXUIElementSetAttributeValue($0, manualAccessibility, kCFBooleanTrue) == .success })
        if manual.record(id, outcome, now: now), let file = manualStateFile {
            let list = manual.flipped
            saveQueue.async { saveFlipped(list, to: file) }  // enqueued in order; written off the lock
        }
    }

    /// Turn AXManualAccessibility back off in every process this app turned
    /// it on for, and forget them. Called when the session closes and when
    /// the app quits, never on a capture restart inside a session (a restart
    /// would race the next capture's check). Synchronous and under the lock,
    /// so no check interleaves. A process that restarted under the same pid
    /// is left alone. After a crash or SIGKILL of Let it Cook the saved list is
    /// set back at the next launch (`restoreAfterCrash`).
    public static func restoreManualAccessibility() {
        pagesLock.withLock { remembered = nil; pageID &+= 1 }
        manualLock.lock()
        for id in manual.flipped where ProcessIdentity.stillBound(id, current: ProcessIdentity.of(id.pid)) {
            let app = AXUIElementCreateApplication(id.pid)
            AXUIElementSetMessagingTimeout(app, messagingTimeout)
            AXUIElementSetAttributeValue(app, manualAccessibility, kCFBooleanFalse)
        }
        manual = ManualLedger()
        manualLock.unlock()
        // After any write still queued, and before returning: the app may be quitting.
        if let file = manualStateFile { saveQueue.sync { saveFlipped([], to: file) } }
    }

    /// The most rows the file keeps (the newest): enough for every app a
    /// session touches, small enough to read at launch.
    static let maxSavedRows = 64

    /// The flipped list on disk: [pid, start seconds, start microseconds]
    /// rows, the newest `maxSavedRows`; no file when empty.
    static func saveFlipped(_ ids: [ProcessIdentity], to file: URL) {
        guard !ids.isEmpty else {
            try? FileManager.default.removeItem(at: file)
            return
        }
        let rows = ids.suffix(maxSavedRows).map { [Int($0.pid), $0.startSec, $0.startUsec] }
        if let data = try? JSONEncoder().encode(rows) { try? data.write(to: file, options: .atomic) }
    }

    static func loadFlipped(from file: URL) -> [ProcessIdentity] {
        guard let data = try? Data(contentsOf: file), let rows = try? JSONDecoder().decode([[Int]].self, from: data) else { return [] }
        return rows.compactMap { r in
            r.count == 3 ? ProcessIdentity(pid: Int32(truncatingIfNeeded: r[0]), startSec: r[1], startUsec: r[2]) : nil
        }
    }

    /// At launch, before any capture: a previous run that crashed or was
    /// killed left these processes with AXManualAccessibility on. Each one
    /// still running as the same process instance is set back; the list is
    /// then forgotten.
    public static func restoreAfterCrash() {
        guard let file = manualStateFile else { return }
        restoreAfterCrash(file: file, current: { ProcessIdentity.of($0) }, setOff: { pid in
            let app = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(app, messagingTimeout)
            AXUIElementSetAttributeValue(app, manualAccessibility, kCFBooleanFalse)
        })
    }

    static func restoreAfterCrash(file: URL, current: (pid_t) -> ProcessIdentity?, setOff: (pid_t) -> Void) {
        for id in loadFlipped(from: file) where ProcessIdentity.stillBound(id, current: current(id.pid)) {
            setOff(id.pid)
        }
        try? FileManager.default.removeItem(at: file)
    }

    static let manualAccessibility = "AXManualAccessibility" as CFString
}

/// A hung app can occupy at most one worker per probe. The semaphore hands
/// off only this call's answer, even when an earlier call timed out.
final class Prober<Answer>: @unchecked Sendable {
    private let queue = DispatchQueue(label: "letitcook.secure-focus")
    private let available = DispatchSemaphore(value: 1)
    private let fallback: Answer
    private final class Box: @unchecked Sendable { var value: Answer? }

    init(_ fallback: Answer) { self.fallback = fallback }

    func run(limit: Double, _ work: @escaping () -> Answer) -> Answer {
        guard available.wait(timeout: .now()) == .success else { return fallback }
        let done = DispatchSemaphore(value: 0), box = Box()
        queue.async { [available] in
            box.value = work()
            available.signal()
            done.signal()
        }
        guard done.wait(timeout: .now() + limit) == .success else { return fallback }
        return box.value ?? fallback
    }
}
