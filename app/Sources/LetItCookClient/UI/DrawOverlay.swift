import AppKit
import LetItCookCore
import SwiftUI

/// Every drawing on screen. Main thread only.
public final class DrawingStore: ObservableObject {
    @Published public private(set) var board = DrawBoard() { didSet { layout = nil } }
    fileprivate var layout: DrawHitTest? { didSet { lastPointer = nil } }
    fileprivate var lastPointer: CGPoint?
    @Published fileprivate var answerScreen: CGRect?
    @Published public private(set) var now: Double = 0
    /// The drawing under the pointer (shows its close button).
    @Published public var hover: String?
    /// The user turned drawing off: new lines are refused with draw_paused.
    @Published public private(set) var paused = false
    /// Card and answer frames as laid out (global points), for clicks.
    public var cardFrames: [String: CGRect] = [:] { didSet { lastPointer = nil } }
    /// Elements drawings follow (`box #N`), re-read by the tracker.
    var elements: [String: AXNode] = [:]
    public typealias Window = (id: UInt32, origin: CGPoint, pid: pid_t)
    var windows: [String: Window] = [:]
    /// What the brain should hear: cleared, dismissed, moved, paused.
    public var onEvent: ((DrawEvent) -> Void)?

    public init() {}

    public var items: [DrawItem] { board.items }

    /// Add a drawing. Throws `draw_limit` (too many kept or on screen) or `draw_paused`.
    public func add(_ item: DrawItem, element: AXNode? = nil, window: Window? = nil) throws {
        if paused { throw DrawError.limit("draw_paused: the user turned drawing off") }
        let evicted = try board.add(item)
        for id in evicted { forget(id) }
        elements[item.id] = element
        windows[item.id] = element == nil ? window : nil
        now = BuddyModel.now
    }

    func forget(_ id: String) {
        elements[id] = nil
        windows[id] = nil
        cardFrames[id] = nil
        lastMoved[id] = nil
        if hover == id { hover = nil }
    }

    /// `erase @id`: true when there was one.
    @discardableResult
    public func erase(name: String) -> Bool {
        guard let it = board.erase(name: name) else { return false }
        forget(it.id)
        return true
    }

    /// `erase X Y W H` (global points).
    @discardableResult
    public func erase(touching r: CGRect) -> Int {
        let gone = board.erase(touching: r)
        gone.forEach { forget($0.id) }
        return gone.count
    }

    /// `clear` (the model) or Esc and the menu (the user, who the brain hears about).
    public func clear(byUser: Bool) {
        let names = board.items.compactMap(\.name)
        guard board.clear() > 0 else { return }
        elements.removeAll()
        windows.removeAll()
        cardFrames.removeAll()
        lastMoved.removeAll()
        hover = nil
        if byUser { onEvent?(DrawEvent(kind: .cleared, ids: names, byUser: true)) }
    }

    /// A click on a drawing, its close button or "Erase this drawing".
    public func dismiss(id: String, byUser: Bool = true) {
        guard let it = board.dismiss(id: id) else { return }
        forget(id)
        onEvent?(DrawEvent(kind: .dismissed, ids: it.name.map { [$0] } ?? [], byUser: byUser))
    }

    /// "Erase drawings in this window", or the window closed.
    public func dismiss(window: UInt32, byUser: Bool) {
        let gone = board.dismiss(window: window)
        guard !gone.isEmpty else { return }
        gone.forEach { forget($0.id) }
        onEvent?(DrawEvent(kind: .dismissed, ids: gone.compactMap(\.name), byUser: byUser))
    }

    public func setPaused(_ on: Bool) {
        guard on != paused else { return }
        paused = on
        if on { clear(byUser: false) }
        onEvent?(DrawEvent(kind: on ? .paused : .resumed, byUser: true))
    }

    /// Drawings that moved and when they last did (item id -> time). The
    /// brain hears one `moved` per drawing once it has stood still for
    /// `settle` seconds, not one per tracker tick while a window is dragged.
    var lastMoved: [String: Double] = [:]
    static let settle = 0.5

    func setPlace(id: String, _ place: DrawPlacement, at t: Double = BuddyModel.now) {
        board.setPlace(id: id, place)
        lastMoved[id] = t
    }

    /// Tell the brain about drawings that moved and have now settled: one
    /// event for the named ones (each id once) and one for unnamed ones.
    func settleMoves(at t: Double) {
        guard !lastMoved.isEmpty else { return }
        let settled = items.filter { item in lastMoved[item.id].map { t - $0 >= Self.settle } == true }
        for item in settled { lastMoved[item.id] = nil }
        let names = settled.compactMap(\.name)
        if !names.isEmpty { onEvent?(DrawEvent(kind: .moved, ids: names, byUser: false)) }
        if names.count < settled.count { onEvent?(DrawEvent(kind: .moved, byUser: false)) }
    }

    /// Publish only during drawing and fades, including the final frame.
    func tick(_ t: Double) {
        settleMoves(at: t)
        if items.contains(where: { $0.gone(at: t) }) { board.expire(at: t).forEach { forget($0.id) } }
        if items.contains(where: { t > $0.until || (t >= $0.start && now < $0.start + max($0.drawTime, DrawItem.fadeIn)) }) {
            lastPointer = nil  // opacity affects hit testing
            now = t
        }
    }
}

/// What is under a point on the drawing layer.
enum DrawHit: Equatable {
    case shape(String)
    case close(String)
    case card(String)

    var id: String {
        switch self {
        case .shape(let i), .close(let i), .card(let i): return i
        }
    }
}

struct DrawHitTest {
    // Text measurement and stroking depend on placement, not pointer motion.
    let regions: [(item: DrawItem, solids: [CGRect], band: CGPath?)]

    init(_ items: [DrawItem], bounds: (CGPoint) -> CGRect?) {
        regions = items.reversed().map { it in
            let solids = it.isCard ? [] : Self.solids(it, bounds: bounds(it.place.anchor))
            let band = it.path?.cgPath.copy(strokingWithWidth: max(12, it.lineWidth + 8), lineCap: .round,
                                            lineJoin: .round, miterLimit: 4)
            return (it, solids, band)
        }
    }

    /// Topmost first. Cards take the whole card; shapes only their outline
    /// (a 12 pt band), label, badge or close button, so the inside of a box
    /// stays click-through for the app under it.
    func hit(_ p: CGPoint, cards: [String: CGRect], hover: String?, time: Double) -> DrawHit? {
        if let h = hover, let it = regions.first(where: { $0.item.id == h })?.item, !it.isCard,
           DrawMetrics.closeRect(for: it).insetBy(dx: -3, dy: -3).contains(p) {
            return .close(h)
        }
        for (it, solids, band) in regions where it.opacity(at: time) > 0.3 {
            if it.isCard {
                if let r = cards[it.id], r.contains(p) { return .card(it.id) }
                continue
            }
            if solids.contains(where: { $0.contains(p) }) || band?.contains(p) == true { return .shape(it.id) }
        }
        return nil
    }

    static func solids(_ it: DrawItem, bounds: CGRect?) -> [CGRect] {
        let a = it.place.anchor
        switch it.spec.shape {
        case .step:
            var out = [CGRect(x: a.x - 13, y: a.y - 13, width: 26, height: 26)]
            if let l = it.spec.text, !l.isEmpty {
                var at = DrawMetrics.labelAnchor(for: it, bounds: bounds)
                if it.spec.icon != nil { at.x += 9 }
                out.append(DrawMetrics.labelRect(l, icon: it.spec.icon, at: at))
            }
            return out
        case .label:
            return [DrawMetrics.labelRect(it.spec.text ?? "", icon: it.spec.icon, at: a)]
        case .text:
            let s = DrawMetrics.textSize(it.spec.text ?? "", font: DrawMetrics.textFont)
            return [CGRect(x: a.x, y: a.y - s.height / 2, width: s.width + DrawMetrics.markSpan, height: s.height)]
        default:
            if let l = it.spec.text, !l.isEmpty {
                return [DrawMetrics.labelRect(l, icon: nil, at: DrawMetrics.labelAnchor(for: it, bounds: bounds))]
            }
            return []
        }
    }
}

/// Hosting view that takes the first click (the panel is never key).
final class FirstClickHostingView<V: View>: NSHostingView<V> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

/// Owns the drawing panels, steps them with the companion's 60 Hz timer,
/// routes clicks, follows windows and elements, and tells capture which
/// windows are the drawing layer.
public final class DrawOverlayController {
    public let store: DrawingStore
    var panels: [OverlayPanel] = []
    private var hadDrawings = false
    var displays: [DisplayGeometry] = [] {
        didSet {
            store.layout = nil
            store.cardFrames.removeAll()
            store.hover = nil
            store.answerScreen = nil
            OwnWindows.setTakingClicks([], source: "drawings")
        }
    }
    var lastTrack: Double = 0
    var tracking = false
    let trackQueue = DispatchQueue(label: "letitcook.draw.track")

    /// Frames sent to the model include the drawings (default on).
    public private(set) var visibleToModel = true
    public static let windowsChanged = Notification.Name("LetItCookDrawWindowsChanged")

    public init(store: DrawingStore = DrawingStore()) { self.store = store }

    public var windowNumbers: [UInt32] { panels.map { UInt32($0.windowNumber) } }

    public func setVisibleToModel(_ on: Bool) {
        visibleToModel = on
        panels.forEach { $0.sharingType = on ? .readOnly : .none }
        publish()
    }

    func publish() {
        OwnWindows.setDrawWindows(windowNumbers, visible: visibleToModel)
        NotificationCenter.default.post(name: Self.windowsChanged, object: nil)
    }

    public func show() { rebuild(OverlayScreen.current) }
    public func hide() { rebuild([]) }

    func rebuild(_ screens: [OverlayScreen]) {
        panels.forEach { $0.retire() }
        displays = screens.map(\.display)
        panels = screens.map { screen in
            let bounds = screen.display.bounds
            let host = FirstClickHostingView(rootView: DrawLayerView(store: store, bounds: bounds, safe: screen.safe, controller: self))
            return OverlayPanel(screen, capture: visibleToModel, drawings: self, host: host)
        }
        publish()
    }

    func bounds(for p: CGPoint) -> CGRect? {
        OverlayGeometry.display(for: p, in: displays).map(OverlayGeometry.frame(of:))
    }

    private var layout: DrawHitTest {
        if let cached = store.layout { return cached }
        let current = DrawHitTest(store.items, bounds: bounds(for:))
        store.layout = current
        return current
    }

    /// One frame (main thread, 60 Hz).
    func step(pointer: CGPoint, now t: Double) {
        guard hadDrawings || !store.items.isEmpty else { return }
        store.tick(t)
        let items = store.items
        hadDrawings = !items.isEmpty
        if t - lastTrack > 0.125, !store.windows.isEmpty || !store.elements.isEmpty {
            lastTrack = t
            track()
        }
        guard pointer != store.lastPointer else { return }
        if items.contains(where: \.isFreeAnswer), let screen = bounds(for: pointer), screen != store.answerScreen {
            for item in items where item.isFreeAnswer { store.cardFrames[item.id] = nil }
            store.answerScreen = screen
        }
        let hit = layout.hit(pointer, cards: store.cardFrames, hover: store.hover, time: t)
        store.lastPointer = pointer
        let hover: String? = { if case .shape(let i)? = hit { return i }; if case .close(let i)? = hit { return i }; return nil }()
        if hover != store.hover { store.hover = hover }
        for panel in panels { panel.takeClicks(hit != nil, at: pointer) }
        // Drive mode treats these as windows on top (OwnWindows).
        var rects = Array(store.cardFrames.values)
        if let h = store.hover, let region = layout.regions.first(where: { $0.item.id == h }) {
            rects.append(DrawMetrics.closeRect(for: region.item))
            rects += region.solids
        }
        OwnWindows.setTakingClicks(rects, source: "drawings")
    }

    // MARK: clicks

    /// Left click: dismiss. Right click: the menu. Cards handle their own clicks.
    func handle(_ e: NSEvent, in panel: OverlayPanel) -> Bool {
        guard e.type == .leftMouseDown || e.type == .rightMouseDown else { return false }
        let p = Displays.pointer
        guard let hit = layout.hit(p, cards: store.cardFrames, hover: store.hover, time: BuddyModel.now) else { return false }
        let right = e.type == .rightMouseDown || e.modifierFlags.contains(.control)
        switch hit {
        case .card:
            if right { menu(for: hit.id, event: e, in: panel); return true }
            return false
        case .close(let id):
            store.dismiss(id: id)
            return true
        case .shape(let id):
            if right { menu(for: id, event: e, in: panel) } else { store.dismiss(id: id) }
            return true
        }
    }

    func menu(for id: String, event: NSEvent, in panel: OverlayPanel) {
        let m = NSMenu(title: "Drawing")
        m.addItem(BlockMenuItem("Erase this drawing") { [weak self] in self?.store.dismiss(id: id) })
        if let w = store.items.first(where: { $0.id == id })?.window {
            m.addItem(BlockMenuItem("Erase drawings in this window") { [weak self] in self?.store.dismiss(window: w, byUser: true) })
        }
        m.addItem(BlockMenuItem("Erase all drawings") { [weak self] in self?.store.clear(byUser: true) })
        if let v = panel.contentView { NSMenu.popUpContextMenu(m, with: event, for: v) }
    }

    // MARK: following windows and elements

    /// The frontmost normal window under `p` that is not ours: its id and origin.
    public static func window(at p: CGPoint, excluding pid: pid_t = getpid()) -> DrawingStore.Window? {
        AppWindow.at(p, excluding: pid).map { ($0.id, $0.frame.origin, $0.pid) }
    }

    /// Sample each window once. A slow query belongs to the exact drawings
    /// present at its start, even if another one later uses the same name.
    func track() {
        guard !tracking else { return }
        tracking = true
        let windows = store.windows, elements = store.elements
        trackQueue.async { [weak self] in
            let visible = AppWindow.lookup(Set(windows.values.map(\.id)))
            let frames = elements.mapValues(\.frame)
            DispatchQueue.main.async {
                self?.tracking = false
                self?.apply(windows, visible: visible, frames: frames)
            }
        }
    }

    func apply(_ anchors: [String: DrawingStore.Window], visible: [UInt32: AppWindow]?,
               frames: [String: CGRect?], now: Double = BuddyModel.now) {
        for item in store.items {
            let id = item.id
            if let old = anchors[id], let visible {
                guard let w = visible[old.id], w.pid == old.pid else { store.dismiss(id: id, byUser: false); continue }
                let dx = w.frame.minX - old.origin.x, dy = w.frame.minY - old.origin.y
                guard abs(dx) > 0.5 || abs(dy) > 0.5 else { continue }
                store.windows[id]?.origin = w.frame.origin
                store.setPlace(id: id, item.place.offsetBy(dx: dx, dy: dy), at: now)
            } else if let frame = frames[id] {
                guard let f = frame, f.size.width > 0, f.size.height > 0, f.maxX.isFinite, f.maxY.isFinite,
                      let place = DrawGeometry.place(item.spec, mapping: nil, element: f,
                                                     bounds: bounds(for: CGPoint(x: f.midX, y: f.midY))) else {
                    store.dismiss(id: id, byUser: false)
                    continue
                }
                if place != item.place { store.setPlace(id: id, place, at: now) }
            }
        }
    }
}

/// The panel's root: re-renders on every store change (60 Hz while drawings animate).
struct DrawLayerView: View {
    @ObservedObject var store: DrawingStore
    let bounds: CGRect
    var safe: CGRect?
    weak var controller: DrawOverlayController?

    var body: some View {
        DrawLayerContent(items: store.items.filter { touches($0) }, time: store.now, bounds: bounds, safe: safe, hover: store.hover,
                         onDismiss: { [weak store] id in store?.dismiss(id: id) },
                         onCardFrame: { [weak store] id, r in
                             if let store, store.items.contains(where: { $0.id == id }) { store.cardFrames[id] = r }
                         })
    }

    func touches(_ it: DrawItem) -> Bool {
        if it.isCard {
            // A card belongs to the display of its anchor (or the pointer's, for an answer without one).
            guard let target = it.cardTarget else { return store.answerScreen == bounds }
            return controller?.bounds(for: CGPoint(x: target.midX, y: target.midY)) == bounds
        }
        return bounds.intersects(it.place.rect.insetBy(dx: -40, dy: -40)) || bounds.contains(it.place.anchor)
    }
}

final class BlockMenuItem: NSMenuItem {
    let block: () -> Void
    init(_ title: String, _ block: @escaping () -> Void) {
        self.block = block
        super.init(title: title, action: #selector(run), keyEquivalent: "")
        target = self
    }

    required init(coder: NSCoder) { fatalError("not used") }
    @objc func run() { block() }
}

/// Password fields of an app: their frames only (never their values), so
/// nothing is drawn over one.
public enum SecureFields {
    public static func rects(pid: pid_t, maxNodes: Int = 3000) -> [CGRect] {
        var out: [CGRect] = []
        var seen = 0
        var stack = AXNode.application(pid: pid).windows
        while let n = stack.popLast(), seen < maxNodes {
            seen += 1
            if n.isSecure {
                if let f = n.frame { out.append(f) }
                continue  // nothing under a password field is read
            }
            stack.append(contentsOf: n.children)
        }
        return out
    }

    /// True when the drawing's ink would cover part of a password field.
    public static func covers(_ place: DrawPlacement, shape: DrawShape, fields: [CGRect]) -> Bool {
        guard !fields.isEmpty else { return false }
        let r: CGRect
        switch shape {
        case .step, .label, .text, .card, .answer:
            r = CGRect(x: place.anchor.x - 14, y: place.anchor.y - 14, width: 28, height: 28).union(place.rect)
        default:
            r = place.rect.insetBy(dx: -4, dy: -4)
        }
        return fields.contains { $0.intersects(r) }
    }
}
