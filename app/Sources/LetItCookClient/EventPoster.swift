import ApplicationServices
import CoreGraphics
import Foundation
import LetItCookCore

/// Where OS events go.
public enum PostTarget: Hashable, Sendable {
    /// The HID event stream (drive mode): moves the real pointer.
    case system
    /// One process (background mode): the real pointer does not move.
    case process(pid_t)
}

public protocol EventPoster: AnyObject {
    func post(_ e: OSEvent, to target: PostTarget) throws
}

public enum PostError: Error, CustomStringConvertible, Equatable {
    case createFailed(String)
    case noPostAccess
    case windowChanged
    public var description: String {
        switch self {
        case .createFailed(let k): return "could not create \(k) event"
        case .noPostAccess: return "Input unavailable. Check \(AXPermission.settings.page) in System Settings."
        case .windowChanged: return "off_target_window: the background window moved or closed"
        }
    }
}

/// Records events instead of posting them (dry-run and tests).
public final class RecordingPoster: EventPoster {
    public private(set) var log: [(OSEvent, PostTarget)] = []
    public init() {}
    public func post(_ e: OSEvent, to target: PostTarget) throws { log.append((e, target)) }
    public func clear() { log.removeAll() }
}

/// Builds CGEvents tagged with `LetItCook.eventTag` and posts them.
public final class CGEventPoster: EventPoster {
    let source: CGEventSource?
    /// Last position we sent to each target, used for button events without coordinates.
    private var pointer: [PostTarget: (point: CGPoint, window: CGWindowID?)] = [:]
    private var pressed: (target: PostTarget, id: CGWindowID)?

    public init() {
        source = CGEventSource(stateID: .privateState)
        source?.userData = LetItCook.eventTag
        // Let our events through right after real user input.
        source?.localEventsSuppressionInterval = 0
    }

    public static var canPost: Bool { CGPreflightPostEventAccess() }

    /// kCGMouseEventWindowUnderMousePointer(ThatCanHandleThisEvent).
    static let windowUnderPointer = CGEventField(rawValue: 91)!
    static let windowThatCanHandle = CGEventField(rawValue: 92)!

    /// A point in the gap between two windows has no recipient.
    public static func windowID(pid: pid_t, at p: CGPoint) -> CGWindowID? {
        AppWindow.visible(pid: pid).first { $0.frame.contains(p) }?.id
    }

    func tag(_ ev: CGEvent, flags: UInt64) {
        ev.setIntegerValueField(.eventSourceUserData, value: LetItCook.eventTag)
        ev.flags = CGEventFlags(rawValue: flags)
    }

    var deliver: (CGEvent, PostTarget) -> Void = { ev, target in
        switch target {
        case .system: ev.post(tap: .cghidEventTap)
        case .process(let pid): ev.postToPid(pid)
        }
    }

    func mouseTypes(_ b: MouseButton) -> (down: CGEventType, up: CGEventType, drag: CGEventType, cg: CGMouseButton) {
        switch b {
        case .left: return (.leftMouseDown, .leftMouseUp, .leftMouseDragged, .left)
        case .right: return (.rightMouseDown, .rightMouseUp, .rightMouseDragged, .right)
        case .middle: return (.otherMouseDown, .otherMouseUp, .otherMouseDragged, .center)
        }
    }

    func currentPoint(_ target: PostTarget) -> CGPoint {
        if let p = pointer[target] { return p.point }
        return CGEvent(source: nil)?.location ?? .zero
    }

    private var downStrokes: [String: KeyStroke] = [:]
    var resolveStroke: (String, UInt64) -> KeyStroke? = KeyboardLayout.shared.resolveStroke
    var windowAt: (pid_t, CGPoint) -> CGWindowID? = windowID

    /// AppKit sends a whole drag and the release to the window that received
    /// mouseDown. Only a new press can acquire a different window.
    private func window(_ kind: OSEvent.Kind, at p: CGPoint, target: PostTarget) throws -> CGWindowID? {
        guard case .process(let pid) = target else { return nil }
        if kind == .mouseDrag || kind == .mouseUp {
            guard let down = pressed, down.target == target else { throw PostError.windowChanged }
            if kind == .mouseUp { pressed = nil }
            return down.id
        }
        guard let id = windowAt(pid, p) else { throw PostError.windowChanged }
        if kind == .mouseDown {
            guard pressed == nil, pointer[target]?.window == id else { throw PostError.windowChanged }
            pressed = (target, id)
        }
        return id
    }

    public func post(_ e: OSEvent, to target: PostTarget) throws {
        lazy var point = (e.x != nil && e.y != nil) ? CGPoint(x: e.x!, y: e.y!) : currentPoint(target)
        switch e.kind {
        case .sleep:
            if e.ms > 0 { usleep(useconds_t(e.ms) * 1000) }
        case .mouseMove, .mouseDown, .mouseUp, .mouseDrag:
            let t = mouseTypes(e.button)
            let type: CGEventType
            switch e.kind {
            case .mouseMove: type = .mouseMoved
            case .mouseDown: type = t.down
            case .mouseUp: type = t.up
            default: type = t.drag
            }
            guard let ev = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: point, mouseButton: t.cg) else {
                throw PostError.createFailed(e.kind.rawValue)
            }
            if e.kind == .mouseDown || e.kind == .mouseUp {
                ev.setIntegerValueField(.mouseEventClickState, value: Int64(e.clickState))
            }
            let window = try window(e.kind, at: point, target: target)
            if let wid = window {
                // Events posted to a process skip the window server's hit test;
                // without a window number AppKit cannot route the click.
                ev.setIntegerValueField(Self.windowUnderPointer, value: Int64(wid))
                ev.setIntegerValueField(Self.windowThatCanHandle, value: Int64(wid))
            }
            tag(ev, flags: e.flags)
            deliver(ev, target)
            pointer[target] = (point, window)
        case .keyDown, .keyUp:
            // Character keys follow the user's layout (AZERTY code 0 is "q").
            guard let key = e.key, let stroke = downStrokes[key] ?? resolveStroke(key, e.flags),
                let ev = CGEvent(keyboardEventSource: source, virtualKey: CGKeyCode(stroke.code), keyDown: e.kind == .keyDown)
            else { throw PostError.createFailed(e.kind.rawValue) }
            let flags = e.flags | stroke.flags
            if e.kind == .keyDown {
                if downStrokes[key] != nil, stroke != resolveStroke(key, e.flags) {
                    throw Executor.RefusedInput(message: "keyboard_layout_changed")
                }
                // A layout must not turn Command-3 into Command-Shift-3, even in whole-screen Drive.
                let limit = target != .system || e.flags != flags || e.keyCode != stroke.code
                if let reason = Executor.refusedChord([key], appOnly: limit, flags: e.flags, stroke: stroke) {
                    throw Executor.RefusedInput(message: reason)
                }
            }
            tag(ev, flags: flags)
            deliver(ev, target)
            downStrokes[key] = e.kind == .keyDown ? stroke : nil
        case .unicode:
            let units = Array((e.text ?? "").utf16)
            for down in [true, false] {
                guard let ev = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: down) else {
                    throw PostError.createFailed("unicode")
                }
                units.withUnsafeBufferPointer { ev.keyboardSetUnicodeString(stringLength: units.count, unicodeString: $0.baseAddress) }
                tag(ev, flags: e.flags)
                deliver(ev, target)
            }
        case .scroll:
            guard let ev = CGEvent(scrollWheelEvent2Source: source, units: .line, wheelCount: 2, wheel1: Int32(e.dy), wheel2: Int32(e.dx), wheel3: 0) else {
                throw PostError.createFailed("scroll")
            }
            ev.location = point
            tag(ev, flags: e.flags)
            deliver(ev, target)
        }
    }
}
