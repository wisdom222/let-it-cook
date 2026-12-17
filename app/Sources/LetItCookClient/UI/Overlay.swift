import AppKit
import Combine
import SwiftUI

/// Shared by the companion and drawings. Both pass clicks through outside
/// their controls. Only the companion can take focus (for confirmations).
final class OverlayPanel: NSPanel {
    let bounds: CGRect
    let safe: CGRect
    private weak var drawings: DrawOverlayController?

    init(frame: CGRect, bounds: CGRect, safe: CGRect? = nil, capture: Bool,
         drawings: DrawOverlayController? = nil, host: NSView) {
        self.bounds = bounds
        self.safe = safe ?? bounds
        self.drawings = drawings
        super.init(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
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
        setFrame(frame, display: false)
        contentView = host
        orderFrontRegardless()
        OwnWindows.set(windowNumber, ignoresMouseEvents: true)
    }

    func retire() {
        orderOut(nil)
        OwnWindows.set(windowNumber, ignoresMouseEvents: false)  // the number may be reused
    }

    func takeClicks(_ active: Bool, at pointer: CGPoint) {
        let on = active && bounds.contains(pointer)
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
struct CompanionLayout: Layout {
    let center: CGPoint
    let safe: CGRect
    var left: Bool { center.x + 304 > safe.maxX && center.x > safe.midX }

    func frame(for size: CGSize) -> CGRect {
        let x = left ? center.x - size.width - 18 : center.x + 18
        let y = center.y - size.height / 2
        return CGRect(x: max(safe.minX, min(x, safe.maxX - size.width)),
                      y: max(safe.minY, min(y, safe.maxY - size.height)), width: size.width, height: size.height)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        proposal.replacingUnspecifiedDimensions()
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard let column = subviews.first else { return }
        let limit = ProposedViewSize(width: min(safe.width, 460), height: nil)
        let box = frame(for: column.sizeThatFits(limit))
        column.place(at: box.origin, anchor: .topLeading, proposal: limit)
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
        let layout = CompanionLayout(center: center, safe: safe)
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
                layout {
                    VStack(alignment: layout.left ? .trailing : .leading, spacing: 5) {
                        if let b = model.bubble, model.confirm == nil {
                            SpeechBubble(bubble: b, time: pose.time, tailOnLeft: !layout.left)
                                .frame(width: min(272, safe.width))
                                .allowsHitTesting(false)
                        }
                        PillContent(model: model, time: pose.time)
                            .background(GeometryReader { g in
                                Color.clear.preference(key: PillFrameKey.self, value: g.frame(in: .named("overlay")))
                            })
                    }
                    .fixedSize(horizontal: false, vertical: true)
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
                .onHover { model.hoverConfirm($0) }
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

/// Owns the overlay windows and steps the model at 60 Hz.
public final class OverlayController {
    public let model: BuddyModel
    /// The drawing layer: shapes, ink and the answer card (DrawOverlay.swift).
    public let drawing = DrawOverlayController()
    private var panels: [OverlayPanel] = []
    private var timer: Timer?
    private var screens: AnyCancellable?
    private var lastPill: CGRect?

    deinit { timer?.invalidate() }

    public init(model: BuddyModel = BuddyModel()) {
        self.model = model
    }

    public func show() {
        guard timer == nil else { return }
        drawing.show()
        rebuild()
        let t = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in self?.step() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
        screens = NotificationCenter.default.publisher(for: NSApplication.didChangeScreenParametersNotification)
            .sink { [weak self] _ in
                self?.drawing.rebuild()
                self?.rebuild()
            }
    }

    public func hide() {
        timer?.invalidate()
        timer = nil
        screens = nil
        panels.forEach { $0.retire() }
        panels.removeAll()
        lastPill = nil
        OwnWindows.setTakingClicks([])
        drawing.hide()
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

    func rebuild() {
        panels.forEach { $0.retire() }
        panels = NSScreen.screens.map { screen in
            let id = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value ?? CGMainDisplayID()
            let b = CGDisplayBounds(id)
            let visible = screen.visibleFrame
            let safe = CGRect(x: visible.minX - screen.frame.minX, y: screen.frame.maxY - visible.maxY,
                              width: visible.width, height: visible.height).insetBy(dx: 8, dy: 8)
            let host = NSHostingView(rootView: OverlayRootView(model: model, origin: b.origin, size: b.size, safe: safe))
            return OverlayPanel(frame: screen.frame, bounds: b, safe: safe.offsetBy(dx: b.minX, dy: b.minY),
                                capture: visibleToCapture, host: host)
        }
    }

    func step() {
        let pointer = Displays.pointer, now = BuddyModel.now
        let area = panels.first { $0.bounds.contains(model.anchor ?? pointer) }
        model.advance(pointer: pointer, now: now, area: area?.safe)
        drawing.step(pointer: pointer, now: now)
        // Clicks pass through except over a pill.
        let pill = model.showsPill ? model.pillRect?.insetBy(dx: -2, dy: -2) : nil
        guard pill != nil || lastPill != nil else { return }
        // The pill takes clicks once the pointer reaches it, so drive mode
        // treats it as a window on top even while the panel lets clicks through.
        if pill != lastPill {
            lastPill = pill
            OwnWindows.setTakingClicks(pill.map { [$0] } ?? [])
        }
        let overPill = pill?.contains(pointer) ?? false
        for panel in panels { panel.takeClicks(overPill, at: pointer) }
    }
}
