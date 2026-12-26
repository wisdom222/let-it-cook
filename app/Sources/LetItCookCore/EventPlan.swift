import Foundation

/// One OS input event. Pure value, so dry-run, tests and live backends see
/// exactly the same plan. Mirrors `act/events.py`.
public struct OSEvent: Equatable, Sendable {
    public enum Kind: String, Sendable {
        case mouseMove = "mouse_move", mouseDown = "mouse_down", mouseUp = "mouse_up", mouseDrag = "mouse_drag"
        case keyDown = "key_down", keyUp = "key_up", scroll, unicode, sleep
    }

    public var kind: Kind
    public var x: Double?
    public var y: Double?
    public var button: MouseButton = .left
    public var clickState: Int = 1
    public var keyCode: UInt16?
    public var key: String?
    public var flags: UInt64 = 0
    public var text: String?
    public var dx: Int = 0
    public var dy: Int = 0
    public var ms: Int = 0

    public init(_ kind: Kind, x: Double? = nil, y: Double? = nil, button: MouseButton = .left, clickState: Int = 1,
                key: String? = nil, flags: UInt64 = 0, text: String? = nil, dx: Int = 0, dy: Int = 0, ms: Int = 0)
    {
        self.kind = kind
        self.x = x
        self.y = y
        self.button = button
        self.clickState = clickState
        self.key = key
        self.keyCode = key.flatMap { Keys.codes[$0] }
        self.flags = flags
        self.text = text
        self.dx = dx
        self.dy = dy
        self.ms = ms
    }

    public var describe: String {
        let fl = flags != 0 ? " flags=0x\(String(flags, radix: 16))" : ""
        switch kind {
        case .mouseMove, .mouseDown, .mouseUp, .mouseDrag:
            let at = (x != nil && y != nil) ? String(format: "%.1f,%.1f", x!, y!) : "cursor"
            let btn = kind == .mouseMove ? "" : " \(button.rawValue)"
            let n = (kind == .mouseDown || kind == .mouseUp) && clickState > 1 ? " n=\(clickState)" : ""
            return "\(kind.rawValue)(\(at))\(btn)\(n)\(fl)"
        case .keyDown, .keyUp:
            return "\(kind.rawValue)(\(key ?? "?")=0x\(String(format: "%02x", keyCode ?? 0)))\(fl)"
        case .scroll:
            return String(format: "scroll(%.1f,%.1f dx=%d dy=%d)", x ?? 0, y ?? 0, dx, dy)
        case .unicode: return "unicode(\(text?.unicodeScalars.count ?? 0) chars)"
        case .sleep:
            return "sleep(\(ms)ms)"
        }
    }
}

/// Keys and mouse button the agent is holding, in press order.
public struct HeldState: Equatable, Sendable {
    public var keys: [String] = []
    public var button: MouseButton?

    public init() {}

    public var modifiers: [String] { keys.filter(Keys.isModifier) }
    public var flags: UInt64 { Keys.flags(for: keys) }
    public var isEmpty: Bool { keys.isEmpty && button == nil }

    /// Names reported in `computer.input.nack.released`, e.g. ["shift", "mouse_left"].
    public var names: [String] { keys + (button.map { ["mouse_\($0.rawValue)"] } ?? []) }
}

public enum EventPlanner {
    public static let scrollPxPerLine = 40
    public static let typeChunk = 20  // CGEventKeyboardSetUnicodeString takes up to 20 UTF-16 units
    private static let glyphs = try! NSRegularExpression(pattern: #"\X"#)

    public enum PlanError: Error, Equatable { case noMapping }

    /// Translate one command into OS events. Mutates `held` for hold/release.
    public static func plan(_ cmd: Command, mapping: Mapping?, held: inout HeldState) throws -> [OSEvent] {
        let f = held.flags
        func g(_ x: Int, _ y: Int) throws -> (Double, Double) {
            guard let m = mapping else { throw PlanError.noMapping }
            let p = m.toGlobal(Double(x), Double(y))
            return (p.x, p.y)
        }
        switch cmd {
        case .move(let x, let y):
            let (gx, gy) = try g(x, y)
            if let b = held.button { return [OSEvent(.mouseDrag, x: gx, y: gy, button: b, flags: f)] }
            return [OSEvent(.mouseMove, x: gx, y: gy, flags: f)]
        case .click(let x, let y, let button, let count):
            let (gx, gy) = try g(x, y)
            var evs = [OSEvent(.mouseMove, x: gx, y: gy, flags: f)]
            for n in 1...count {
                evs.append(OSEvent(.mouseDown, x: gx, y: gy, button: button, clickState: n, flags: f))
                evs.append(OSEvent(.mouseUp, x: gx, y: gy, button: button, clickState: n, flags: f))
            }
            return evs
        case .double(let x, let y):
            return try plan(.click(x: x, y: y, button: .left, count: 2), mapping: mapping, held: &held)
        case .drag(let x1, let y1, let x2, let y2):
            let (ax, ay) = try g(x1, y1)
            let (bx, by) = try g(x2, y2)
            var evs = [OSEvent(.mouseMove, x: ax, y: ay, flags: f), OSEvent(.mouseDown, x: ax, y: ay, flags: f), OSEvent(.sleep, ms: 50)]
            let steps = 8
            for i in 1...steps {
                let t = Double(i) / Double(steps)
                evs.append(OSEvent(.mouseDrag, x: ax + (bx - ax) * t, y: ay + (by - ay) * t, flags: f))
                evs.append(OSEvent(.sleep, ms: 12))
            }
            evs.append(OSEvent(.mouseUp, x: bx, y: by, flags: f))
            return evs
        case .scroll(let x, let y, let dx, let dy):
            let (gx, gy) = try g(x, y)
            func lines(_ d: Int) -> Int {
                guard d != 0 else { return 0 }
                let l = -Int((Double(d) / Double(scrollPxPerLine)).rounded())
                return l != 0 ? l : (d > 0 ? -1 : 1)
            }
            return [OSEvent(.mouseMove, x: gx, y: gy, flags: f), OSEvent(.scroll, x: gx, y: gy, flags: f, dx: lines(dx), dy: lines(dy))]
        case .type(let text):
            let units = text.utf16, length = units.count
            if length <= typeChunk { return text.isEmpty ? [] : [OSEvent(.unicode, flags: f, text: text)] }
            var evs: [OSEvent] = []
            var start = text.startIndex, offset = 0
            func emit(to end: Int) {
                while offset < end {
                    var n = min(typeChunk, end - offset)
                    var cut = units.index(start, offsetBy: n)
                    // A single long grapheme may span events. Never split a surrogate pair.
                    if cut.samePosition(in: text.unicodeScalars) == nil { units.formIndex(before: &cut); n -= 1 }
                    evs.append(OSEvent(.unicode, flags: f, text: String(text.unicodeScalars[start..<cut])))
                    start = cut; offset += n
                }
            }
            // As in act/events.py, only ask ICU about text outside these single-unit ranges.
            if !units.allSatisfy({ unit in
                switch unit {
                case 32...126, 0x3000...0x301F, 0x3400...0x9FFF, 0xFF01...0xFF5E: return true
                default: return false
                }
            }) {
                for m in glyphs.matches(in: text, range: NSRange(0..<length)) where m.range.upperBound - offset > typeChunk {
                    emit(to: m.range.location)
                }
            }
            emit(to: length)
            return evs
        case .press(let keys):
            let mods = keys.filter { Keys.isModifier($0) && !held.keys.contains($0) }
            var evs: [OSEvent] = []
            var acc = f
            for m in mods {
                acc |= Keys.flags(for: [m])
                evs.append(OSEvent(.keyDown, key: m, flags: acc))
            }
            for k in keys where !Keys.isModifier(k) {
                evs.append(OSEvent(.keyDown, key: k, flags: acc))
                if !held.keys.contains(k) { evs.append(OSEvent(.keyUp, key: k, flags: acc)) }
            }
            for m in mods.reversed() {
                acc &= ~Keys.flags(for: [m]) | f
                evs.append(OSEvent(.keyUp, key: m, flags: acc))
            }
            return evs
        case .holdMouse(let button):
            if held.button != nil { return [] }
            held.button = button
            return [OSEvent(.mouseDown, button: button, flags: f)]
        case .releaseMouse:
            guard let b = held.button else { return [] }
            held.button = nil
            return [OSEvent(.mouseUp, button: b, flags: f)]
        case .hold(let k):
            if held.keys.contains(k) { return [] }
            held.keys.append(k)
            return [OSEvent(.keyDown, key: k, flags: held.flags)]
        case .release(let k):
            if k == "all" { return releaseAll(&held) }
            guard let i = held.keys.firstIndex(of: k) else { return [] }
            held.keys.remove(at: i)
            return [OSEvent(.keyUp, key: k, flags: held.flags)]
        case .wait(let ms):
            return [OSEvent(.sleep, ms: ms)]
        case .inspect, .say, .done, .note, .taskAdd, .taskActivate, .taskDone,
             .pressElement, .typeElement, .focusElement, .open, .copyRegion,
             .pointAt, .pointElement, .draw, .clearInk:
            return []  // No keyboard or pointer events.
        }
    }

    /// Release everything held: mouse button first, then keys in reverse press order.
    /// `at` (global points) is where the button went down: the button is
    /// dragged back there and let go there, since a button fires where it is
    /// released. Without it the button goes up wherever the pointer is.
    public static func releaseAll(_ held: inout HeldState, at: (x: Double, y: Double)? = nil) -> [OSEvent] {
        var evs: [OSEvent] = []
        if let b = held.button {
            if let p = at {
                evs.append(OSEvent(.mouseDrag, x: p.x, y: p.y, button: b, flags: held.flags))
                evs.append(OSEvent(.mouseUp, x: p.x, y: p.y, button: b, flags: held.flags))
            } else {
                evs.append(OSEvent(.mouseUp, button: b))
            }
            held.button = nil
        }
        while let k = held.keys.popLast() {
            evs.append(OSEvent(.keyUp, key: k, flags: held.flags))
        }
        return evs
    }
}
