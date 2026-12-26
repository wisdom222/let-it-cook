import CoreGraphics
import Foundation
import LetItCookCore

/// Visible document windows in front-to-back order. Drive's obstruction
/// check separately includes panels, banners and higher window levels.
struct AppWindow: Equatable {
    let id: CGWindowID
    let pid: pid_t
    let frame: CGRect
    var bounds: CaptureSource.Bounds { (frame.minX, frame.minY, frame.width, frame.height) }

    static func at(_ point: CGPoint, excluding pid: pid_t = getpid()) -> AppWindow? {
        visible().first { $0.pid != pid && $0.frame.contains(point) }
    }

    /// Only request windows with drawings. A hidden window can omit the onscreen flag.
    static func lookup(_ ids: Set<CGWindowID>) -> [CGWindowID: AppWindow]? {
        guard !ids.isEmpty, !ids.contains(kCGNullWindowID) else { return [:] }
        // Core Graphics expects raw window IDs, without object retain callbacks.
        guard let request = CFArrayCreateMutable(nil, ids.count, nil) else { return nil }
        for id in ids { CFArrayAppendValue(request, UnsafeRawPointer(bitPattern: Int(id))) }
        guard let rows = CGWindowListCreateDescriptionFromArray(request) as NSArray? else { return nil }
        var found = [CGWindowID: AppWindow]()
        for w in visible(in: rows, requireVisibleFlag: true) where ids.contains(w.id) { found[w.id] = w }
        return found
    }

    static func visible(pid: pid_t? = nil, in rows: NSArray? = nil, requireVisibleFlag: Bool = false,
                        panels: Bool = false) -> some Sequence<AppWindow> {
        // Bridge only the rows we visit. A point lookup stops on the first match.
        let list = rows ?? CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as NSArray? ?? []
        return list.lazy.compactMap { item -> AppWindow? in
            guard let row = item as? NSDictionary, let owner = row[kCGWindowOwnerPID] as? pid_t,
                  owner > 0, pid == nil || pid == owner, row[kCGWindowIsOnscreen] as? Bool ?? !requireVisibleFlag,
                  panels || row[kCGWindowLayer] as? Int == 0, (row[kCGWindowAlpha] as? Double ?? 1) > 0,
                  let id = row[kCGWindowNumber] as? CGWindowID, id != kCGNullWindowID,
                  let r = rect(row)
            else { return nil }
            return AppWindow(id: id, pid: owner, frame: r)
        }
    }

    static func rect(_ row: NSDictionary, allowEmpty: Bool = false) -> CGRect? {
        guard let bounds = row[kCGWindowBounds] as? NSDictionary, let r = CGRect(dictionaryRepresentation: bounds),
              r.size.width >= 0, r.size.height >= 0, allowEmpty || !r.isEmpty,
              r.minX.isFinite, r.minY.isFinite, r.maxX.isFinite, r.maxY.isFinite
        else { return nil }
        return r
    }

    /// Stay inside the pointed window. A panel above it can narrow the patch or block it.
    func readRegion(at p: (x: Int, y: Int), mapping m: Mapping, stack: [AppWindow]) -> [Int]? {
        guard let index = stack.firstIndex(of: self) else { return nil }
        let d = m.display, sx = Double(m.shotW) / d.widthPt, sy = Double(m.shotH) / d.heightPt
        let rx = min(96, m.shotW / 4), ry = min(64, m.shotH / 4)
        var crop = frame.intersection(d.bounds)
        let center = m.toGlobal(Double(p.x), Double(p.y))
        for w in stack[..<index] where crop.intersects(w.frame) {
            let b = w.frame
            if b.maxX <= center.x { crop = crop.divided(atDistance: b.maxX - crop.minX, from: .minXEdge).remainder }
            else if b.minX > center.x { crop = crop.divided(atDistance: crop.maxX - b.minX, from: .maxXEdge).remainder }
            else if b.maxY <= center.y { crop = crop.divided(atDistance: b.maxY - crop.minY, from: .minYEdge).remainder }
            else if b.minY > center.y { crop = crop.divided(atDistance: crop.maxY - b.minY, from: .maxYEdge).remainder }
            else { return nil }
        }
        guard !crop.isEmpty else { return nil }
        let x = max(0, p.x - rx, Int(ceil((crop.minX - d.x) * sx)))
        let y = max(0, p.y - ry, Int(ceil((crop.minY - d.y) * sy)))
        let right = min(m.shotW, p.x + rx, Int(floor((crop.maxX - d.x) * sx)))
        let bottom = min(m.shotH, p.y + ry, Int(floor((crop.maxY - d.y) * sy)))
        guard x <= p.x, p.x < right, y <= p.y, p.y < bottom, right - x >= 8, bottom - y >= 8 else { return nil }
        return [x, y, right - x, bottom - y]
    }
}

/// Let it Cook's own windows as the drive-mode click check sees them. AppKit
/// state lives on the main thread, but commands run on the input queue, and
/// `ClientSession.halt` waits on that queue from main, so the check cannot
/// ask main. The overlay publishes here instead and the check reads a copy.
public enum OwnWindows {
    private static let lock = NSLock()
    private static var clickThrough: Set<Int> = []
    private static var takingClicks: [String: [CGRect]] = [:]

    /// Record whether window `number` ignores mouse events right now.
    public static func set(_ number: Int, ignoresMouseEvents: Bool) {
        guard number > 0 else { return }
        lock.withLock {
            if ignoresMouseEvents { clickThrough.insert(number) } else { clickThrough.remove(number) }
        }
    }

    /// Parts of click-through windows that still take clicks (Quartz global
    /// points), e.g. the overlay's pill, which turns mouse events on as soon
    /// as the pointer reaches it. Each `source` (the pill, the drawings)
    /// keeps its own list.
    public static func setTakingClicks(_ rects: [CGRect], source: String = "pill") {
        lock.withLock { takingClicks[source] = rects.isEmpty ? nil : rects }
    }

    public static func snapshot() -> (clickThrough: Set<Int>, takingClicks: [CGRect]) {
        lock.withLock { (clickThrough, takingClicks.keys.sorted().flatMap { takingClicks[$0] ?? [] }) }
    }

    /// The drawing layer's windows and whether frames may show them
    /// (Settings > Drawings: "Let the model see its drawings"). Read by the
    /// capture filter.
    private static var drawWindows: [UInt32] = []
    private static var drawVisible = true

    public static func setDrawWindows(_ ids: [UInt32], visible: Bool) {
        lock.withLock {
            drawWindows = ids
            drawVisible = visible
        }
    }

    public static func drawLayer() -> (ids: [UInt32], visible: Bool) {
        lock.withLock { (drawWindows, drawVisible) }
    }
}
