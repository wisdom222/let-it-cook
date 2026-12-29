import AppKit
import Combine
import LetItCookCore
import QuartzCore
import SwiftUI

/// State of the companion and everything around it (label pill, bubble,
/// confirmation pill, ink). Positions are Quartz global points. Advanced at
/// 60 Hz by `OverlayController`; views read `pose` and the published fields.
public final class BuddyModel: ObservableObject {
    public struct Pose: Equatable {
        public var tip: CGPoint = .zero
        var focus: CGPoint?  // The point to keep visible, independent of input ownership.
        public var tilt: Double = 0
        public var scale: Double = 1
        public var breath: Double = 0  // 0...1
        public var trail: [TrailDot] = []
        public var shake: CGFloat = 0
        public var time: Double = 0

        mutating func land(at point: CGPoint) {
            tip = point
            focus = nil
            trail = []
            tilt = 0
            scale = 1
        }
    }

    public struct TrailDot: Equatable, Identifiable {
        public var id: Int
        public var point: CGPoint
        public var size: CGFloat
        public var alpha: Double
    }

    public struct Bubble: Equatable {
        public enum Style: Equatable, Sendable { case transcript, say, spoken, preview }
        let style: Style
        let start: Double
        let pages: [String]

        // Wrap once on text change, never on the overlay's animation clock.
        // Core Text respects word boundaries, CJK punctuation and emoji.
        init(text: String, style: Style, start: Double) {
            self.style = style
            self.start = start
            if style == .preview {
                // Keep the opening in view. The next token might extend the last character.
                pages = [text.dropLast() + "…"]
                return
            }
            let s = (style == .say ? text : String(text.suffix(180))) as NSString
            let font = NSFont.systemFont(ofSize: 14, weight: .medium)
            let layout = CTTypesetterCreateWithAttributedString(NSAttributedString(string: s as String, attributes: [.font: font]))
            var offset = 0, lines = [String]()
            while offset < s.length {
                let n = CTTypesetterSuggestLineBreak(layout, offset, 228)
                guard n > 0 else { break }
                lines.append(s.substring(with: NSRange(location: offset, length: n)).trimmingCharacters(in: .whitespacesAndNewlines))
                offset += n
            }
            if style == .say {
                pages = stride(from: 0, to: lines.count, by: 3).map { lines[$0...].prefix(3).joined(separator: "\n") }
            } else {
                pages = [lines.suffix(3).joined(separator: "\n")]
            }
        }

        func page(at t: Double) -> Int { min(pages.count - 1, max(0, Int((t - start) / 5))) }
        func caret(at t: Double) -> Bool { t.truncatingRemainder(dividingBy: 1) < 0.5 }
        public func shown(at time: Double) -> String { pages.isEmpty ? "" : pages[page(at: time)] }

        public func expired(at time: Double) -> Bool { opacity(at: time) <= 0 }
        public func opacity(at time: Double) -> Double {
            let duration = style == .transcript ? 8.0 : 5 * Double(pages.count)
            return max(0, min(1, 1 - (time - start - duration) / Theme.Duration.slow))
        }
    }

    public struct Confirm: Equatable {
        public var id: String
        public var summary: String
        public var total: Double
        public var start: Double
        var searchTerm: String?
        var editing = false
        public var pausedFor: Double = 0
        public var hoverStart: Double?
        public func remaining(at time: Double) -> Double {
            max(0, total - max(0, (hoverStart ?? time) - start - pausedFor))
        }
    }

    /// A drawing on the overlay. Shapes: circle, rect (inspect), highlight,
    /// arrow (from `rect.origin` to `end`), label (a bubble next to `rect`),
    /// text. Fades out over its last `fade` seconds.
    public struct Ink: Identifiable, Equatable {
        public var id = UUID()
        public var shape: String
        public var rect: CGRect  // global points
        public var color: Color
        public var until: Double
        public var text: String?
        /// Arrow head, global points.
        public var end: CGPoint?
        /// Draw only inside these rects (the target app's windows, global
        /// points); nil draws anywhere.
        public var clip: [CGRect]?
        public var fade: Double = 0.8

        public func opacity(at t: Double) -> Double {
            guard fade > 0 else { return t < until ? 1 : 0 }
            return max(0, min(1, (until - t) / fade))
        }
    }

    /// How long Guide ink and points stay up (seconds), fading at the end.
    public static let guideInkSeconds = 6.0

    @Published public var state: BuddyState = .idle
    @Published public var labelText: String = ""
    @Published public private(set) var pose = Pose()
    @Published public var bubble: Bubble?
    @Published public var confirm: Confirm?
    @Published public var micLevel: Double = 0
    @Published public var ink: [Ink] = []
    @Published public var visible = true
    @Published public private(set) var burstStart: Double?
    @Published public private(set) var ripple: (point: CGPoint, time: Double)?

    @Published public var anchor: CGPoint?
    @Published public var followPointer = true { didSet { if followPointer { parkedTip = nil } } }
    package var parkedTip: CGPoint?
    static func parked(in area: CGRect) -> CGPoint { CGPoint(x: area.maxX - 32, y: area.minY + 8) }
    var showsPill: Bool { confirm != nil || (visible && state != .idle && !labelText.isEmpty) }
    /// Global frame of the visible pill (for click routing), set by the view.
    public var pillRect: CGRect?
    /// Keep the current control and nearby pointer visible, in Quartz points.
    @Published var clearance: CGRect?
    public var onStop: (() -> Void)?
    public var onConfirm: ((String, Bool) -> Void)?
    var onSearchEdit: ((String, String) -> Void)?

    var flight: Flight?
    var velocity = CGPoint.zero
    var lastAdvance: Double = 0
    var lastStateChange: Double = 0
    var errorStart: Double?
    var stateReset: Double?
    var rawLevel: Double = 0

    public init() {
        let p = Displays.pointer
        pose.tip = CGPoint(x: p.x + Theme.Buddy.restOffset.width, y: p.y + Theme.Buddy.restOffset.height)
    }

    public static var now: Double { CACurrentMediaTime() }

    // MARK: - Commands from the session

    public func setLabel(_ label: String, detail: String? = nil) {
        let s = BuddyState(label: label)
        let progress = s == .thinking || s == .working ? CompanionNotice.fit(detail ?? "", limit: 28) : ""
        set(state: s, text: progress.isEmpty ? s.word : progress)
    }

    public func set(state s: BuddyState, text: String? = nil) {
        let label = text ?? s.word
        if s != state {
            state = s
            lastStateChange = Self.now
        }
        if label != labelText {
            labelText = label
            Announcer.shared.announce("Let it Cook, \(label.isEmpty ? "idle" : label)")
        }
        errorStart = s == .error ? Self.now : nil
        if s == .done { burstStart = Self.now }
        stateReset = (s == .error || s == .done) ? Self.now + 4 : nil
        if s != .waiting, let c = confirm {
            // Never drop a pending confirmation silently: the brain is blocked
            // on the reply. Leaving the waiting state answers no.
            confirm = nil
            cancelPreview()  // the previewed line will not run
            onConfirm?(c.id, false)
        }
    }

    /// A few plain words on the pill: 40 characters at most, never cut mid-word.
    public func showError(_ text: String) { set(state: .error, text: CompanionNotice.fit(text)) }

    public func say(_ text: String) { bubble = Bubble(text: text, style: .say, start: Self.now) }
    func previewAnswer(_ text: String) { bubble = Bubble(text: text, style: .preview, start: Self.now) }
    public func caption(_ text: String) { bubble = Bubble(text: text, style: .spoken, start: Self.now) }
    public func transcript(_ text: String) { bubble = Bubble(text: text, style: .transcript, start: Self.now) }

    /// Who answered the confirmation pill; logged with every approval.
    public enum ConfirmSource: String, Sendable {
        case click, key
        case accessibility = "accessibility action"
        case program  // Let it Cook itself: a time-out, a state change, a demo
    }

    /// No approval counts in the first `approveSettle` seconds of a pill: an
    /// input already on its way (a Return from the agent's typed line, a
    /// click near where the pill appears) cannot press it.
    public static let approveSettle = 0.5
    var clock: () -> Double = { BuddyModel.now }
    /// Why the input being handled now cannot be the user's (it was posted
    /// by Let it Cook, or the executor is acting), or nil.
    var injectedReason: () -> String? = { BuddyModel.liveInjectedReason() }
    /// Local log lines (approvals and ignored approvals, with their source).
    public var onLog: ((String) -> Void)?

    public static func liveInjectedReason(_ input: InjectedInput = .shared) -> String? {
        if let e = (NSApp as NSApplication?)?.currentEvent, InjectedInput.isOurs(e.cgEvent) {
            return "the event was posted by Let it Cook"
        }
        return input.posting ? "Let it Cook was posting input" : nil
    }

    /// Why this approval does not count, or nil.
    static func approvalRefusal(sinceShown: Double, injected: String?) -> String? {
        if sinceShown < approveSettle { return "it came less than \(approveSettle) s after the pill appeared" }
        return injected
    }

    public func requestConfirm(id: String, summary: String, countdown: Double, searchTerm: String? = nil) {
        confirm = Confirm(id: id, summary: summary, total: max(1, countdown), start: clock(), searchTerm: searchTerm)
        set(state: .waiting, text: "Waiting for you")
        Announcer.shared.announce("Allow \(summary)? \(Int(countdown)) seconds left.", high: true)
    }

    /// Editing disables approval of the old text. Submit can only request a new review.
    func editSearch(_ id: String, replacement: String? = nil) {
        guard let c = confirm, c.id == id, c.searchTerm != nil, let onSearchEdit,
              c.remaining(at: clock()) > 0, injectedReason() == nil else { return }
        guard let replacement else { confirm?.editing = true; return }
        guard c.editing, Self.validSearchEdit(replacement) else { return }
        confirm = nil
        cancelPreview()
        set(state: .thinking)
        onSearchEdit(id, replacement)
    }

    static func validSearchEdit(_ text: String) -> Bool {
        !text.isEmpty && text.unicodeScalars.prefix(41).count <= 40 &&
            text == text.split(whereSeparator: \.isWhitespace).joined(separator: " ") &&
            !text.contains(where: { "\"“”‘「」".contains($0) }) && !MemoryStore.isPrivate(text)
    }

    /// A "no" always counts. A "yes" counts only from the user: never in the
    /// first `approveSettle` seconds, never from input Let it Cook posted.
    public func answerConfirm(_ approved: Bool, source: ConfirmSource = .program) {
        guard let c = confirm else { return }
        let now = clock()
        // A delayed animation tick must not extend the approval deadline.
        let approved = approved && c.remaining(at: now) > 0
        if approved {
            guard !c.editing else { return }
            if let why = Self.approvalRefusal(sinceShown: now - c.start, injected: injectedReason()) {
                onLog?("confirmation \(c.id): approval by \(source.rawValue) ignored: \(why)")
                return
            }
            onLog?("confirmation \(c.id) approved (\(source.rawValue))")
        }
        confirm = nil
        if !approved { cancelPreview() }  // declined or timed out: the previewed line will not run
        onConfirm?(c.id, approved)
        set(state: approved ? .working : .idle)
    }

    public func hoverConfirm(_ inside: Bool) {
        guard var c = confirm, inside == (c.hoverStart == nil) else { return }
        let t = clock()
        if let h = c.hoverStart { c.pausedFor += t - h }
        c.hoverStart = inside ? t : nil
        confirm = c
    }

    public func setMicLevel(_ level: Double) { rawLevel = min(1, max(0, level)) }

    public func draw(_ i: Ink) {
        ink.append(i)
        if ink.count > 24 { ink.removeFirst(ink.count - 24) }
    }

    /// `clear`, and Esc: every drawing goes at once.
    public func clearInk() {
        if !ink.isEmpty { ink.removeAll() }
        holdUntil = nil
        tracePath = nil
    }

    /// While set and in the future, the companion stays where it landed
    /// instead of following the pointer (a Guide point).
    public private(set) var holdUntil: Double?

    /// Guide: fly to a target and stay there for `hold` seconds. The user's
    /// real pointer never moves: only the overlay does.
    public func point(to target: CGPoint, hold: Double = BuddyModel.guideInkSeconds) {
        fly(to: target)
        holdUntil = Self.now + hold + (flight?.duration ?? 0)
    }

    // A gate preview and the corresponding command share one flight.
    // Only a successful acknowledgement can turn it into a click ripple.
    private var pending: (id: String, acting: Bool)?
    public var previewing: Bool { pending?.acting == false }
    private var flightRipples = true

    public func preview(to target: CGPoint, id: String = "", acting: Bool = false) {
        if pending?.id != id || (flight?.end ?? pose.tip) != target { fly(to: target) }
        pending = (id, acting)
        flightRipples = false
    }

    func finishPreview(_ id: String, ok: Bool) {
        guard let pending, pending.id == id else { return }
        guard ok, pending.acting else { cancelPreview(); return }
        self.pending = nil
        flightRipples = true
        if flight == nil, !Theme.Motion.reduce { clickRipple(at: pose.tip) }
    }

    public func cancelPreview(pointer: CGPoint = Displays.pointer) {
        guard pending != nil else { return }
        fly(to: Self.restTip(pointer, area: nil))
        flightRipples = false
    }

    /// Motion is visual feedback only. Never queue input for a landing.
    public func fly(to target: CGPoint) {
        holdUntil = nil
        tracePath = nil
        pending = nil
        velocity = .zero
        flightRipples = true
        if Theme.Motion.reduce {
            flight = nil
            pose.land(at: target)
        } else {
            flight = Flight.plan(from: pose.tip, to: target, at: Self.now)
        }
    }

    /// Ink: fly to the start of `points`, then move along them for `duration`
    /// seconds, like a hand holding the pen. Returns when the ink starts
    /// (seconds from now). Reduce Motion: no flight, no trace, 0.
    @discardableResult
    public func trace(_ points: [CGPoint], duration: Double) -> Double {
        guard let first = points.first, !Theme.Motion.reduce else { return 0 }
        fly(to: first)
        let t = Self.now
        let begin = (flight.map { $0.startTime + $0.duration } ?? t) + 0.05
        tracePath = (points, begin, duration)
        holdUntil = begin + duration + 1.5
        return begin - t
    }

    var tracePath: (points: [CGPoint], start: Double, duration: Double)?

    public func clickRipple(at p: CGPoint) { ripple = (p, Self.now) }

    static func restTip(_ point: CGPoint, area: CGRect?) -> CGPoint {
        let offset = Theme.Buddy.restOffset
        let x = point.x + offset.width, y = point.y + offset.height
        guard let area else { return CGPoint(x: x, y: y) }
        let ax = x + 30 > area.maxX ? point.x - offset.width - 24 : x
        let ay = y + 30 > area.maxY ? point.y - offset.height - 24 : y
        return CGPoint(x: max(area.minX + 4, ax), y: max(area.minY + 4, ay))
    }

    // MARK: - Frame step

    var canRest: Bool {
        (!visible || parkedTip == pose.tip) && state == .idle && confirm == nil &&
            bubble == nil && ink.isEmpty && ripple == nil && burstStart == nil &&
            flight == nil && tracePath == nil && holdUntil == nil && pending == nil
    }

    // Read the clock every tick. A still pose needs publishing only when time
    // changes something on screen, including ink and confirmations when hidden.
    private func needsTime(from old: Double, to t: Double, reduce: Bool) -> Bool {
        if ripple != nil || ink.contains(where: { $0.opacity(at: t) < 1 }) { return true }
        if let c = confirm, !c.editing && c.hoverStart == nil { return true }
        guard visible else { return false }
        if state == .listening || (!reduce && (state == .thinking || burstStart != nil)) { return true }
        guard confirm == nil, let b = bubble else { return false }
        return old < b.start || b.opacity(at: t) < 1 || b.page(at: old) != b.page(at: t)
            || (b.style == .transcript && !reduce && b.caret(at: old) != b.caret(at: t))
    }

    public func advance(pointer: CGPoint, now t: Double = BuddyModel.now, area: CGRect? = nil) {
        let dt = lastAdvance == 0 ? 1.0 / 60 : min(0.05, t - lastAdvance)
        lastAdvance = t
        let previous = pose
        var p = previous
        let reduce = Theme.Motion.reduce
        // Only the visible listening ring uses the meter.
        if visible && state == .listening {
            let tau = rawLevel > micLevel ? 0.04 : 0.18
            let delta = (rawLevel - micLevel) * (1 - exp(-dt / tau))
            if abs(delta) > 0.002 { micLevel += delta }
        } else if micLevel != 0 { micLevel = 0 }

        if let anchor, pending == nil {
            flight = nil
            tracePath = nil
            holdUntil = nil
            velocity = .zero
            p.land(at: Self.restTip(anchor, area: area))
            p.focus = anchor
        } else if let tr = tracePath, t >= tr.start, flight.map({ $0.finished(at: t) }) ?? true {
            flight = nil  // landed on the pen's start
            let done = t >= tr.start + tr.duration
            p.land(at: (done ? tr.points.last : Polyline.point(tr.points, at: (t - tr.start) / max(tr.duration, 0.01))) ?? p.tip)
            if done { tracePath = nil }
        } else if let f = flight, f.finished(at: t) {
            flight = nil
            p.land(at: f.end)
            if flightRipples { clickRipple(at: f.end) }
        } else if let f = flight {
            let pz = f.pose(at: t)
            p.tip = pz.point
            p.focus = nil
            p.tilt = pz.tilt
            p.scale = pz.scale
            p.trail = f.trail(at: t).enumerated().map { TrailDot(id: $0.offset, point: $0.element.0, size: $0.element.1, alpha: $0.element.2) }
        } else if followPointer, showsPill, let pillRect, let focus = p.focus,
                  pillRect.union(CGRect(origin: focus, size: .zero)).insetBy(dx: -8, dy: -8).contains(pointer) {
            // Keep Stop still while the pointer crosses the gap. Only the pill accepts clicks.
            velocity = .zero
        } else if visible && pending == nil && state != .working && state != .waiting && !(holdUntil.map { t < $0 } ?? false) {
            if !followPointer, parkedTip == nil { parkedTip = area.map(Self.parked) }
            let target = followPointer ? Self.restTip(pointer, area: area) : (parkedTip ?? p.tip)
            let k = 120.0, damp = 2 * sqrt(k) * 0.72
            let ax = k * (target.x - p.tip.x) - damp * velocity.x
            let ay = k * (target.y - p.tip.y) - damp * velocity.y
            velocity = CGPoint(x: velocity.x + ax * dt, y: velocity.y + ay * dt)
            if reduce || (hypot(target.x - p.tip.x, target.y - p.tip.y) < 0.05 && hypot(velocity.x, velocity.y) < 0.5) {
                p.tip = target
                p.focus = followPointer ? pointer : nil
                velocity = .zero
            } else {
                p.focus = nil
                p.tip = CGPoint(x: p.tip.x + velocity.x * dt, y: p.tip.y + velocity.y * dt)
            }
            p.trail = []
        }
        // idle breathing 2 s after the last state change
        if visible, !reduce, flight == nil, t - lastStateChange > 2 {
            p.breath = (1 - cos(2 * .pi * (t - lastStateChange - 2) / Theme.Buddy.breathPeriod)) / 2
        } else {
            p.breath = 0
        }
        // error shake: 3 cycles, 6 pt, 0.4 s
        if let e = errorStart, t - e < 0.4, !reduce {
            p.shake = 6 * sin((t - e) / 0.4 * 3 * 2 * .pi) * (1 - (t - e) / 0.4)
        } else {
            p.shake = 0
        }
        if let r = stateReset, t > r { stateReset = nil; set(state: .idle, text: "") }
        if let b = bubble, b.expired(at: t) { bubble = nil }
        if let c = confirm, c.remaining(at: t) <= 0 { answerConfirm(false) }  // time-out means no
        if ink.contains(where: { $0.until < t }) { ink.removeAll { $0.until < t } }
        if let h = holdUntil, t >= h { holdUntil = nil; velocity = .zero }
        if let r = ripple, t - r.time > 0.6 { ripple = nil }
        if let b = burstStart, t - b > 0.7 { burstStart = nil }
        // The full breath moves the companion just 1.5 pt.
        if !visible || (p.breath > 0 && abs(p.breath - previous.breath) < 0.05) { p.breath = previous.breath }
        if p == previous, !needsTime(from: previous.time, to: t, reduce: reduce) { return }
        p.time = t
        pose = p
    }
}

/// VoiceOver announcements, throttled to one per 1.5 s (high priority skips the throttle).
public final class Announcer {
    public static let shared = Announcer()
    var last: Double = 0
    public func announce(_ text: String, high: Bool = false) {
        let t = CACurrentMediaTime()
        guard high || t - last > 1.5 else { return }
        last = t
        let priority: NSAccessibilityPriorityLevel = high ? .high : .medium
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: text, .priority: priority.rawValue])
    }
}
