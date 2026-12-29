import AppKit
import ApplicationServices
import Foundation
import LetItCookCore

/// Keep both identities on this Mac. A process can have several documents.
struct InputFocus: Equatable {
    enum Kind { case ordinary, text, password }
    let field, window: AXNode
    let kind: Kind

    static let keys = AXNode.roleKeys + [kAXWindowAttribute, kAXEnabledAttribute, "AXHidden"]

    static func identify(_ field: AXNode, _ attributes: AXNode.Attributes) -> Self? {
        guard let (role, sub) = AXNode.kind(attributes), role != "AXUnknown",
              AXNode.flag(attributes[kAXEnabledAttribute], default: true) == true,
              AXNode.flag(attributes["AXHidden"], default: false) == false,
              let window = try? field.link(attributes[kAXWindowAttribute]) else { return nil }
        let kind: Kind = AXSearch.isSecure(role: role, subrole: sub) ? .password : AXNode.textRoles.contains(role) ? .text : .ordinary
        return Self(field: field, window: window, kind: kind)
    }

    static func read(_ pid: pid_t) -> Self? {
        guard CredentialWindows.readable(pid) else { return nil }
        let ax = SecureFieldMask.liveAX, app = ax.app(pid)
        ax.setTimeout(app)
        guard let (window, top) = AXNode(app).focusedControl else { return nil }
        return resolve(top, in: window, read: { node in
            ax.setTimeout(node.element)
            return node.read(keys)
        }, web: { node in
            guard case .element(.value(let field)) = SecureFieldMask.webFocus(.value(node.element), ax) else { return nil }
            return AXNode(field)
        })
    }

    static func resolve(_ top: AXNode, in window: AXNode, read: (AXNode) -> AXNode.Attributes?, web: (AXNode) -> AXNode?) -> Self? {
        guard let data = read(top), let focus = identify(top, data), focus.window == window else { return nil }
        guard data[kAXRoleAttribute] as? String == "AXWebArea" else { return focus }
        guard let field = web(top), field != top, field.pid == top.pid, let inner = read(field),
              inner[kAXRoleAttribute] as? String != "AXWebArea", let child = identify(field, inner), child.window == window else { return nil }
        return child
    }

    func matches(_ approved: Self?, editOnly: Bool) -> Bool {
        if editOnly { return kind == .text && approved == nil }
        return kind == .password ? self == approved : approved == nil
    }

    /// A click may fall on a passive label inside a field.
    func contains(_ hit: AXNode?, parent: (AXNode) -> AXNode?) -> Bool {
        var item = hit
        for _ in 0..<4 {
            guard let node = item, node != window else { return false }
            if node == field { return true }
            item = parent(node)
        }
        return false
    }

    static func passiveParent(_ child: AXNode, _ data: AXNode.Attributes) -> AXNode? {
        guard let kind = AXNode.readableKind(data), ["AXStaticText", "AXImage", "AXGroup"].contains(kind.role) else { return nil }
        return try? child.link(data[kAXParentAttribute])
    }
}

/// What happened when one command ran.
public struct ExecOutcome: Sendable {
    static let staleTarget = refused("stale_target")
    static let interrupted = refused("action_unverified")

    /// Failures with no reported input route. Local notes never go on the wire.
    static func refused(_ reason: String, detail: String? = nil) -> Self {
        Self(ok: false, error: reason, via: "none", observed: detail.map { ["detail": $0] } ?? [:])
    }

    public var ok: Bool
    public var error: String?
    /// How it was done: "ax-press", "ax-focus", "ax-insert", "ax-value", "ax-confirm", "pid-events",
    /// "hid-events", "dry-run", "virtual", "noop".
    public var via: String
    /// Session-clock time when the OS event (or AX call) was issued.
    public var postedAt: Double?
    /// AX read-back and other facts for `computer.command.results.observed`.
    public var observed: [String: String]
    /// The OS events this command maps to (always filled, also in dry-run).
    public var planned: [OSEvent]
    /// Global point the companion should fly to, if any.
    public var cursor: CGPoint?
    /// For the user only (client log, pill), never sent to the brain: may
    /// name other apps, e.g. "Blocked by Slack".
    public var localNote: String?
    /// `point #N`: the element's frame now (global points), for the overlay.
    /// Local only, never sent.
    public var area: CGRect?

    public init(ok: Bool, error: String? = nil, via: String, postedAt: Double? = nil, observed: [String: String] = [:],
                planned: [OSEvent] = [], cursor: CGPoint? = nil)
    {
        self.ok = ok
        self.error = error
        self.via = via
        self.postedAt = postedAt
        self.observed = observed
        self.planned = planned
        self.cursor = cursor
    }

    public var observedJSON: JSONValue {
        var o: [String: JSONValue] = ["via": .string(via)]
        for (k, v) in observed where k != "pid" { o[k] = .string(v) }
        return .object(o)
    }
}

/// Runs parsed commands in one of three modes.
///
/// * dry-run: plans OS events, posts nothing.
/// * background: AX first (press, focus, insert text, confirm), else
///   `CGEventPostToPid` to the target app; the real pointer never moves.
/// * drive: real `CGEventPost` to the HID stream (moves the pointer).
///
/// Tracks held keys and buttons and releases them on stop, NACK or crash.
/// Every posted event carries `LetItCook.eventTag`.
public final class Executor {
    public var mode: InputMode
    /// App name or bundle id to aim background input at; nil = the app under the point.
    public var targetApp: String?
    public let poster: EventPoster
    public let clock: SessionClock
    /// Scoped to one command on the serial input queue. Releases bypass it.
    enum Interruption { case stopping, moved }
    var interruption: () -> Interruption? = { nil }
    /// A spoken gesture already resolved the window under the point.
    var pointPID: pid_t?
    /// Read the actual recipient just before a shortcut. A target change cancels it.
    var beforeShortcut: ((pid_t) -> Bool)?
    var inputFocus: (pid_t) -> InputFocus?
    var approvedPassword: InputFocus?
    var editOnly = false
    var interrupted: Bool { interruption() != nil }
    public private(set) var held = HeldState()
    /// Where the last posted pointer event went, and where the held mouse
    /// button went down (global points). A stop lets go there, not over
    /// whatever the pointer was dragged onto.
    var lastPoint: CGPoint?
    public private(set) var pressedAt: CGPoint?
    /// A freehand stroke can span multiple move commands.
    private var heldWindow: ((CGPoint) -> Bool)?
    /// Our own pid, never targeted.
    let ownPID = ProcessInfo.processInfo.processIdentifier
    /// Background keyboard recipient. A wheel event never takes keyboard focus.
    public private(set) var lastPID: pid_t?
    // A workspace reply can precede the running-apps list. An unresolved
    // open must never send its next keys to the window in front.
    private enum Launch { case app(NSRunningApplication), pending(String?) }
    private var launch: Launch?
    private var activatedName: String?
    var destinationApp: ProcessIdentity?
    var launchWait = 2.0
    /// Background mode tries AX before events. Off = always CGEventPostToPid.
    public var preferAX = true
    /// OS events actually posted (not planned), for proofs and tests.
    public private(set) var postedCount = 0
    /// Only the next command can use a verified background Cmd+A.
    private(set) var selectedAll: SelectedAll?
    private enum TextTarget {
        case click(CGPoint, AppWindow?)
        case focus(InputFocus)
    }
    private var textTarget: TextTarget?
    var inputWindow: (CGPoint, pid_t?) -> AppWindow? = { point, pid in
        AppWindow.visible(pid: pid).first { $0.pid != getpid() && $0.frame.contains(point) }
    }
    var inputBounds: (AXNode) -> CGRect? = { $0.frame }
    var inputHit: (InputFocus, CGPoint) -> Bool = { focus, point in
        let app = AXNode.application(pid: focus.field.pid)
        return app.limitShortcutWait() && focus.contains(app.element(at: point)) { child in
            guard child.limitShortcutWait(), let data = child.read(AXNode.roleKeys + [kAXParentAttribute]) else { return nil }
            return InputFocus.passiveParent(child, data)
        }
    }

    func clearTextTarget() {
        textTarget = nil
        selectedAll = nil
    }

    private func rememberClick(_ command: Command, at point: CGPoint?, pid: pid_t?) {
        guard let point, held.isEmpty else { return }
        switch command {
        case .click(_, _, .left, _), .double:
            textTarget = .click(point, inputWindow(point, pid))
        default: break
        }
    }

    private static func edits(_ key: String, flags: UInt64) -> Bool {
        key == "v" || key == "delete" || key == "forwarddelete" || key == "space" || key.count == 1 && flags & shortcutFlags == 0
    }

    /// A missed click can leave a perfectly valid field (such as the address bar) focused.
    /// Allow a short focus transition. Never repeat the click.
    private func afterClick(_ point: CGPoint, in window: AppWindow?, pid: pid_t) -> InputFocus? {
        guard let window, window.pid == pid else { return nil }
        let start = clock.now()
        // Skip elapsed slots instead of stacking a delay on top of each AX call.
        for ms in [0, 6, 19, 32, 45, 58, 71, 84] {
            guard !interrupted else { return nil }
            let wait = Double(ms) - clock.ms(since: start)
            if ms > 0, wait <= 0 { continue }
            if wait > 0 { axTypeSleep(useconds_t(wait * 1_000)) }
            guard !interrupted, clock.ms(since: start) < 100 else { return nil }
            if let focus = inputFocus(pid), inputBounds(focus.field)?.contains(point) == true {
                guard !interrupted, inputHit(focus, point), inputWindow(point, mode == .background ? pid : nil) == window,
                      inputFocus(pid) == focus, clock.ms(since: start) < 100 else { return nil }
                return focus
            }
        }
        return nil
    }

    /// Drive mode with a target app refuses clicks that would land on another
    /// app's window. Sessions set this from the capture mode: on in Private
    /// mode, off when the whole screen is shared (the agent may act on any window).
    public var restrictClicksToTarget = true
    /// Private Drive needs only the first window under a point. A drag
    /// checks both ends against one snapshot, so it asks for the full stack.
    public lazy var windowStack: (CGPoint?) -> [StackedWindow]? = { [unowned self] hit in
        guard let pid = self.appPID else { return nil }
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as NSArray? else { return [] }
        let own = OwnWindows.snapshot()
        return Self.clickStack(info, target: pid, own: self.ownPID, ownClickThrough: own.clickThrough, ownTakingClicks: own.takingClicks,
                               hit: hit, pointer: self.pointerLocation())
    }

    /// The windows a HID click can land on, front to back, from
    /// CGWindowListCopyWindowInfo rows (already front to back, all layers):
    /// floating panels, banners, the Dock, menus and popovers count like any
    /// window, so another app's on top of the target blocks the point. Rows
    /// with alpha 0 are dropped. Let it Cook's own windows are dropped only when
    /// they ignore mouse events (`ownClickThrough`, by window number), and
    /// the parts of those that still take clicks (`ownTakingClicks`, Quartz
    /// global points) go on top as blocking.
    static func clickStack(_ info: NSArray, target pid: pid_t, own: pid_t, ownClickThrough: Set<Int>, ownTakingClicks: [CGRect],
                           hit: CGPoint? = nil, pointer: @autoclosure () -> CGPoint? = nil,
                           path: (pid_t) -> String? = SecureFieldMask.processPath) -> [StackedWindow] {
        lazy var point = pointer()
        var out = ownTakingClicks.map {
            StackedWindow(x: $0.minX, y: $0.minY, w: $0.width, h: $0.height, isTarget: false, owner: "Let it Cook")
        }
        for item in info {
            guard let w = item as? NSDictionary else { break }
            if w[kCGWindowAlpha] as? Double == 0 { continue }
            // A malformed row cannot establish that a window below it is reachable.
            guard let r = AppWindow.rect(w, allowEmpty: true) else { break }
            if r.isEmpty || hit.map({ !r.contains($0) }) == true { continue }
            let id = w[kCGWindowNumber] as? CGWindowID ?? 0, owner = w[kCGWindowOwnerPID] as? pid_t
            if owner == own, ownClickThrough.contains(Int(id)) { continue }
            let name = w[kCGWindowOwnerName] as? String
            // macOS can list the pointer as a window. Never trust the process name alone.
            if (name == "Window Server" || name == "WindowServer"), let owner, owner > 0, owner != own,
               r.width <= 256, r.height <= 256, w[kCGWindowLayer] as? Int32 == CGWindowLevelForKey(.cursorWindow),
               let point, r.contains(point), SecureFieldMask.isSystemNonFocusOwner(name: name, pid: owner, path: path) { continue }
            out.append(StackedWindow(x: r.minX, y: r.minY, w: r.width, h: r.height,
                                     isTarget: owner == pid && owner != own && id != 0, owner: name, id: id))
            if hit != nil { break }
        }
        return out
    }
    /// The `off_target_window` error line for the brain, plus a note for the
    /// user only. Another app's name never goes to the brain or a model: the
    /// error says just "blocked by another app's window", and the owner's name
    /// (kCGWindowOwnerName; "Window Server" for the menu bar) goes into the
    /// local note for the client log and the pill.
    static func offTarget(app: String, blocker: StackedWindow?) -> (error: String, localNote: String?) {
        guard let blocker else {
            return ("off_target_window: that point is not on a visible part of \(app)'s windows (a gap or the border "
                + "around them); aim inside a visible part of the app", nil)
        }
        let name = blocker.owner.flatMap { $0.isEmpty ? nil : $0 }
        return ("off_target_window: blocked by another app's window", name.map { "Blocked by \($0)" } ?? "Blocked by another window")
    }

    /// The real pointer (Quartz points), where a press without a point lands.
    public var pointerLocation: () -> CGPoint? = { CGEvent(source: nil)?.location }

    /// The frontmost app's pid: where drive-mode key events land.
    public var frontmostPID: () -> pid_t? = { Apps.frontmost?.processIdentifier }
    /// Supplied only for a user-requested click on a verified shared document.
    var requestFront: ((ProcessIdentity, StackedWindow) -> Bool)?
    /// When installed, capture alone selects the process. No lookup by name
    /// while the app is starting, stopped or has been replaced.
    public var boundTarget: (() -> ProcessIdentity?)?
    /// The process instance is still the one running under its pid.
    public var targetAlive: (ProcessIdentity) -> Bool = { ProcessIdentity.stillBound($0, current: ProcessIdentity.of($0.pid)) }

    var capturedApp: ProcessIdentity? {
        guard let id = boundTarget?(), targetAlive(id) else { return nil }
        return id
    }

    var appPID: pid_t? {
        if boundTarget != nil { return capturedApp?.pid }
        return targetApp.flatMap { ScreenCapturer.targetProcess($0)?.processIdentifier }
    }

    func keyTarget() -> ProcessIdentity? {
        if let boundTarget { return boundTarget() }
        return appPID.flatMap { ProcessIdentity.of($0) }
    }

    struct TargetLeftFront: Error {}
    struct RefusedInput: Error { let message: String }
    static let sessionChordRefused = "bad_command: system chord (lock, log out or Force Quit) is never sent"
    static let appOnlyChordRefused = "bad_command: a system shortcut cannot be sent to a shared app or added by a keyboard layout"
    static let modifiedTypeRefused = "bad_command: text is not typed while cmd or control is held (it would run "
        + "shortcuts); release them first"
    /// Chords loginwindow handles even when posted to one process (control+cmd+q
    /// posted to one pid locked a Mac): refused in every acting mode.
    private static let sessionChords: [UInt64: Set<String>] = [
        Keys.flags(for: ["cmd", "control"]): ["q"],
        Keys.flags(for: ["cmd", "shift"]): ["q"],
        Keys.flags(for: ["cmd", "option"]): ["escape"],
        Keys.flags(for: ["cmd", "option", "shift"]): ["q", "escape"],
    ]
    private static let appOnlyChords: [UInt64: Set<String>] = [
        Keys.flags(for: ["cmd"]): ["space", "tab", "f5"],
        Keys.flags(for: ["cmd", "option"]): ["space", "d", "f5"],
        Keys.flags(for: ["cmd", "shift"]): ["tab", "3", "4", "5"],
        Keys.flags(for: ["cmd", "shift", "control"]): ["3", "4", "5"],
        Keys.flags(for: ["control"]): ["f2", "f3", "f8"],
    ]
    /// Each main key sees the same modifiers, even with another letter held.
    /// A layout can also add Shift or Option or place the character on a reserved physical key.
    static func refusedChord(_ keys: [String], appOnly: Bool, flags: UInt64 = 0, stroke: KeyStroke? = nil) -> String? {
        let names = keys.map { Keys.normalize($0) ?? $0 }
        let mask = (flags | Keys.flags(for: names)) & ~Keys.modifierFlags["fn"]!
        func hits(_ rules: [UInt64: Set<String>]) -> Bool {
            if rules[mask]?.isDisjoint(with: names) == false { return true }
            guard let stroke, let reserved = rules[mask | stroke.flags] else { return false }
            return !reserved.isDisjoint(with: names) || reserved.contains { Keys.codes[$0] == stroke.code }
        }
        if hits(sessionChords) { return sessionChordRefused }
        return appOnly && hits(appOnlyChords) ? appOnlyChordRefused : nil
    }
    /// Private Drive and Background restrict input to the selected app.
    var appOnlyInput: Bool { mode == .background || (mode == .drive && restrictClicksToTarget && (targetApp != nil || boundTarget != nil)) }
    /// cmd or control is down, so typed text would run shortcuts.
    var shortcutModifierHeld: Bool { Keys.flags(for: held.keys) & Self.shortcutFlags != 0 }
    static let shortcutFlags = (Keys.modifierFlags["cmd"] ?? 0) | (Keys.modifierFlags["control"] ?? 0)
    /// Drive keeps a held chord tied to the app that received its first key.
    private(set) var keyPID: pid_t?
    private var driveKeys: PostTarget?
    private func checkedFocus(_ target: PostTarget) -> InputFocus? {
        let pid: pid_t
        switch target {
        case .process(let receiver): pid = receiver
        case .system:
            guard let keyPID else { return nil }
            pid = keyPID
        }
        let candidate: InputFocus?
        switch textTarget {
        case .click(let point, let window): candidate = afterClick(point, in: window, pid: pid)
        case .focus(let expected): candidate = inputFocus(pid) == expected ? expected : nil
        case nil: candidate = inputFocus(pid)
        }
        textTarget = nil
        guard let focus = candidate, focus.matches(approvedPassword, editOnly: editOnly) else { return nil }
        // A system password panel can take input without becoming frontmost.
        if case .system = target, poster is CGEventPoster, SecureFieldMask.liveAX.secureInput() { return nil }
        return focus
    }
    static func isKey(_ e: OSEvent) -> Bool { e.kind == .keyDown || e.kind == .keyUp || e.kind == .unicode }
    static let keysOffTarget = "target_not_front: the shared app is not in front; keys would reach another app"
    static let targetChanged = "target_changed: the front app changed during input, stopped and released held keys"
    /// How long drive mode waits for the target to come forward after a click.
    public var frontmostWait: Double = 0.5
    /// Allow asynchronous accessibility trees time to report the write.
    /// After an attempted write, a timeout must never cause a second insertion.
    public var axTypeSettleTimeout: Double = 0.2
    var axTypeSleep: (useconds_t) -> Void = { usleep($0) }

    public init(mode: InputMode, targetApp: String? = nil, poster: EventPoster? = nil, clock: SessionClock = SessionClock()) {
        self.mode = mode
        self.targetApp = targetApp
        // Dry-run and Guide never get a poster that can reach the OS.
        self.poster = poster ?? (mode == .dryRun || mode == .guide ? RecordingPoster() : CGEventPoster())
        if self.poster is RecordingPoster {
            let token = AXNode.application(pid: .max)
            inputFocus = { _ in InputFocus(field: token, window: token, kind: .text) }
            inputWindow = { _, _ in nil }
            inputHit = { _, _ in false }
        } else { inputFocus = InputFocus.read }
        self.clock = clock
    }

    public var inputBackend: String {
        switch mode {
        case .dryRun, .guide: return "none"
        case .background: return "ax+pid"
        case .drive: return "cgevent"
        }
    }

    /// Guide mode's refusal, for every command that is not guide-safe.
    public static let guideRefusal = "guide_mode: Guide never acts; point, circle or say instead"

    // MARK: - Target resolution

    /// State reports on the main thread only read the current recipient.
    /// Only the serial input queue may wait for an app to finish launching.
    public func targetPID(at point: CGPoint?, waitForLaunch: Bool = false) -> pid_t? {
        if targetApp != nil || boundTarget != nil { return appPID }
        if let p = point { return Apps.pidAt(p, excluding: [ownPID]) }
        if let launch {
            let deadline = clock.now() + (waitForLaunch ? launchWait : 0)
            while !waitForLaunch || !interrupted {
                switch launch {
                case .app(let app):
                    guard !app.isTerminated else { return nil }
                    if app.isFinishedLaunching { return app.processIdentifier }
                case .pending(let path):
                    guard let path, waitForLaunch || lastPID != nil else { return nil }
                    if let pid = runningPID(path) {
                        guard pid > 0, pid != ownPID, lastPID == nil || pid == lastPID else { return nil }
                        return pid
                    }
                    if lastPID != nil { return nil }
                }
                if !waitForLaunch || clock.now() >= deadline || interrupted { break }
                usleep(20_000)
            }
            return nil
        }
        if let last = lastPID { return last }
        if let f = frontmostPID(), f != ownPID { return f }
        return nil
    }

    // MARK: - Execute

    /// Marks the time this executor acts, so nothing it posts can approve
    /// the confirmation pill.
    var injected = InjectedInput.shared

    public func execute(_ cmd: Command, mapping: Mapping?, browserOnly: Bool = false) -> ExecOutcome {
        execute(cmd, mapping: mapping, browserOnly: browserOnly, menu: nil)
    }

    func execute(_ cmd: Command, mapping: Mapping?, browserOnly: Bool, menu: (DocumentMenu, DocumentWindow)?,
                 input: InputFocus? = nil, settings: Bool = false) -> ExecOutcome {
        injected.begin()
        defer { injected.end() }
        let selection = selectedAll
        selectedAll = nil
        if textTarget != nil {
            switch cmd {
            case .type where input == nil, .wait, .inspect, .say, .note: break
            case .hold(let key) where Keys.isModifier(key) || Self.edits(key, flags: held.flags): break
            case .press(let keys):
                let flags = held.flags | Keys.flags(for: keys)
                if !Self.isSelectAll(keys, held: held) && !keys.contains(where: { Self.edits($0, flags: flags) }) { textTarget = nil }
            default: textTarget = nil
            }
        }
        if let (action, document) = menu {
            guard cmd == action.command, !browserOnly, held.isEmpty,
                  mode == .drive || mode == .background, targetApp == nil, boundTarget == nil else { return .staleTarget }
            return pressMenu(action, in: document.window)
        }
        // Guide never acts: refused before planning, so nothing is posted or held.
        if mode == .guide && !cmd.isGuideSafe {
            return .refused(Self.guideRefusal)
        }
        // Lock, log out and Force Quit chords: never, whatever the mode or the
        // path (AX, pid or HID), including keys held earlier. Where keys go only
        // to the shared app, no system shortcut either. Text typed while cmd or
        // control is held would be shortcuts too.
        if mode != .dryRun && mode != .guide {
            if approvedPassword != nil && !held.isEmpty {
                releaseAll()
                return .refused("input_focus_changed")
            }
            if (browserOnly || beforeShortcut != nil) && !held.isEmpty { return .staleTarget }
            if case .press(let keys) = cmd, let why = Self.refusedChord(held.keys + keys, appOnly: appOnlyInput) {
                return .refused(why)
            }
            if case .type = cmd, shortcutModifierHeld {
                return .refused(Self.modifiedTypeRefused)
            }
        }
        if cmd.element != nil {  // only executeElement acts on table ids
            return .refused("bad_command: element commands need an element table")
        }
        if case .open(let name) = cmd { return open(name, settings: settings) }
        // The picture travels with the wire command; the session calls copyPicture.
        if case .copyRegion = cmd { return copyPicture(nil) }
        var planHeld = held
        var planned: [OSEvent]
        do {
            planned = try EventPlanner.plan(cmd, mapping: mapping, held: &planHeld)
        } catch {
            return .refused("no_frame_mapping")
        }
        let cursor = cmd.point.flatMap { mapping?.globalPoint($0.x, $0.y) }
        if cmd.isShow {  // points and ink: the overlay draws them, in every mode
            return ExecOutcome(ok: true, via: "overlay", postedAt: clock.now(), cursor: cursor)
        }
        switch mode {
        case .guide:
            // Only guide-safe commands get here, and they plan no input
            // (a wait plans a sleep, which the session runs off this queue).
            return ExecOutcome(ok: true, via: "noop", postedAt: clock.now(), cursor: cursor)
        case .dryRun:
            held = planHeld
            for e in planned { try? poster.post(e, to: .system) }
            return ExecOutcome(ok: true, via: cmd.isMutating || cursor != nil ? "dry-run" : "noop", postedAt: clock.now(),
                               planned: planned, cursor: cursor)
        case .drive:
            func refuse(_ reason: String, note: String? = nil) -> ExecOutcome {
                var out = ExecOutcome(ok: false, error: reason, via: "none", planned: planned, cursor: cursor)
                out.localNote = note
                return out
            }
            var beforePress: ((CGPoint) -> Bool)?
            if appOnlyInput, planned.contains(where: { $0.kind == .mouseDown || $0.kind == .scroll }) {
                var hit = cursor
                if planned.first?.kind == .mouseDown, planned[0].x == nil {
                    // The service assessed the last move. Allow pixel rounding, not a different destination.
                    guard let pointer = pointerLocation() else { return .staleTarget }
                    let p = lastPoint ?? pointer
                    guard abs(p.x - pointer.x) <= 1, abs(p.y - pointer.y) <= 1 else { return .staleTarget }
                    hit = p
                    planned[0].x = p.x
                    planned[0].y = p.y
                }
                let app = capturedApp
                guard boundTarget == nil || app != nil, let stack = windowStack(cmd.verb == "drag" ? nil : hit) else {
                    return refuse("no_target_app")
                }
                if let off = CaptureSource.offTarget(planned, stack: stack) {
                    let msg = Self.offTarget(app: targetApp ?? "the target app", blocker: off.blocker)
                    return refuse(msg.error, note: msg.localNote)
                }
                let requiresFront = app != nil && planned.contains { $0.kind == .mouseDown }
                let matches = { [unowned self] (p: CGPoint) in
                    guard let top = self.windowStack(p)?.first(where: { $0.contains(p.x, p.y) }), top.isTarget,
                          self.capturedApp == app, !requiresFront || self.frontmostPID() == app?.pid else { return false }
                    return top == stack.first(where: { $0.contains(p.x, p.y) })
                }
                // A background window can consume the first mouse down just to become active.
                if requiresFront, let app, frontmostPID() != app.pid {
                    guard held.isEmpty, let hit, let top = stack.first(where: { $0.contains(hit.x, hit.y) }), !interrupted,
                          requestFront?(app, top) == true, waitFrontmost(app.pid), matches(hit) else {
                        return refuse("target_not_front: bring the shared window forward and try again")
                    }
                }
                beforePress = matches
            }
            // A new action may follow an app switch. A chord or a single
            // text insertion must keep one recipient across all its chunks.
            var keyGuard: (() -> Bool)?
            if planned.contains(where: { $0.kind == .keyDown || $0.kind == .unicode }) {
                if appOnlyInput {
                    guard let target = keyTarget() else {
                        releaseAll()  // keys an earlier `hold` line left down
                        return refuse("no_target_app")
                    }
                    // A click just before may still be bringing it forward: wait
                    // for the first key only, never once anything was typed.
                    guard waitFrontmost(target.pid), targetAlive(target) else {
                        releaseAll()
                        return refuse(Self.keysOffTarget)
                    }
                    keyGuard = { [unowned self] in self.frontmostPID() == target.pid && self.targetAlive(target) }
                    keyPID = target.pid
                } else {
                    guard let pid = frontmostPID(), pid > 0, held.keys.isEmpty || keyPID == pid else {
                        releaseAll()
                        return .staleTarget
                    }
                    keyPID = pid
                    keyGuard = { [unowned self] in self.frontmostPID() == pid }
                }
                // Bypass system panels for approved passwords, including any later releases.
                driveKeys = appOnlyInput || approvedPassword != nil ? keyPID.map { .process($0) } : nil
                if let failure = checkShortcut(keyPID, browserOnly) { return failure }
            }
            let keysTo = driveKeys  // Private keys bypass system panels. Releases follow the same route.
            rememberClick(cmd, at: cursor, pid: nil)
            let t = clock.now()
            do {
                try postAll(planned, to: .system, keysTo: keysTo, beforeKey: keyGuard, beforePress: beforePress, input: input)
            } catch is TargetLeftFront {
                return ExecOutcome(ok: false, error: Self.targetChanged, via: keysTo != nil ? "pid-events" : "hid-events",
                                   postedAt: t, planned: planned, cursor: cursor)
            } catch let refused as RefusedInput {
                return refuse(refused.message)
            } catch {
                return ExecOutcome(ok: false, error: "\(error)", via: "hid-events", planned: planned, cursor: cursor)
            }
            // Keys posted to the shared app's process are not HID events.
            let via = planned.isEmpty ? "noop"
                : keysTo != nil && planned.allSatisfy({ Self.isKey($0) || $0.kind == .sleep }) ? "pid-events" : "hid-events"
            return ExecOutcome(ok: true, via: via, postedAt: t, planned: planned, cursor: cursor)
        case .background:
            do { return try background(cmd, planned: planned, cursor: cursor, selection: selection, browserOnly: browserOnly, input: input) }
            catch { return .refused("off_target_element") }
        }
    }

    /// `beforeKey`: checked before each key down and unicode chunk; false
    /// stops the batch (held keys are released) with `TargetLeftFront`.
    /// `keysTo`: where key and unicode events go instead of `target`
    /// (Private Drive: the shared app's pid).
    func postAll(_ evs: [OSEvent], to target: PostTarget, keysTo: PostTarget? = nil, beforeKey: (() -> Bool)? = nil,
                 beforePress: ((CGPoint) -> Bool)? = nil, input: InputFocus? = nil) throws {
        var sentInput = false
        var insertion = input
        do {
            for e in evs {
                // Lock, log out and Force Quit chords reach loginwindow even when
                // posted to one process: never, in any acting mode, however the
                // keys were held. Nor system shortcuts where keys stay in the
                // app, nor text while cmd or control is down.
                if e.kind == .keyDown, let key = e.key, let why = Self.refusedChord(held.keys + [key], appOnly: appOnlyInput) {
                    throw RefusedInput(message: why)
                }
                if e.kind == .unicode, shortcutModifierHeld || e.flags & Self.shortcutFlags != 0 {
                    throw RefusedInput(message: Self.modifiedTypeRefused)
                }
                // A prompt or a previous chunk can have moved focus within the same app.
                let key = e.key ?? ""
                let selecting = key == "a" && textTarget != nil && e.flags & Self.shortcutFlags != 0
                if e.kind == .unicode || e.kind == .keyDown && (key == "return" || Self.edits(key, flags: e.flags)
                    || selecting || input != nil && !Keys.isModifier(key)) {
                    guard let focus = checkedFocus(keysTo ?? target),
                          e.kind != .unicode || focus.kind != .ordinary, insertion == nil || insertion == focus else {
                        throw RefusedInput(message: sentInput ? "action_unverified" : "input_focus_changed")
                    }
                    if e.kind == .unicode { insertion = focus }
                    if selecting { textTarget = .focus(focus) }
                    sentInput = true
                }
                // The AX read may outlast a foreground change.
                if let beforeKey, e.kind == .keyDown || e.kind == .unicode, !beforeKey() { throw TargetLeftFront() }
                let at = e.x.flatMap { x in e.y.map { CGPoint(x: x, y: $0) } }
                // Hover can open a panel. Check each press, wheel and drop after moving.
                if let beforePress, let at, e.kind == .mouseDown || e.kind == .scroll || e.kind == .mouseUp && pressedAt != at {
                    guard beforePress(at) else { throw RefusedInput(message: sentInput ? "action_unverified" : "stale_target") }
                    sentInput = true
                }
                if beforePress == nil, let heldWindow, e.kind == .mouseDrag || e.kind == .mouseUp,
                   let p = at ?? lastPoint, p != pressedAt, !heldWindow(p) { throw RefusedInput(message: "action_unverified") }
                guard !interrupted else { throw RefusedInput(message: "action_unverified") }
                try poster.post(e, to: Self.isKey(e) ? keysTo ?? target : target)
                if e.kind != .sleep { postedCount += 1 }
                // Track only events actually posted, including partial chords and drags.
                switch e.kind {
                case .keyDown:
                    if let key = e.key, !held.keys.contains(key) { held.keys.append(key) }
                case .keyUp: held.keys.removeAll { $0 == e.key }
                case .mouseDown:
                    held.button = e.button
                    heldWindow = beforePress
                    pressedAt = at ?? lastPoint  // `hold mouse` goes down where the last move left the pointer
                case .mouseUp:
                    held.button = nil
                    heldWindow = nil
                    pressedAt = nil
                default: break
                }
                if let at { lastPoint = at }
            }
        } catch {
            // A stop already queues releaseAll and reports its keys to the service.
            if interruption() != .stopping { releaseAll() }
            throw error
        }
    }

    func background(_ cmd: Command, planned: [OSEvent], cursor: CGPoint?,
                    selection: SelectedAll?, browserOnly: Bool, input: InputFocus?) throws -> ExecOutcome {
        func fail(_ why: String) -> ExecOutcome { ExecOutcome(ok: false, error: why, via: "none", planned: planned, cursor: cursor) }

        switch cmd {
        case .say, .done, .note, .taskAdd, .taskActivate, .taskDone:
            return ExecOutcome(ok: true, via: "noop", postedAt: clock.now(), planned: planned)
        case .wait(let ms):
            // Local CLI only. A wait can last ten seconds with a modifier held.
            let end = clock.now() + Double(ms) / 1_000
            while true {
                guard !interrupted else { return .interrupted }
                let remaining = end - clock.now()
                if remaining <= 0 { break }
                Thread.sleep(forTimeInterval: min(0.02, remaining))
            }
            return ExecOutcome(ok: true, via: "noop", postedAt: clock.now(), planned: planned)
        case .inspect:
            guard let p = cursor, let pid = targetPID(at: p) else { return fail("no_target_app") }
            let node = try AXNode.application(pid: pid).hit(at: p, refine: false)
            return ExecOutcome(ok: true, via: "ax-read", postedAt: clock.now(), observed: node?.summary ?? [:], planned: planned, cursor: cursor)
        default:
            break
        }

        guard let pid = pointPID ?? targetPID(at: cursor, waitForLaunch: cursor == nil) else { return fail("no_target_app") }
        if let failure = checkShortcut(pid, browserOnly) { return failure }
        if !held.isEmpty && lastPID != pid {
            releaseAll()
            return fail("target_changed")
        }
        if cmd.verb != "scroll" {
            if cursor != nil { launch = nil }
            lastPID = pid
        }
        if let selection, case .type(let text) = cmd {
            guard approvedPassword == nil else { return fail("input_focus_changed") }
            return replaceSelection(selection, text: text, pid: pid, requested: nil, planned: planned)
        }
        // AXPress, AXConfirm and AXCancel cannot express held modifiers.
        var expected = input
        switch preferAX && input == nil ? cmd : .wait(ms: 0) {
        case .click(_, _, .left, 1) where held.isEmpty:
            let app = AXNode.application(pid: pid)
            if let p = cursor, let hit = try app.hit(at: p, refine: true),
               let out = try axClick(hit, app: app, planned: planned, cursor: p) {
                return out
            }
        case .type(let text):
            guard let focus = checkedFocus(.process(pid)), focus.kind != .ordinary else { return fail("input_focus_changed") }
            let field = AXTextField.live(focus)
            if let out = axType(text, field: field, planned: planned, current: { inputFocus(pid) == focus }) { return out }
            expected = focus
        case .press(let keys) where Self.isSelectAll(keys, held: held):
            guard let focus = checkedFocus(.process(pid)) else { return fail("input_focus_changed") }
            if focus.kind == .text {
                guard let process = ProcessIdentity.of(pid) else { return fail("stale_target") }
                return selectAll(field: .live(focus), pid: pid, planned: planned) { [inputFocus] requested in
                    (requested == nil || requested == focus.field) && ProcessIdentity.stillBound(process, current: ProcessIdentity.of(pid))
                        && inputFocus(pid) == focus
                }
            }
            expected = focus
        case .press(["return"]) where held.isEmpty:
            guard let focus = checkedFocus(.process(pid)) else { return fail("input_focus_changed") }
            if focus.field.actions.contains(kAXConfirmAction) {
                guard inputFocus(pid) == focus else { return fail("input_focus_changed") }
                return axAction(focus.field.perform(kAXConfirmAction), via: "ax-confirm", planned: planned)
            }
            expected = focus
        case .press(["escape"]) where held.isEmpty:
            let app = AXNode.application(pid: pid)
            if let field = try app.related(kAXFocusedUIElementAttribute), field.actions.contains(kAXCancelAction) {
                guard inputFocus(pid)?.field == field else { return .staleTarget }
                return axAction(field.perform(kAXCancelAction), via: "ax-confirm", planned: planned)
            }
        default:
            break
        }

        // Fallback: events to the process; the real pointer stays put.
        rememberClick(cmd, at: cursor, pid: pid)
        let t = clock.now(), before = postedCount
        do {
            let guardLaunch: (() -> Bool)? = launch == nil ? nil : { [unowned self] in self.targetPID(at: nil) == pid }
            try postAll(planned, to: .process(pid), beforeKey: guardLaunch, input: expected)
        } catch PostError.windowChanged where postedCount != before {
            return ExecOutcome(ok: false, error: "action_unverified", via: "pid-events", postedAt: t, planned: planned, cursor: cursor)
        } catch is TargetLeftFront {
            return fail("target_changed")
        } catch let refused as RefusedInput {
            return fail(refused.message)
        } catch {
            return fail("\(error)")
        }
        return ExecOutcome(ok: true, via: planned.isEmpty ? "noop" : "pid-events", postedAt: t,
                           observed: ["pid": String(pid)], planned: planned, cursor: cursor)
    }

    /// An advertised AX action can time out after the target handled it.
    /// Once attempted, never fall through to a second click or keystroke.
    func axAction(_ perform: @autoclosure () -> Bool, via: String = "ax-press", planned: [OSEvent] = [], cursor: CGPoint? = nil,
                  failure: String = "action_unverified") -> ExecOutcome {
        guard !interrupted else { return .interrupted }
        let t = clock.now()
        guard perform() else { return .refused(failure) }
        return ExecOutcome(ok: true, via: via, postedAt: t, planned: planned, cursor: cursor)
    }

    private func axFocus(_ node: AXNode, app: AXNode, planned: [OSEvent] = [], cursor: CGPoint?) -> ExecOutcome? {
        guard node.isSettable(kAXFocusedAttribute) else { return nil }
        let out = axAction(node.set(kAXFocusedAttribute, kCFBooleanTrue), via: "ax-focus", planned: planned, cursor: cursor)
        guard out.ok else { return out }
        guard let focus = inputFocus(app.pid), focus.field == node else { return .interrupted }
        textTarget = .focus(focus)
        return out
    }

    /// Press a button-like element, or focus a text element.
    func axClick(_ hit: AXNode, app: AXNode, planned: [OSEvent], cursor: CGPoint) throws -> ExecOutcome? {
        var node = try app.owned(hit)
        for depth in 0..<4 {
            guard let n = node else { break }
            let role = n.role
            if AXNode.textRoles.contains(role) { return axFocus(n, app: app, planned: planned, cursor: cursor) }
            if AXNode.pressRoles.contains(role), n.actions.contains(kAXPressAction) {
                return axAction(n.perform(kAXPressAction), planned: planned, cursor: cursor)
            }
            if depth < 3 { node = try n.related(kAXParentAttribute) }
        }
        return nil
    }

    struct AXTextField {
        typealias Draft = (value: String, range: NSRange?)
        var isSecure = false
        var read: () -> Draft?
        var isSettable: (String) -> Bool
        var set: (String, String) -> Bool
        var setRange: (NSRange) -> Bool = { _ in false }

        /// Ask for the draft and caret together so they describe the same edit.
        static let keys = InputFocus.keys + [kAXValueAttribute, kAXSelectedTextRangeAttribute]
        static func draft(_ target: InputFocus, _ read: ([String]) -> AXNode.Attributes?) -> Draft? {
            guard target.kind == .text, let data = read(keys), InputFocus.identify(target.field, data) == target,
                  let value = AXNode.text(data[kAXValueAttribute]) else { return nil }
            var r = CFRange()
            guard let raw = data[kAXSelectedTextRangeAttribute], CFGetTypeID(raw) == AXValueGetTypeID(),
                  AXValueGetType(raw as! AXValue) == .cfRange, AXValueGetValue(raw as! AXValue, .cfRange, &r) else { return (value, nil) }
            return (value, NSRange(location: r.location, length: r.length))
        }

        static func live(_ target: InputFocus) -> Self {
            let node = target.field
            return Self(isSecure: target.kind == .password, read: { draft(target, node.read) }, isSettable: node.isSettable,
                        set: { node.set($0, $1 as CFString) }, setRange: { range in
                var r = CFRange(location: range.location, length: range.length)
                guard let value = AXValueCreate(.cfRange, &r) else { return false }
                return node.set(kAXSelectedTextRangeAttribute, value)
            })
        }
    }

    struct SelectedAll {
        let pid: pid_t
        let field: AXTextField
        let matchesFocus: (AXNode?) -> Bool
        let range: NSRange
        let valueHash: Int  // detect edits without retaining the field's text
    }

    static func isSelectAll(_ keys: [String], held: HeldState) -> Bool {
        held.isEmpty && keys.count == 2 && keys.contains("a") && (keys.contains("cmd") || keys.contains("rightcmd"))
    }

    /// A background app can ignore posted shortcuts. Verify the selection
    /// in the field before acknowledging Cmd+A.
    func selectAll(field: AXTextField, pid: pid_t, planned: [OSEvent], matchesFocus: @escaping (AXNode?) -> Bool) -> ExecOutcome {
        selectedAll = nil
        let t = clock.now()
        guard !field.isSecure, matchesFocus(nil), let value = field.read()?.value else {
            return .staleTarget
        }
        let range = NSRange(location: 0, length: value.utf16.count)
        guard field.isSettable(kAXSelectedTextRangeAttribute), matchesFocus(nil), !interrupted,
              field.setRange(range), let after = field.read(), after.range == range, after.value.utf8.elementsEqual(value.utf8),
              matchesFocus(nil) else {
            return .refused("selection_unverified")
        }
        selectedAll = SelectedAll(pid: pid, field: field, matchesFocus: matchesFocus, range: range, valueHash: value.hashValue)
        return ExecOutcome(ok: true, via: "ax-select-all", postedAt: t, planned: planned)
    }

    /// Refocusing can collapse the selection. Replace in place and check the
    /// whole result, even when the original text already matched.
    func replaceSelection(_ selection: SelectedAll, text: String, pid: pid_t, requested: AXNode?, planned: [OSEvent]) -> ExecOutcome {
        let field = selection.field
        guard mode == .background, preferAX, held.isEmpty, selection.pid == pid, selection.matchesFocus(requested),
              let draft = field.read(), draft.range == selection.range, draft.value.utf16.count == selection.range.length,
              draft.value.hashValue == selection.valueHash else {
            return .staleTarget
        }
        return write(text, expected: text, field: field, planned: planned, before: draft,
                     failure: "replacement_unverified", current: { selection.matchesFocus(requested) })
            ?? .refused("replacement_unverified")
    }

    static func normalizeAXText(_ s: String) -> String {
        s.replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
            .replacingOccurrences(of: "\u{00A0}", with: " ")
    }

    /// nil means no AX write was attempted. After calling a setter, even a
    /// timeout or stale read-back cannot prove the app did not receive it.
    private func write(_ text: String, expected: String, field: AXTextField, planned: [OSEvent],
                       before: AXTextField.Draft? = nil, emptyBlock: Bool = false, failure: String = "input_unverified",
                       exact: Bool = false, current: () -> Bool) -> ExecOutcome? {
        guard let attr = [kAXSelectedTextAttribute, kAXValueAttribute].first(where: field.isSettable) else { return nil }
        let insert = attr == kAXSelectedTextAttribute
        if field.isSecure && !insert { return nil }
        // Focusing a search field can start autofill. Check its contents last.
        if exact && !current() { return .staleTarget }
        if let before {
            guard let now = field.read(), now.range == before.range, now.value.utf8.elementsEqual(before.value.utf8) else { return .staleTarget }
        }
        if !exact && !current() { return .staleTarget }
        guard !interrupted else { return .interrupted }
        let t = clock.now()
        if field.set(attr, insert ? text : expected) {
            var result = ExecOutcome(ok: true, via: insert ? "ax-insert" : "ax-value", postedAt: t, planned: planned)
            if field.isSecure { return result }
            lazy var normalized = Self.normalizeAXText(expected)
            let polls = max(0, Int((axTypeSettleTimeout * 100).rounded()))
            for attempt in 0...polls {
                guard !interrupted else { return .interrupted }
                if attempt > 0 { axTypeSleep(10_000) }
                guard let after = field.read()?.value else { continue }
                if exact {
                    guard after.utf8.elementsEqual(expected.utf8) else { continue }
                    guard current(), !interrupted else { return .interrupted }
                    result.observed["field"] = "matched"
                    return result
                }
                if after == expected { return result }
                let actual = Self.normalizeAXText(after)
                if actual == normalized || (emptyBlock && actual == normalized + "\n") { return result }
            }
        }
        return ExecOutcome(ok: false, error: failure, via: "none", planned: planned)
    }

    /// A named field was empty during review. Never append to a newer draft or fall back to keys.
    func fillEmpty(_ text: String, field: AXTextField, current: () -> Bool) -> ExecOutcome {
        guard !text.isEmpty, !field.isSecure, let draft = field.read(), draft.value.isEmpty,
              draft.range == nil || draft.range == NSRange(location: 0, length: 0) else { return .staleTarget }
        return write(text, expected: text, field: field, planned: [], before: draft, exact: true, current: current) ?? .staleTarget
    }

    func axType(_ text: String, field: AXTextField, planned: [OSEvent], current: () -> Bool = { true }) -> ExecOutcome? {
        guard !text.isEmpty else { return nil }
        if field.isSecure { return write(text, expected: text, field: field, planned: planned, current: current) }
        guard let draft = field.read() else { return nil }
        let before = draft.value
        // Chromium can expose an empty editable block as a lone newline.
        let emptyBlock = (before == "\n" || before == "\r\n") && !text.hasPrefix("\n")
        var expected = text
        if !before.isEmpty && !emptyBlock {
            // AX ranges count UTF-16 code units. Never split an emoji or
            // replace a draft based on an unavailable or invalid selection.
            guard let selection = draft.range else { return nil }
            let length = before.utf16.count
            guard (0...length).contains(selection.location), (0...(length - selection.location)).contains(selection.length),
                  let range = Range(selection, in: before), range.lowerBound.samePosition(in: before) != nil,
                  range.upperBound.samePosition(in: before) != nil else { return .staleTarget }
            expected = before.replacingCharacters(in: range, with: text)
        }
        return write(text, expected: expected, field: field, planned: planned, before: draft, emptyBlock: emptyBlock, current: current)
    }

    // MARK: - open "name"

    /// Resolve an exact local target before asking the workspace to open it.
    public var resolveOpen: (String) -> OpenTarget? = { name in
        ApplicationNames.installed(name) { Apps.find($0)?.bundleURL }
    }

    /// Opens the app (NSWorkspace) or the folder (in Finder). `activate`:
    /// bring it forward (drive); background opens without taking focus.
    /// Returns an error string or nil. Replaceable in tests.
    public lazy var performOpen: (OpenTarget, Bool) -> String? = { [weak self] target, activate in
        guard let self else { return "open_failed" }
        let ws = NSWorkspace.shared
        let cfg = NSWorkspace.OpenConfiguration()
        cfg.activates = activate
        let done = DispatchSemaphore(value: 0)
        var failed = false, opened: NSRunningApplication?
        let finish: (NSRunningApplication?, Error?) -> Void = { app, error in
            opened = app
            failed = error != nil
            done.signal()
        }
        switch target {
        case .settings(let pane):
            ws.open([pane.url], withApplicationAt: SettingsPane.app, configuration: cfg, completionHandler: finish)
        case .link(let url, let browser):
            if let browser {
                ws.open([url], withApplicationAt: browser, configuration: cfg, completionHandler: finish)
            } else {
                ws.open(url, configuration: cfg, completionHandler: finish)
            }
        case .app(let path):
            ws.openApplication(at: URL(fileURLWithPath: path), configuration: cfg, completionHandler: finish)
        case .folder(let path):
            // Finder, never the folder's default handler: a folder only ever shows in Finder.
            guard let finder = ws.urlForApplication(withBundleIdentifier: "com.apple.finder"), !self.interrupted else { return "open_failed" }
            ws.open([URL(fileURLWithPath: path, isDirectory: true)], withApplicationAt: finder, configuration: cfg, completionHandler: finish)
        }
        let deadline = DispatchTime.now() + 5
        while done.wait(timeout: .now() + .milliseconds(20)) == .timedOut {
            if self.interrupted || .now() >= deadline { return "open_timeout" }
        }
        if failed { return "open_failed" }
        if case .folder = target { return nil }
        guard let opened else {
            if case .link(let url, _) = target, url.scheme?.lowercased() == "mailto" { return nil }
            return "action_unverified"
        }
        let pid = opened.processIdentifier
        if case .settings = target {
            guard opened.bundleIdentifier == SettingsPane.bundleID,
                  self.confirmLaunch(path: SettingsPane.app.path, bundle: opened.bundleURL, pid: pid, activate: activate),
                  let id = ProcessIdentity.of(pid), !opened.isTerminated else { return "action_unverified" }
            self.destinationApp = id
        } else if case .app(let path) = target {
            guard self.confirmLaunch(path: path, bundle: opened.bundleURL, pid: pid, activate: activate),
                  !opened.isTerminated else { return "action_unverified" }
            if activate { self.activatedName = opened.localizedName }
        } else if case .link(let url, let browser) = target, url.scheme?.lowercased() != "mailto" {
            guard pid > 0, pid != self.ownPID, let id = ProcessIdentity.of(pid), let path = self.browserURL(pid),
                  browser == nil || path == browser, opened.bundleURL?.resolvingSymlinksInPath() == path,
                  !opened.isTerminated, self.boundTarget == nil || self.capturedApp == id else { return "action_unverified" }
            self.destinationApp = id
        } else if !activate && (pid <= 0 || pid == self.ownPID || opened.isTerminated) {
            return "no_target_app"
        }
        if !activate { self.launch = .app(opened) }
        return nil
    }

    /// Workspace can finish before the app comes to the front. Only wait on the input queue.
    func confirmLaunch(path: String, bundle: URL?, pid: pid_t, activate: Bool) -> Bool {
        guard pid > 0, pid != ownPID,
              bundle?.resolvingSymlinksInPath().path == URL(fileURLWithPath: path).resolvingSymlinksInPath().path,
              !interrupted, !activate || waitFrontmost(pid, timeout: launchWait) else { return false }
        return !interrupted && (boundTarget == nil || capturedApp?.pid == pid)
    }

    /// Query the process chosen for input. Safari's Applications entry can be
    /// a symlink to a system volume. Launch Services reports the resolved path.
    var browserURL: (pid_t) -> URL? = { pid in
        guard let bundle = NSRunningApplication(processIdentifier: pid)?.bundleURL else { return nil }
        return registeredBrowser(bundle)
    }

    private func checkShortcut(_ pid: pid_t?, _ browserOnly: Bool) -> ExecOutcome? {
        guard browserOnly || beforeShortcut != nil else { return nil }
        guard let pid else { return .staleTarget }
        let allowed = !browserOnly || browserURL(pid) != nil
        if allowed, beforeShortcut?(pid) == false { return .staleTarget }
        // The lookup can outlast a foreground change. No keys have been posted yet.
        if let reason = interruption() { return reason == .moved ? .staleTarget : .interrupted }
        guard (mode == .drive ? frontmostPID() : targetPID(at: nil)) == pid else { return .staleTarget }
        return allowed ? nil : .refused("not_browser")
    }

    static func registeredBrowser(_ bundle: URL,
                                  handlers: (URL) -> [URL] = NSWorkspace.shared.urlsForApplications(toOpen:)) -> URL? {
        let app = bundle.resolvingSymlinksInPath()
        for scheme in ["https", "http"] {
            guard let sample = URL(string: "\(scheme)://example.com"),
                  handlers(sample).contains(where: { $0.resolvingSymlinksInPath().path == app.path }) else { return nil }
        }
        return app
    }

    public var defaultHandler: (URL) -> URL? = { NSWorkspace.shared.urlForApplication(toOpen: $0) }

    /// With a target app, `open` may only bring that app forward.
    func isTargetApp(_ path: String) -> Bool {
        guard let t = targetApp?.lowercased() else { return true }
        let url = URL(fileURLWithPath: path).resolvingSymlinksInPath()
        if let id = boundTarget?() {
            return targetAlive(id)
                && NSRunningApplication(processIdentifier: id.pid)?.bundleURL?.resolvingSymlinksInPath().path == url.path
        }
        if Apps.find(t)?.bundleURL?.resolvingSymlinksInPath().path == url.path { return true }
        if url.deletingPathExtension().lastPathComponent.lowercased() == t { return true }
        return Bundle(url: url)?.bundleIdentifier?.lowercased() == t
    }

    /// `open "name"`: no input events. Dry-run resolves and reports only.
    /// Background opens without bringing anything forward; drive brings it
    /// forward. A session with a target app opens only that app. Drive
    /// reports only the opened app's display name for verification.
    func open(_ name: String, settings: Bool = false) -> ExecOutcome {
        // execute() refuses this first in Guide; kept here too so no path opens an app.
        if mode == .guide { return .refused(Self.guideRefusal) }
        let target: OpenTarget
        do {
            if settings {
                guard targetApp == nil, boundTarget == nil, held.isEmpty, let pane = SettingsPane(name) else { return .staleTarget }
                target = .settings(pane)
            } else if let url = try OpenTarget.linkURL(name) {
                var browser: URL?
                if targetApp != nil {
                    guard url.scheme?.lowercased() != "mailto", let app = appPID.flatMap(browserURL) else {
                        return .refused("off_target_app")
                    }
                    browser = app
                }
                target = .link(url: url, browser: browser)
            } else {
                guard let resolved = resolveOpen(name) else { return .refused("open_not_found") }
                target = resolved
            }
        } catch let error as OpenTarget.LinkError {
            return .refused(error.rawValue)
        } catch {
            return .refused("open_invalid_url")
        }
        let kind: String
        switch target {
        case .settings:
            kind = "settings"
        case .link(let url, _):
            kind = url.scheme?.lowercased() == "mailto" ? "draft" : "url"
        case .app(let path):
            kind = "app"
            if !isTargetApp(path) { return .refused("off_target_app") }
        case .folder:
            kind = "folder"
            if targetApp != nil { return .refused("off_target_app") }
        }
        if mode == .dryRun {
            return ExecOutcome(ok: true, via: "dry-run", postedAt: clock.now(), observed: ["open": kind])
        }
        guard !interrupted else { return .interrupted }
        let t = clock.now()
        let retarget = mode == .background && kind != "folder"
        if retarget && !held.isEmpty {
            releaseAll()
            return .refused("target_changed")
        }
        if retarget { lastPID = nil; launch = .pending(nil) }
        activatedName = nil
        destinationApp = nil
        if let err = performOpen(target, mode == .drive) { return .refused(err) }
        if retarget, case .app(let app) = launch {
            lastPID = app.processIdentifier
        } else if retarget {
            let path: String?
            switch target {
            case .settings: path = SettingsPane.app.path
            case .app(let p): path = p
            case .link(let url, let browser): path = (browser ?? defaultHandler(url))?.path
            case .folder: path = nil
            }
            launch = .pending(path)
            if let pid = path.flatMap(runningPID), pid > 0, pid != ownPID { lastPID = pid }
        }
        var observed = ["open": kind]
        observed["opened_app"] = activatedName
        return ExecOutcome(ok: true, via: "workspace", postedAt: t, observed: observed)
    }

    // MARK: - copy X Y W H

    /// Largest picture accepted for the clipboard (a full 1280 px frame as PNG is well under this).
    public static let maxClipboardPNG = 12 * 1024 * 1024

    /// Puts PNG data on the general pasteboard. Replaceable in tests.
    public var writeClipboard: (Data) -> Bool = { png in
        guard NSImage(data: png) != nil else { return false }
        let pb = NSPasteboard.general
        pb.clearContents()
        return pb.setData(png, forType: .png)
    }

    /// `copy X Y W H`: the picture the brain sent with the command goes to the
    /// clipboard. No input events. Dry-run reports only; Guide refuses.
    public func copyPicture(_ png: Data?) -> ExecOutcome {
        if mode == .guide { return .refused(Self.guideRefusal) }
        guard let png, !png.isEmpty, png.count <= Self.maxClipboardPNG,
              png.starts(with: [0x89, 0x50, 0x4E, 0x47]) else { return .refused("bad_command: copy came without a picture") }
        if mode == .dryRun {
            return ExecOutcome(ok: true, via: "dry-run", postedAt: clock.now(), observed: ["copied": "picture"])
        }
        let t = clock.now()
        guard writeClipboard(png) else { return .refused("copy_failed") }
        return ExecOutcome(ok: true, via: "clipboard", postedAt: t, observed: ["copied": "picture"])
    }

    /// The running process for an app bundle path. Replaceable in tests.
    public var runningPID: (String) -> pid_t? = { path in
        let url = URL(fileURLWithPath: path).resolvingSymlinksInPath()
        let name = url.lastPathComponent
        return Apps.unique(NSWorkspace.shared.runningApplications, by: { app in
            guard let file = app.bundleURL, file.lastPathComponent == name else { return false }
            return app.isFinishedLaunching && !app.isTerminated && file.resolvingSymlinksInPath().path == url.path
        })?.processIdentifier
    }

    // MARK: element commands (press #N, type #N "...", focus #N)

    /// Act on an element of an `ax.elements` table. Refuses an element that
    /// is not in the target app (`off_target_element`) and one whose role,
    /// name or frame changed since the table was sent (`stale_target`).
    /// Dry-run only re-reads it. Otherwise the AX action comes first; when the
    /// element has none, the command falls back to a click or typed keys at
    /// the element (the same path, and checks, as pixel commands).
    /// With `axOnly`, refuse with `ax_focus_failed` if the action requires
    /// a click or keys at the element's centre. Direct buttons never retry.
    public func executeElement(_ cmd: Command, node: AXNode, expected: ElementSnapshot, mapping: Mapping?,
                               axOnly: Bool = false, searchField: ElementEntry<AXNode>? = nil, window: AXNode? = nil,
                               empty: Bool = false) -> ExecOutcome {
        injected.begin()
        defer { injected.end() }
        let selection = selectedAll
        clearTextTarget()
        if mode == .guide && !cmd.isGuideSafe { return .refused(Self.guideRefusal) }
        guard let pid = appPID else { return .refused("no_target_app") }
        guard expected.pid == pid, node.pid == pid, CredentialWindows.readable(pid) else { return .refused("off_target_element") }
        let direct = axOnly && expected.role == "AXButton"
        let owner = direct || AXNode.textRoles.contains(expected.role) ? window : nil
        guard !direct || owner != nil, let control = ElementReader.Control(node.read, window: owner),
              let frame = control.frame else {
            return .refused("stale_target", detail: "element gone")
        }
        let now = control.snapshot(frame, pid: pid)
        if let why = ElementCheck.changed(expected, now) { return .refused("stale_target", detail: why) }
        let center = now.center.map { CGPoint(x: $0.x, y: $0.y) }
        if cmd.isShow {
            // Re-read and checked like any element line; then only shown.
            var out = ExecOutcome(ok: true, via: "overlay", postedAt: clock.now(), observed: control.observedLabels, cursor: center)
            out.area = frame
            return out
        }
        if case .focusElement = cmd {} else if !now.enabled { return .refused("element_disabled") }
        if mode == .dryRun {
            return ExecOutcome(ok: true, via: "dry-run", postedAt: clock.now(), observed: control.observedLabels, cursor: center)
        }
        if !held.isEmpty && lastPID != pid {
            releaseAll()
            return .refused("target_changed")
        }
        launch = nil
        lastPID = pid
        let app = AXNode.application(pid: pid)

        // The pixel path at the element's centre, for elements without the AX action.
        func clickCenter() -> ExecOutcome {
            guard !interrupted else { return .interrupted }
            if axOnly { return Self.axFocusFailed }
            guard let p = center, let m = mapping, let shot = m.toShot(Double(p.x), Double(p.y)) else {
                return .refused("no_frame_mapping")
            }
            return execute(.click(x: shot.x, y: shot.y, button: .left, count: 1), mapping: m)
        }

        switch cmd {
        case .pressElement:
            if !held.isEmpty { return searchField == nil ? clickCenter() : .staleTarget }
            // A reviewed search must still contain the verified text. Never fall
            // back to an unbound pixel click or retry an uncertain press.
            if let field = searchField {
                guard field.snapshot.pid == pid, field.ref.pid == pid, field.snapshot.enabled, now == expected,
                      ElementReader.snapshot(field.ref) == field.snapshot, field.ref.value == field.info.value,
                      node.actions.contains(kAXPressAction) else { return .staleTarget }
                return axAction(node.perform(kAXPressAction), cursor: center, failure: "search_press_failed")
            }
            if !AXNode.textRoles.contains(now.role) {
                guard node.actions.contains(kAXPressAction) else { return clickCenter() }
                return axAction(node.perform(kAXPressAction), cursor: center)
            }
            fallthrough
        case .focusElement:
            return axFocus(node, app: app, cursor: center) ?? clickCenter()
        case .typeElement(_, let text):
            guard AXNode.textRoles.contains(now.role) else { return .refused("not_a_text_field") }
            guard !shortcutModifierHeld else { return .refused(Self.modifiedTypeRefused) }
            guard let fields = node.read(InputFocus.keys), let target = InputFocus.identify(node, fields),
                  target.kind == .text, window == nil || target.window == window else { return .staleTarget }
            if empty && (!axOnly || window == nil || !held.isEmpty || selection != nil) { return .staleTarget }
            if let selection {
                var out = replaceSelection(selection, text: text, pid: pid, requested: node, planned: [])
                if out.ok { out.cursor = center }
                return out
            }
            let set = node.isSettable(kAXFocusedAttribute) ? !interrupted && node.set(kAXFocusedAttribute, kCFBooleanTrue) : nil
            if empty {
                guard set != false, !interrupted else { return .staleTarget }
                var out = fillEmpty(text, field: .live(target)) { self.inputFocus(pid) == target }
                if out.ok { out.cursor = center }
                return out
            }
            var out = typeIntoElement(text, pid: pid, mapping: mapping, focusSet: set, axOnly: axOnly, input: target,
                                      matchesFocus: { app.matchesFocus(node) },
                                      axInsert: {
                                          self.axType(text, field: .live(target), planned: []) { self.inputFocus(pid) == target }
                                      },
                                      clickCenter: clickCenter)
            if out.ok { out.cursor = center }
            return out
        default:
            return .refused("bad_command: not an element command")
        }
    }

    /// `type #N`: focus the field (or click it), insert the text through AX,
    /// else fall back to key events. In drive mode key events go to the
    /// system, that is to the frontmost app, and AX focus does not bring the
    /// target forward, so the fallback runs only while the target is
    /// frontmost: if it is not, the element's centre is clicked (the pixel
    /// path, with its window checks) and the target must then be frontmost,
    /// otherwise nothing is typed (`off_target_element`). Background mode
    /// posts keys to the target's pid, so it needs no such check.
    /// An AX-only request never posts a click or keystroke.
    static let axFocusFailed = ExecOutcome.refused("ax_focus_failed", detail: "AX input unavailable; nothing was clicked or typed")

    /// Only a missing setter (nil) permits a click. A failed setter may have taken effect.
    func typeIntoElement(_ text: String, pid: pid_t, mapping: Mapping?, focusSet: Bool?, axOnly: Bool = false, input: InputFocus? = nil,
                         matchesFocus: () -> Bool?, axInsert: () -> ExecOutcome?, clickCenter: () -> ExecOutcome) -> ExecOutcome {
        guard focusSet != false, !interrupted else { return .interrupted }
        var clicked = false
        if focusSet == nil {
            if axOnly { return Self.axFocusFailed }
            let c = clickCenter()
            guard c.ok else { return c }
            clicked = true
        }
        // A reported different field invalidates the request before reading the draft.
        guard matchesFocus() != false else { return .staleTarget }
        if let out = axInsert() { return out }
        if axOnly { return Self.axFocusFailed }
        if mode == .drive && frontmostPID() != pid {
            if !clicked {
                let c = clickCenter()
                guard c.ok else { return c }
            }
            guard waitFrontmost(pid) else {
                return .refused("off_target_element", detail: "target app is not frontmost; keys would reach another app")
            }
        }
        // Keystrokes follow focus. Recheck after any click and activation.
        guard matchesFocus() == true else { return .staleTarget }
        return execute(.type(text: text), mapping: mapping, browserOnly: false, menu: nil, input: input)
    }

    func waitFrontmost(_ pid: pid_t, timeout: Double? = nil) -> Bool {
        let deadline = clock.now() + (timeout ?? frontmostWait)
        while !interrupted {
            if frontmostPID() == pid { return true }
            guard clock.now() < deadline else { break }
            usleep(20_000)
        }
        return false
    }

    // MARK: - Stop

    /// Release every held key and button. Returns the names released
    /// (for `computer.input.nack.released`).
    @discardableResult
    public func releaseAll() -> [String] {
        clearTextTarget()
        heldWindow = nil
        let names = held.names
        guard !names.isEmpty else { return [] }
        // Esc twice, a takeover, a closed connection or a crash: the button
        // goes back to where it went down before it is let go.
        let evs = EventPlanner.releaseAll(&held, at: pressedAt.map { (x: Double($0.x), y: Double($0.y)) })
        if let pressedAt { lastPoint = pressedAt }
        pressedAt = nil
        switch mode {
        case .dryRun, .guide: break
        case .drive:
            // Private Drive posted keys to the shared app: release them there.
            let keys = driveKeys ?? .system
            for e in evs { try? poster.post(e, to: Self.isKey(e) ? keys : .system) }
        case .background:
            if let pid = lastPID { for e in evs { try? poster.post(e, to: .process(pid)) } }
        }
        return names
    }
}
