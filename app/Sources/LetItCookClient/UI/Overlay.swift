import AppKit
import Combine
import LetItCookCore
import SwiftUI

/// Both overlay layers use the same display snapshot. Only the window frame is in AppKit coordinates.
struct OverlayScreen: Equatable {
    let display: DisplayGeometry
    let frame, safe: CGRect

    static var current: [Self] {
        NSScreen.screens.compactMap { screen in
            guard let id = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber else { return nil }
            let display = Displays.geometry(for: id.uint32Value)
            let visible = screen.visibleFrame
            let safe = CGRect(x: display.x + visible.minX - screen.frame.minX, y: display.y + screen.frame.maxY - visible.maxY,
                              width: visible.width, height: visible.height).insetBy(dx: 8, dy: 8)
            return Self(display: display, frame: screen.frame, safe: safe)
        }
    }
}

/// Shared by the companion and drawings. Both pass clicks through outside
/// their controls. Only the companion can take focus (for confirmations).
final class OverlayPanel: NSPanel {
    let surface: OverlayScreen
    private weak var drawings: DrawOverlayController?

    init(_ surface: OverlayScreen, capture: Bool, drawings: DrawOverlayController? = nil, host: NSView) {
        self.surface = surface
        self.drawings = drawings
        super.init(contentRect: surface.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        level = drawings == nil ? .screenSaver : NSWindow.Level(rawValue: NSWindow.Level.screenSaver.rawValue - 1)
        isMovable = false
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        ignoresMouseEvents = true
        isReleasedWhenClosed = false
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        sharingType = capture ? .readOnly : .none
        setFrame(surface.frame, display: false)
        contentView = host
        orderFrontRegardless()
        OwnWindows.set(windowNumber, ignoresMouseEvents: true)
    }

    func retire() {
        orderOut(nil)
        contentView = nil
        OwnWindows.set(windowNumber, ignoresMouseEvents: false)  // the number may be reused
    }

    func takeClicks(_ active: Bool, at pointer: CGPoint) {
        let on = active && surface.display.bounds.contains(pointer)
        if ignoresMouseEvents == on { ignoresMouseEvents = !on }
    }

    /// Drive mode lets clicks through this window only while it ignores mouse events.
    override var ignoresMouseEvents: Bool {
        didSet { OwnWindows.set(windowNumber, ignoresMouseEvents: ignoresMouseEvents) }
    }
    override var canBecomeKey: Bool { drawings == nil }
    override var canBecomeMain: Bool { false }

    /// Input Let it Cook posted itself never reaches the pill: the agent cannot
    /// answer its own question.
    override func sendEvent(_ event: NSEvent) {
        if Self.dropsInjected(event.type, event.cgEvent) { return }
        if drawings?.handle(event, in: self) != true { super.sendEvent(event) }
    }

    static let inputTypes: Set<NSEvent.EventType> = [
        .keyDown, .keyUp, .flagsChanged, .leftMouseDown, .leftMouseUp, .rightMouseDown, .rightMouseUp,
        .otherMouseDown, .otherMouseUp,
    ]

    static func dropsInjected(_ type: NSEvent.EventType, _ event: CGEvent?) -> Bool {
        inputTypes.contains(type) && InjectedInput.isOurs(event)
    }
}

struct PillFrameKey: PreferenceKey {
    static var defaultValue: CGRect = .null
    static func reduce(value: inout CGRect, nextValue: () -> CGRect) {
        let n = nextValue()
        if !n.isNull { value = n }
    }
}

/// Sizes the single column after SwiftUI measures its contents. Both the
/// caption and the safety controls stay inside the usable screen rectangle.
struct CompanionLayout {
    let center: CGPoint
    let safe: CGRect
    let target: CGPoint
    var clearance: CGRect?
    private var focus: CGRect { CGRect(origin: target, size: .zero).insetBy(dx: -16, dy: -16) }
    private var both: CGRect { focus.union(CGRect(origin: center, size: .zero).insetBy(dx: -18, dy: -18)) }
    var left: Bool { both.midX > safe.midX }
    var widthLimit: CGFloat {
        // Let a long confirmation wrap before resorting to a vertical gap.
        let side = max(safe.maxX - both.maxX, both.minX - safe.minX)
        return min(safe.width, 460, max(360, side))
    }

    func frame(for size: CGSize) -> CGRect {
        let origin = CGPoint(x: left ? both.minX - size.width : both.maxX, y: center.y - size.height / 2)
        var box = OverlayGeometry.place(CGRect(origin: origin, size: size), clearOf: both, in: safe)
        if !box.intersection(focus).isEmpty { box = OverlayGeometry.place(box, clearOf: focus, in: safe) }
        // Leave room for the whole control. A short vertical shift keeps Stop near the companion.
        guard let control = clearance, !box.intersection(control).isEmpty else { return box }
        let row = CGRect(x: safe.minX, y: control.minY, width: safe.width, height: control.height)
        let shifted = OverlayGeometry.place(box, clearOf: row, in: safe)
        return shifted.intersection(control).isEmpty ? shifted : OverlayGeometry.place(box, clearOf: control, in: safe)
    }

    func pair(_ text: CGSize, _ pill: CGSize) -> (CGPoint, CGPoint) {
        let box = frame(for: CGSize(width: max(text.width, pill.width), height: text.height + 5 + pill.height))
        func x(_ size: CGSize) -> CGFloat { left ? box.maxX - size.width : box.minX }
        var caption = CGPoint(x: x(text), y: box.minY)
        var stop = CGPoint(x: x(pill), y: box.maxY - pill.height)
        // On a short screen, use the two gaps instead of covering the next click.
        if let control = clearance, !box.intersection(control).isEmpty {
            let above = control.minY - safe.minY, below = safe.maxY - control.maxY
            let reverse = below < pill.height || (above >= pill.height && above < text.height && below > above)
            caption.y = reverse ? safe.maxY - text.height : safe.minY
            stop.y = reverse ? safe.minY : safe.maxY - pill.height
        }
        return (caption, stop)
    }
}

/// Measure once with the same width we will actually propose at placement.
struct OverlayColumn: Layout {
    let widthLimit: CGFloat
    var pair: ((CGSize, CGSize) -> (CGPoint, CGPoint))?
    let frame: (CGSize) -> CGRect

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        proposal.replacingUnspecifiedDimensions()
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard let column = subviews.first else { return }
        let limit = ProposedViewSize(width: widthLimit, height: nil)
        let size = column.sizeThatFits(limit)
        if let pair, subviews.count == 2 {
            let (caption, stop) = pair(size, subviews[1].sizeThatFits(limit))
            column.place(at: caption, anchor: .topLeading, proposal: limit)
            subviews[1].place(at: stop, anchor: .topLeading, proposal: limit)
        } else { column.place(at: frame(size).origin, anchor: .topLeading, proposal: limit) }
    }
}

/// Everything drawn on one screen: ink, trail, ripple, buddy, bubble, pill.
struct OverlayRootView: View {
    @ObservedObject var model: BuddyModel
    /// Quartz origin of this screen (global points, top-left).
    let origin: CGPoint
    let size: CGSize
    let safe: CGRect

    func local(_ p: CGPoint) -> CGPoint { CGPoint(x: p.x - origin.x, y: p.y - origin.y) }

    var body: some View {
        let pose = model.pose
        let tip = local(pose.tip)
        let center = CGPoint(x: tip.x + Theme.Buddy.tipToCenter.width, y: tip.y + Theme.Buddy.tipToCenter.height)
        let onThisScreen = CGRect(origin: .zero, size: size).contains(tip)
        let clear = model.confirm == nil ? model.clearance?.offsetBy(dx: -origin.x, dy: -origin.y) : nil
        let layout = CompanionLayout(center: center, safe: safe, target: pose.focus.map(local) ?? tip, clearance: clear)
        ZStack(alignment: .topLeading) {
            Color.clear
            if !model.ink.isEmpty { InkLayer(inks: model.ink, origin: origin, time: pose.time) }
            if !pose.trail.isEmpty && !Theme.Motion.reduce {
                Canvas { ctx, _ in
                    for d in pose.trail {
                        let p = local(d.point)
                        ctx.fill(Path(ellipseIn: CGRect(x: p.x - d.size / 2, y: p.y - d.size / 2, width: d.size, height: d.size)),
                                 with: .color(Theme.Palette.canopy.opacity(d.alpha)))
                    }
                }
                .allowsHitTesting(false)
            }
            if let r = model.ripple {
                let k = max(0, (pose.time - r.time) / 0.6)
                Circle().stroke(Theme.Palette.canopy, lineWidth: 2)
                    .frame(width: 26, height: 26)
                    .scaleEffect(0.4 + 1.2 * k)
                    .opacity(max(0, 0.7 * (1 - k)))
                    .position(local(r.point))
                    .allowsHitTesting(false)
            }
            if model.visible && onThisScreen {
                if let anchor = model.anchor {
                    Circle().stroke(Theme.Palette.canopy, lineWidth: 2)
                        .frame(width: 22, height: 22)
                        .shadow(color: .black.opacity(0.22), radius: 1)
                        .position(local(anchor)).allowsHitTesting(false)
                }
                BuddyView(state: model.state, micLevel: model.micLevel, time: pose.time, breath: pose.breath,
                          burst: model.burstStart.map { pose.time - $0 })
                    .scaleEffect(pose.scale, anchor: UnitPoint(x: 16 / 28, y: 16 / 28))
                    .rotationEffect(.degrees(pose.tilt), anchor: UnitPoint(x: 16 / 28, y: 16 / 28))
                    .position(x: tip.x - 3 + 14 + pose.shake, y: tip.y - 3 + 14)
                    .allowsHitTesting(false)
            }
            if onThisScreen && (model.showsPill || (model.visible && model.bubble != nil)) {
                OverlayColumn(widthLimit: layout.widthLimit, pair: layout.pair, frame: layout.frame) {
                    if let b = model.bubble, model.confirm == nil {
                        SpeechBubble(bubble: b, time: pose.time, tailOnLeft: !layout.left)
                            .frame(width: min(272, safe.width))
                            .allowsHitTesting(false)
                    }
                    if model.showsPill {
                        PillContent(model: model, time: pose.time)
                            .fixedSize(horizontal: false, vertical: true)
                            .background(GeometryReader { g in
                                Color.clear.preference(key: PillFrameKey.self, value: g.frame(in: .named("overlay")))
                            })
                    }
                }
            }
        }
        .coordinateSpace(name: "overlay")
        .frame(width: size.width, height: size.height)
        .onPreferenceChange(PillFrameKey.self) { r in
            if onThisScreen {
                model.pillRect = r.isNull ? nil : r.offsetBy(dx: origin.x, dy: origin.y)
            }
        }
        .accessibilityHidden(model.confirm == nil)
    }
}

/// All ink on one screen, drawn in one canvas. Shapes are clipped to their
/// `clip` rects (the target app's windows); labels are not, so a label next
/// to a window edge stays readable.
struct InkLayer: View {
    let inks: [BuddyModel.Ink]
    let origin: CGPoint
    let time: Double

    var body: some View {
        Canvas { ctx, size in
            for ink in inks {
                var c = ctx
                c.opacity = ink.opacity(at: time)
                let r = ink.rect.offsetBy(dx: -origin.x, dy: -origin.y)
                if let clip = ink.clip, ink.shape != "label" {
                    var p = Path()
                    for w in clip { p.addRect(w.offsetBy(dx: -origin.x, dy: -origin.y)) }
                    c.clip(to: p)
                }
                switch ink.shape {
                case "circle":
                    c.stroke(Path(ellipseIn: r), with: .color(ink.color), lineWidth: 3)
                case "highlight":
                    let p = Path(roundedRect: r.insetBy(dx: -3, dy: -3), cornerRadius: 6)
                    c.fill(p, with: .color(ink.color.opacity(0.14)))
                    c.stroke(p, with: .color(ink.color), lineWidth: 2.5)
                case "arrow":
                    guard let e = ink.end else { continue }
                    Self.arrow(&c, from: r.origin, to: CGPoint(x: e.x - origin.x, y: e.y - origin.y), color: ink.color)
                case "label":
                    Self.label(&c, ink.text ?? "", near: r, size: size, color: ink.color)
                case "text":
                    c.draw(c.resolve(Text(ink.text ?? "").font(Theme.Typography.headline).foregroundColor(ink.color)),
                           at: CGPoint(x: r.midX, y: r.midY))
                default:  // rect (inspect)
                    c.stroke(Path(roundedRect: r, cornerRadius: 6), with: .color(ink.color),
                             style: StrokeStyle(lineWidth: 2, dash: [6, 4]))
                }
            }
        }
        .allowsHitTesting(false)
    }

    static func arrow(_ c: inout GraphicsContext, from a: CGPoint, to b: CGPoint, color: Color) {
        let angle = atan2(b.y - a.y, b.x - a.x), head: CGFloat = 14
        var line = Path()
        line.move(to: a)
        line.addLine(to: CGPoint(x: b.x - cos(angle) * head * 0.6, y: b.y - sin(angle) * head * 0.6))
        c.stroke(line, with: .color(color), style: StrokeStyle(lineWidth: 3, lineCap: .round))
        var tip = Path()
        tip.move(to: b)
        tip.addLine(to: CGPoint(x: b.x - cos(angle - .pi / 7) * head, y: b.y - sin(angle - .pi / 7) * head))
        tip.addLine(to: CGPoint(x: b.x - cos(angle + .pi / 7) * head, y: b.y - sin(angle + .pi / 7) * head))
        tip.closeSubpath()
        c.fill(tip, with: .color(color))
    }

    /// A bubble below the target (above it near the bottom edge), kept on screen.
    static func label(_ c: inout GraphicsContext, _ text: String, near r: CGRect, size: CGSize, color: Color) {
        guard !text.isEmpty else { return }
        let t = c.resolve(Text(text).font(Theme.Typography.headline).foregroundColor(.white))
        let m = t.measure(in: CGSize(width: 280, height: 60))
        let w = m.width + 20, h = m.height + 10
        let below = r.maxY + 10 + h < size.height
        let x = min(max(8, r.midX - w / 2), size.width - w - 8)
        let y = below ? r.maxY + 10 : r.minY - 10 - h
        let box = CGRect(x: x, y: y, width: w, height: h)
        c.fill(Path(roundedRect: box, cornerRadius: h / 2), with: .color(color))
        c.draw(t, in: box.insetBy(dx: 10, dy: 5))
    }
}

/// Confirmation pill when a confirm is pending, else the label pill.
struct PillContent: View {
    @ObservedObject var model: BuddyModel
    let time: Double
    var body: some View {
        Group {
            if let c = model.confirm {
                Group {
                    if c.editing, let term = c.searchTerm {
                        SearchCorrection(model: model, id: c.id, text: term)
                    } else {
                        ConfirmPill(summary: c.summary, remaining: c.remaining(at: time), total: c.total, hovering: c.hoverStart != nil,
                                    onEdit: c.searchTerm == nil ? nil : { model.editSearch(c.id) },
                                    onApprove: { if model.confirm?.id == c.id { model.answerConfirm(true, source: $0) } },
                                    onCancel: { model.answerConfirm(false) })
                    }
                }
                .id(c.id)
                .onHover { if model.confirm?.id == c.id { model.hoverConfirm($0) } }
            } else if model.showsPill {
                LabelPill(state: model.state, text: model.labelText, time: time, onStop: { model.onStop?() })
            }
        }
        .animation(Theme.Motion.snappy, value: model.state)
    }
}

private struct SearchCorrection: View {
    let model: BuddyModel
    let id: String
    @State var text: String
    @FocusState private var focused: Bool

    var body: some View {
        HStack(spacing: 6) {
            TextField("Search term", text: $text)
                .textFieldStyle(.roundedBorder)
                .frame(idealWidth: 172, maxWidth: 215)
                .focused($focused)
                .onSubmit { model.editSearch(id, replacement: text) }
            Button("Cancel") { model.answerConfirm(false) }
                .buttonStyle(PillTextButton(color: Theme.Palette.ink, filled: false))
                .keyboardShortcut(.cancelAction)
            Button("Review") { model.editSearch(id, replacement: text) }
                .buttonStyle(PillTextButton(color: Theme.Palette.canopy, filled: true))
                .disabled(!BuddyModel.validSearchEdit(text))
        }
        .padding(6)
        .floatingSurface(RoundedRectangle(cornerRadius: 17, style: .continuous))
        .onAppear { focused = true }
    }
}

/// Follow at 60 Hz, slow down at rest and suspend the idle hidden overlay.
public final class OverlayController {
    public let model: BuddyModel
    /// The drawing layer: shapes, ink and the answer card (DrawOverlay.swift).
    public let drawing = DrawOverlayController()
    private var panels: [OverlayPanel] = []
    private(set) var timer: Timer?
    private var screens, changes: AnyCancellable?
    private var resting = false
    private var lastPill: CGRect?
    private var waiting: (points: [CGPoint], until: Double, ready: (Bool) -> Void)?
    var pointer: () -> CGPoint = { Displays.pointer }
    private var pill: CGRect? { model.showsPill ? model.pillRect?.insetBy(dx: -2, dy: -2) ?? lastPill : nil }

    /// Move the visible status, never disable Stop or pass through a confirmation.
    func makeRoom(at point: CGPoint, drop: CGPoint? = nil, ready: @escaping (Bool) -> Void) {
        guard model.confirm == nil, model.state != .waiting, waiting == nil else { ready(false); return }
        lazy var current = pointer()
        if pill != lastPill { routePill(pointer: current, now: BuddyModel.now) }
        guard let pill else { ready(true); return }
        guard !pill.contains(current) else { ready(false); return }
        let points = [point, drop].compactMap { $0 }
        let hit = points.first(where: pill.contains)
        var area = CGRect(origin: hit ?? point, size: .zero).insetBy(dx: -44, dy: -24)
        // A short drag can land exactly where the label would otherwise move.
        let nearby = area.insetBy(dx: -pill.width, dy: -pill.height)
        for p in points + [current] where nearby.contains(p) {
            area = area.union(CGRect(origin: p, size: .zero).insetBy(dx: -16, dy: -16))
        }
        if area != model.clearance { model.clearance = area }
        if hit != nil { waiting = (points, BuddyModel.now + 0.15, ready) }
        else { ready(true) }
    }

    func endPress() {
        waiting = nil
        if model.clearance != nil { model.clearance = nil }
    }

    deinit { timer?.invalidate() }

    public init(model: BuddyModel = BuddyModel()) {
        self.model = model
    }

    public func show() {
        guard timer == nil else { return }
        rebuild()
        startClock()
        screens = NotificationCenter.default.publisher(for: NSApplication.didChangeScreenParametersNotification)
            .sink { [weak self] _ in self?.rebuild() }
    }

    func startClock() {
        let t = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] timer in
            guard let self else { return }
            self.resting = false
            self.step()
            if self.model.canRest, self.drawing.store.items.isEmpty {
                self.resting = true
                timer.fireDate = self.model.visible ? Date(timeIntervalSinceNow: 1.0 / 12) : .distantFuture
            }
        }
        changes = model.objectWillChange.merge(with: drawing.store.objectWillChange).sink { [weak self] in
            guard let self, self.resting else { return }
            self.resting = false
            self.timer?.fireDate = Date()
        }
        timer = t
        RunLoop.main.add(t, forMode: .common)
    }

    public func hide() {
        timer?.invalidate()
        timer = nil
        screens = nil
        changes = nil
        retire()
        drawing.hide()
    }

    private func retire() {
        let ready = waiting?.ready
        endPress()
        ready?(false)
        // A hover can pause the deadline. Never transfer the old approval to a new window.
        model.answerConfirm(false)
        panels.forEach { $0.retire() }
        panels.removeAll()
        model.pillRect = nil
        model.parkedTip = nil
        lastPill = nil
        OwnWindows.setTakingClicks([])
    }

    /// Let the model see Let it Cook: include the overlay in screen capture.
    public func setVisibleToCapture(_ on: Bool) {
        visibleToCapture = on
        panels.forEach { $0.sharingType = on ? .readOnly : .none }
    }

    /// True when the user lets the model see Let it Cook: then anything on the
    /// pill can reach the model through a frame.
    public private(set) var visibleToCapture = false

    /// Window numbers to exclude from capture by id (belt and braces).
    public var windowNumbers: [Int] { panels.map(\.windowNumber) }

    func rebuild(_ next: [OverlayScreen] = OverlayScreen.current) {
        let previous = panels.map(\.surface)
        guard previous != next else { return }
        let parked = model.parkedTip.flatMap { tip in previous.first { $0.display.bounds.contains(tip) } }
        retire()
        if let parked, let home = next.first(where: { $0.display.id == parked.display.id }) {
            model.parkedTip = BuddyModel.parked(in: home.safe)
        }
        drawing.rebuild(next)
        panels = next.map { screen in
            let b = screen.display.bounds
            let local = screen.safe.offsetBy(dx: -b.minX, dy: -b.minY)
            let host = NSHostingView(rootView: OverlayRootView(model: model, origin: b.origin, size: b.size, safe: local))
            return OverlayPanel(screen, capture: visibleToCapture, host: host)
        }
    }

    func step() {
        let pointer = pointer(), now = BuddyModel.now
        let focus = model.anchor ?? model.parkedTip ?? pointer
        let area = panels.first { $0.surface.display.bounds.contains(focus) }
        model.advance(pointer: pointer, now: now, area: area?.surface.safe)
        drawing.step(pointer: pointer, now: now)
        routePill(pointer: pointer, now: now)
    }

    func routePill(pointer: CGPoint, now: Double) {
        // Keep the result visible across a fast acknowledgement and the remaining flight.
        if waiting == nil, model.clearance != nil, !model.showsPill || model.confirm != nil { endPress() }
        let pill = pill
        guard pill != nil || lastPill != nil || waiting != nil else { return }
        // The pill takes clicks once the pointer reaches it, so drive mode
        // treats it as a window on top even while the panel lets clicks through.
        if pill != lastPill {
            lastPill = pill
            OwnWindows.setTakingClicks(pill.map { [$0] } ?? [])
        }
        let overPill = pill?.contains(pointer) ?? false
        for panel in panels { panel.takeClicks(overPill, at: pointer) }
        // Resume only after AppKit and the worker agree on the visible hit area.
        guard let waiting else { return }
        let clear = !model.showsPill || pill.map { waiting.points.contains(where: $0.contains) } == false
        let blocked = overPill || model.confirm != nil || model.state == .waiting || now >= waiting.until
        guard clear || blocked else { return }
        self.waiting = nil
        waiting.ready(clear && !blocked)
    }
}
