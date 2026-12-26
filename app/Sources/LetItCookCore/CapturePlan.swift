import Foundation

/// The capture setting. `screen` (the default) streams the whole display the
/// user works on, every window, like other screen agents. `app` is Private
/// mode: only the target app's windows, fail-closed, masked, first frame
/// checked; without a target app nothing is captured.
public enum CaptureMode: String, Codable, CaseIterable, Sendable {
    case screen
    case app

    public static let defaultMode: CaptureMode = .screen

    /// `let-it-cook-client connect --capture`: an explicit value wins. Without one, naming a
    /// target app keeps its old meaning (capture only that app), so older
    /// scripts never start streaming the whole screen; otherwise `screen`.
    public static func resolve(_ raw: String?, targetApp: String?) -> CaptureMode? {
        if let raw { return CaptureMode(rawValue: raw) }
        return targetApp == nil ? defaultMode : .app
    }

    /// Frames are masked to the target's windows, cropped, and bound to its
    /// process instance (Private mode only).
    public func guardsFrames(targetApp: String?) -> Bool { self == .app && targetApp != nil }

    /// Drive mode refuses clicks that would land on another app's window
    /// (Private mode only; on the whole screen the agent may act anywhere).
    public func restrictsClicks(targetApp: String?) -> Bool { self == .app && targetApp != nil }
}

/// What the screen capturer may show the brain. Pure, so the privacy rule is
/// testable: in Private mode the rest of the display is never captured.
public enum CaptureSource: String, Equatable, Sendable {
    /// Whole display (minus Let it Cook's own windows).
    case display
    /// Only the target app's windows, at their screen positions.
    case targetApp = "target-app"
    /// Capture nothing.
    case refuse

    public static func choose(mode: CaptureMode, targetApp: String?, appCapturable: Bool) -> CaptureSource {
        switch mode {
        case .screen:
            return .display
        case .app:
            // Fail closed: no app named, or none on screen, means no frames.
            guard targetApp != nil, appCapturable else { return .refuse }
            return .targetApp
        }
    }

    /// One window as ScreenCaptureKit lists it.
    public struct Window: Equatable, Sendable {
        public var pid: Int32
        public var onScreen: Bool
        public var layer: Int
        public init(pid: Int32, onScreen: Bool, layer: Int) {
            self.pid = pid
            self.onScreen = onScreen
            self.layer = layer
        }
    }

    /// The target is capturable only when the exact process (by pid, so a
    /// second instance of the same app does not count) has a normal window on
    /// screen. Off-screen windows would capture as black at best.
    public static func capturable(pid: Int32, windows: [Window]) -> Bool {
        windows.contains { $0.pid == pid && $0.onScreen && $0.layer == 0 }
    }

    public typealias Bounds = (x: Double, y: Double, w: Double, h: Double)

    private static func extent(_ windows: [Bounds], within display: DisplayGeometry? = nil) -> CGRect {
        var box = CGRect.null
        for r in windows where r.w >= 8 && r.h >= 8 {
            let rect = CGRect(x: r.x, y: r.y, width: r.w, height: r.h)
            let visible = display.map { rect.intersection($0.bounds) } ?? rect
            if !visible.isEmpty { box = box.union(visible) }
        }
        return box
    }

    /// A split, straddling, hidden or mirrored app has no unique destination.
    public static func singleDisplay(windows: [Bounds], displays: [DisplayGeometry]) -> DisplayGeometry? {
        let box = extent(windows)
        guard !box.isEmpty else { return nil }
        let matches = displays.filter { $0.bounds.contains(box) }
        return matches.count == 1 ? matches[0] : nil
    }

    /// Clip each window first so a window on another display cannot expand the capture.
    public static func cropRegion(windows: [Bounds], display d: DisplayGeometry, pad: Double = 8) -> DisplayGeometry? {
        let box = extent(windows, within: d)
        guard !box.isEmpty else { return nil }
        let crop = box.insetBy(dx: -pad, dy: -pad).integral.intersection(d.bounds)
        guard crop.width >= 16, crop.height >= 16 else { return nil }
        return DisplayGeometry(id: d.id, x: crop.minX, y: crop.minY, widthPt: crop.width, heightPt: crop.height, scale: d.scale)
    }

    /// Frame-pixel rectangles [x, y, w, h] of the target's windows (Quartz
    /// global points), clipped to the frame. Everything outside them is
    /// blacked out before a frame leaves the client, whatever the capture
    /// filter returned. Windows on other displays are dropped.
    public static func maskRects(windows: [Bounds], mapping m: Mapping) -> [[Int]] {
        let d = m.display
        var out: [[Int]] = []
        for r in windows {
            let x0 = max(r.x, d.x), y0 = max(r.y, d.y)
            let x1 = min(r.x + r.w, d.x + d.widthPt), y1 = min(r.y + r.h, d.y + d.heightPt)
            guard x1 > x0, y1 > y0 else { continue }
            let sx = Double(m.shotW) / d.widthPt, sy = Double(m.shotH) / d.heightPt
            let px = Int(((x0 - d.x) * sx).rounded(.down)), py = Int(((y0 - d.y) * sy).rounded(.down))
            let pw = min(m.shotW - px, Int(((x1 - x0) * sx).rounded(.up)))
            let ph = min(m.shotH - py, Int(((y1 - y0) * sy).rounded(.up)))
            if pw > 0, ph > 0 { out.append([px, py, pw, ph]) }
        }
        return out
    }

    /// The first point where `planned` would press, release or scroll that is
    /// not on any of the target's windows (Quartz global points), e.g. a gap
    /// between two windows or the crop's padding. In drive mode such an event
    /// reaches whatever app is under that point. A press without a point
    /// (`hold_mouse`) acts at `pointer`. A release without a point is never
    /// refused, so a held button can always be let go. Nil when all are on a window.
    public static func offWindow(_ planned: [OSEvent], windows: [Bounds],
                                 pointer: (x: Double, y: Double)) -> (x: Double, y: Double)? {
        offWindow(planned, stack: windows.map { StackedWindow(x: $0.x, y: $0.y, w: $0.w, h: $0.h, isTarget: true) }, pointer: pointer)
    }

    /// Same, with stacking order: `stack` is every on-screen window on every layer,
    /// front to back (CGWindowListCopyWindowInfo order). A point passes only
    /// when the frontmost window under it is the target's, so a point on the
    /// target's window but covered by another app's window is refused.
    public static func offWindow(_ planned: [OSEvent], stack: [StackedWindow],
                                 pointer: (x: Double, y: Double)) -> (x: Double, y: Double)? {
        offTarget(planned, stack: stack, pointer: pointer)?.point
    }

    /// Same, plus the window that would take the event instead: another
    /// app's window on top, or nil for a point no window covers (a gap, the
    /// padding, the desktop). An unknown pointer cannot match any window.
    public static func offTarget(_ planned: [OSEvent], stack: [StackedWindow], pointer: (x: Double, y: Double) = (.nan, .nan))
        -> (point: (x: Double, y: Double), blocker: StackedWindow?)?
    {
        for e in planned {
            let p: (x: Double, y: Double)
            switch e.kind {
            case .mouseDown, .mouseUp, .scroll:
                if let x = e.x, let y = e.y { p = (x, y) } else if e.kind == .mouseDown { p = pointer } else { continue }
            default:
                continue
            }
            let top = stack.first(where: { $0.contains(p.x, p.y) })
            if top?.isTarget != true { return (p, top) }
        }
        return nil
    }
}

/// One on-screen window (Quartz global points), whether the target owns it,
/// and its owning app's name (kCGWindowOwnerName) when known.
public struct StackedWindow: Equatable, Sendable {
    public var x, y, w, h: Double
    public var isTarget: Bool
    public var owner: String?
    public var id: UInt32
    public init(x: Double, y: Double, w: Double, h: Double, isTarget: Bool, owner: String? = nil, id: UInt32 = 0) {
        self.x = x
        self.y = y
        self.w = w
        self.h = h
        self.isTarget = isTarget
        self.owner = owner
        self.id = id
    }

    public func contains(_ px: Double, _ py: Double) -> Bool { px >= x && px < x + w && py >= y && py < y + h }
}

/// A process instance: pid plus kernel start time. A pid alone can be reused
/// by an unrelated app after the target exits; the start time cannot.
public struct ProcessIdentity: Hashable, Sendable {
    public var pid: Int32
    public var startSec: Int
    public var startUsec: Int
    public init(pid: Int32, startSec: Int, startUsec: Int) {
        self.pid = pid
        self.startSec = startSec
        self.startUsec = startUsec
    }

    /// Frames may be emitted only while the bound process is the one running
    /// under that pid. `current` is nil once the pid has exited.
    public static func stillBound(_ bound: ProcessIdentity, current: ProcessIdentity?) -> Bool {
        current == bound
    }
}
