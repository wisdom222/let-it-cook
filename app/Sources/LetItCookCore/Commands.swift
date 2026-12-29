import Foundation

/// Line-command grammar, mirror of `letitcook/commands.py`.
///
///     move X Y            click X Y [left|right|middle] [xN]     double X Y
///     drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
///     press KEY[+KEY]     hold KEY | release KEY                  wait MS
///     hold mouse [left|right|middle] | release mouse
///     inspect X Y W H     say "short spoken reply"                done "summary"
///     task add "..." | task activate ID | task done ID | note "..."
///     press #N | click #N    type #N "text"    focus #N   (element N of the
///                                                         ax.elements table)
///     open "Safari" | open "Downloads"   (open an app or a folder, see OpenTarget)
///     point X Y ["label"] | point #N ["label"]           (show, never act)
///     circle X Y R    arrow X1 Y1 X2 Y2    highlight X Y W H    clear
///     box, ellipse, line, stroke, step, label, card, text, pen, marker,
///     erase, answer                                       (drawings and the
///                                                          answer card, see
///                                                          Draw.swift; `ink `
///                                                          prefix accepted)
///
/// Lenient like the Python parser: bullets, numbering, backticks, commas,
/// `click(10, 20)` and smart quotes are accepted; prose returns nil.
public enum MouseButton: String, Codable, Sendable { case left, right, middle }

public enum Command: Equatable, Sendable {
    case move(x: Int, y: Int)
    case click(x: Int, y: Int, button: MouseButton, count: Int)
    case double(x: Int, y: Int)
    case drag(x1: Int, y1: Int, x2: Int, y2: Int)
    case scroll(x: Int, y: Int, dx: Int, dy: Int)
    case type(text: String)
    case press(keys: [String])
    case hold(key: String)
    case release(key: String)  // "all" releases everything
    case holdMouse(button: MouseButton)
    case releaseMouse
    case wait(ms: Int)
    case inspect(x: Int, y: Int, w: Int, h: Int)
    case say(text: String)
    case done(text: String)
    case note(text: String)
    case taskAdd(text: String)
    case taskActivate(id: Int)
    case taskDone(id: Int)
    /// Act on element `n` of the table named in the wire command (no coordinates).
    case pressElement(n: Int)
    case typeElement(n: Int, text: String)
    case focusElement(n: Int)
    /// Open (or bring forward) an app, or open a folder, by name. No OS events,
    /// but it acts: refused in Guide.
    case open(target: String)
    /// Copy that part of the screenshot to the clipboard as a picture. The
    /// brain cuts it from the frame and sends it with the command; the client
    /// only writes the clipboard. No OS events, but it acts: refused in Guide.
    case copyRegion(x: Int, y: Int, w: Int, h: Int)
    /// Guide: fly the pointer overlay to a place and show a label. Never acts.
    case pointAt(x: Int, y: Int, label: String)
    case pointElement(n: Int, label: String)
    /// A drawing, ink or the answer card on the overlay (Draw.swift). Never acts.
    case draw(DrawSpec)
    case clearInk

    /// The element id for element commands.
    public var element: Int? {
        switch self {
        case .pressElement(let n), .typeElement(let n, _), .focusElement(let n), .pointElement(let n, _): return n
        case .draw(let d): return d.element
        default: return nil
        }
    }

    /// What Guide mode lets through: speech, notes, waits, a look, points and
    /// ink. Everything else would post input or change the app and is refused
    /// there. A case added later is refused until it is listed here.
    public var isGuideSafe: Bool {
        switch self {
        case .say, .done, .note, .taskAdd, .taskActivate, .taskDone, .wait, .inspect,
             .pointAt, .pointElement, .draw, .clearInk:
            return true
        default:
            return false
        }
    }

    /// Point and ink lines: drawn on the overlay, nothing else.
    public var isShow: Bool {
        switch self {
        case .pointAt, .pointElement, .draw, .clearInk: return true
        default: return false
        }
    }

    public var verb: String {
        switch self {
        case .move: return "move"
        case .click: return "click"
        case .double: return "double"
        case .drag: return "drag"
        case .scroll: return "scroll"
        case .type: return "type"
        case .press: return "press"
        case .hold, .holdMouse: return "hold"
        case .release, .releaseMouse: return "release"
        case .wait: return "wait"
        case .inspect: return "inspect"
        case .say: return "say"
        case .done: return "done"
        case .note: return "note"
        case .taskAdd, .taskActivate, .taskDone: return "task"
        case .pressElement: return "press"
        case .typeElement: return "type"
        case .focusElement: return "focus"
        case .open: return "open"
        case .copyRegion: return "copy"
        case .pointAt, .pointElement: return "point"
        case .draw(let d): return d.shape.rawValue
        case .clearInk: return "clear"
        }
    }

    /// Commands that change the outside world.
    public var isMutating: Bool { ["click", "double", "drag", "type", "press", "hold", "scroll", "focus", "open", "copy"].contains(verb) }

    /// The screenshot point a pointer command acts on (first point for drag).
    public var point: (x: Int, y: Int)? {
        switch self {
        case .move(let x, let y), .click(let x, let y, _, _), .double(let x, let y), .scroll(let x, let y, _, _):
            return (x, y)
        case .drag(let x1, let y1, _, _): return (x1, y1)
        case .inspect(let x, let y, let w, let h): return (x + w / 2, y + h / 2)
        case .pointAt(let x, let y, _): return (x, y)
        default: return nil
        }
    }
}

public struct ParsedLine: Equatable, Sendable {
    public var raw: String
    public var index: Int
    public var result: Result
    public enum Result: Equatable, Sendable {
        case command(Command)
        case rejected(String)
    }
    public var command: Command? { if case .command(let c) = result { return c }; return nil }
}

public enum CommandParser {
    public static let maxWaitMs = 10_000
    public static let maxTypeChars = 2_000
    static let inkVerbs: Set<String> = DrawParser.verbs
    static let verbs: Set<String> = Set([
        "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release",
        "wait", "inspect", "say", "done", "task", "note", "focus", "open", "point", "ink", "copy",
    ]).union(inkVerbs)
    public static let maxElementID = 100_000
    public static let maxOpenChars = 200
    public static let maxLabelChars = 120
    static let verbAliases: [String: String] = [
        "doubleclick": "double", "double_click": "double", "dblclick": "double",
        "rightclick": "click", "right_click": "click", "mouse_move": "move", "hover": "move",
        "key": "press", "hotkey": "press", "keypress": "press", "sleep": "wait",
        "finish": "done", "write": "type",
    ].merging(DrawParser.aliases) { a, _ in a }
    static let stringVerbs: Set<String> = ["type", "say", "done", "note", "open"]

    static let quotes: [Unicode.Scalar: Unicode.Scalar] = ["\"": "\"", "'": "'", "“": "”", "‘": "’", "„": "“"]

    // Quotes and escapes are scalars, even next to a combining mark.
    static func unquote(_ text: String, required: Bool = false) -> String? {
        let s = text.unicodeScalars
        guard let q = s.first, let end = quotes[q] else { return required ? nil : text }
        guard s.dropFirst().last == end else { return nil }
        let body = s.dropFirst().dropLast()
        if !body.contains("\\") { return String(body) }
        var out = String.UnicodeScalarView(), escaped = false
        for c in body {
            if escaped {
                switch c {
                case "n": out.append("\n")
                case "t": out.append("\t")
                case "\"", "'", "\\": out.append(c)
                default: out.append("\\"); out.append(c)
                }
                escaped = false
            } else if c == "\\" { escaped = true }
            else { out.append(c) }
        }
        return escaped ? nil : String(out)
    }

    private static func verbLetter(_ c: Character) -> Bool { c.isASCII && (c.isLetter || c == "_") }

    private static let edges = CharacterSet.whitespacesAndNewlines.subtracting(CharacterSet(charactersIn: "\u{200b}"))

    static func clean(_ line: String) -> String {
        var s = line
        if s.first?.isLetter != true || s.last?.isWhitespace == true || s.last == "`" {
            s = s.trimmingCharacters(in: edges)
            if let r = s.range(of: #"^(?:[-*•>]+\s*|\p{Nd}+[.)]\s+|`+)"#, options: .regularExpression) {
                s.removeSubrange(r)
            }
            while s.last == "`" { s.removeLast() }
            s = s.trimmingCharacters(in: edges)
        }
        if let first = s.utf8.first, "dDrR".utf8.contains(first),
           s.utf8.contains(UInt8(ascii: "c")) || s.utf8.contains(UInt8(ascii: "C")),
           let match = s.range(of: #"^(?i:double|right)(?:[ \t]+|-)(?i:click)\b"#, options: .regularExpression),
           s[match].utf8.allSatisfy({ $0 < 128 }) {
            s = String(s.prefix(while: { $0.isLetter })) + "click" + s[match.upperBound...]
        }
        if let open = s.utf8.firstIndex(of: UInt8(ascii: "(")), open > s.startIndex,
           let close = s.lastIndex(of: ")"), open < close, s[..<open].allSatisfy(verbLetter),
           ["", ";"].contains(s[s.index(after: close)...].trimmingCharacters(in: .whitespaces)) {
            s = String(s[..<open]) + " " + String(s.unicodeScalars[open..<close].dropFirst())
        }
        return s
    }

    static func number(_ t: String) -> Int? {
        guard let first = t.unicodeScalars.first, first == "-" || first.properties.generalCategory == .decimalNumber else { return nil }
        if let n = Int32(t) { return Int(n) }
        // Accept decimal digits from other scripts only where the grammar expects a number.
        guard t.range(of: #"^-?\p{Nd}+(?:\.\p{Nd}+)?$"#, options: .regularExpression) != nil,
              let d = Double(t) ?? Double(t.map { $0.wholeNumberValue.map(String.init) ?? String($0) }.joined()),
              d >= Double(Int32.min), d <= Double(Int32.max) else { return nil }
        return Int(d.rounded(.toNearestOrEven))
    }

    static func nums(_ tokens: [String], _ n: Int) -> [Int]? {
        guard tokens.count == n else { return nil }
        let values = tokens.compactMap(number)
        return values.count == n ? values : nil
    }

    /// Both verbs and ink shapes use the same ASCII words.
    private static func splitVerb(_ s: String) -> (String, String)? {
        let word = s.prefix(while: verbLetter)
        guard !word.isEmpty else { return nil }
        if let next = s[word.endIndex...].first, next.isNumber || next.isLetter { return nil }
        let tail = s.unicodeScalars[word.endIndex...].drop { $0.properties.isWhitespace }
        return (String(word), String(tail))
    }

    /// Parse one line. nil for blank lines, comments and prose.
    public static func parse(_ line: String, width: Int? = nil, height: Int? = nil, index: Int = 0) -> ParsedLine? {
        let s = clean(line)
        guard !s.utf8.contains(10), let (verbWord, tail) = splitVerb(s) else { return nil }
        var rest = tail
        let verbRaw = verbWord.lowercased()
        var verb = verbAliases[verbRaw] ?? verbRaw
        guard verbs.contains(verb) else { return nil }

        func ok(_ c: Command) -> ParsedLine { ParsedLine(raw: s, index: index, result: .command(c)) }
        func bad(_ r: String) -> ParsedLine { ParsedLine(raw: s, index: index, result: .rejected(r)) }
        func inBounds(_ x: Int, _ y: Int) -> Bool {
            guard let w = width, let h = height else { return x >= 0 && y >= 0 }
            return x >= 0 && x < w && y >= 0 && y < h
        }

        if verb == "ink" {
            let (name, arguments) = splitVerb(rest) ?? ("", "")
            verb = DrawParser.aliases[name.lowercased()] ?? name.lowercased()
            guard inkVerbs.contains(verb) else {
                return verbWord.first?.isUppercase == true ? nil : bad("ink needs a shape: box, circle, arrow, line, pen, clear...")
            }
            rest = arguments
        }

        if verb == "focus" || (["press", "click", "type", "point"].contains(verb) && rest.hasPrefix("#")) {
            return element(verb: verb, verbRaw: verbRaw, verbWord: verbWord, rest: rest, ok: ok, bad: bad)
        }

        if verb == "point" {
            // `point X Y "label"`. The brain's pointer lane (`point "..."`)
            // never reaches the client.
            guard let m = rest.range(of: #"^-?\p{Nd}+(?:\.\p{Nd}+)?[\s,]+-?\p{Nd}+(?:\.\p{Nd}+)?"#, options: .regularExpression) else {
                return verbWord.first?.isUppercase == true ? nil : bad("point needs X Y or #N")
            }
            let parts = rest[m].split(whereSeparator: { $0 == "," || $0.isWhitespace }).map(String.init)
            guard let xy = nums(parts, 2) else { return bad("point needs X Y") }
            if !inBounds(xy[0], xy[1]) { return bad("point \(xy[0]),\(xy[1]) outside screenshot") }
            guard let label = label(String(rest[m.upperBound...])) else {
                return bad("point X Y takes an optional quoted label: point X Y \"label\"")
            }
            return ok(.pointAt(x: xy[0], y: xy[1], label: label))
        }

        if inkVerbs.contains(verb) {
            let word = verbRaw == "ink" ? "ink" : verbWord
            return DrawParser.parse(verb: verb, verbWord: word, rest: rest, width: width, height: height, inBounds: inBounds)
                .map { ParsedLine(raw: s, index: index, result: $0) }
        }

        if stringVerbs.contains(verb) {
            let prose = verbWord.first?.isUppercase == true
            if !prose, rest.hasPrefix(":") { rest = String(rest.dropFirst()).trimmingCharacters(in: .whitespaces) }
            guard let text = unquote(rest, required: prose) else { return prose ? nil : bad("unterminated quoted string") }
            switch verb {
            case "type":
                if text.isEmpty { return bad("type needs text") }
                if text.unicodeScalars.count > maxTypeChars { return bad("type text longer than \(maxTypeChars) chars") }
                return ok(.type(text: text))
            case "open":
                let printable = !text.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) }
                guard !text.trimmingCharacters(in: .whitespaces).isEmpty, text.unicodeScalars.count <= maxOpenChars, printable else {
                    return bad("open needs an app or folder name (1-\(maxOpenChars) printable chars)")
                }
                return ok(.open(target: text))
            case "say": return ok(.say(text: text))
            case "done": return ok(.done(text: text))
            default: return ok(.note(text: text))
            }
        }

        // Only pointer options can copy brackets from the prompt. Keep key names and text literal.
        let bracketed = rest.utf8.contains(UInt8(ascii: "["))
            && (verb == "click" || ((verb == "hold" || verb == "release") && rest.prefix(5).lowercased() == "mouse"))
        if bracketed {
            rest = rest.replacingOccurrences(of: #"(?<=[\s,\]])\[\s*([A-Za-z]+|[xX][1-3])\s*\](?=$|[\s,\[])"#, with: " $1", options: .regularExpression)
        }
        let tokens = rest.split(maxSplits: 4, whereSeparator: { $0 == "," || $0.isWhitespace }).map(String.init)
        switch verb {
        case "move", "double", "click":
            guard let xy = nums(verb == "click" ? Array(tokens.prefix(2)) : tokens, 2) else {
                if verb == "double", rest.hasPrefix("#") { return bad("double needs X Y coordinates") }
                return tokens.first?.range(of: #"^-?\p{Nd}"#, options: .regularExpression) != nil ? bad("\(verb) needs X Y") : nil
            }
            if !inBounds(xy[0], xy[1]) { return bad("point \(xy[0]),\(xy[1]) outside screenshot") }
            if verb == "move" { return ok(.move(x: xy[0], y: xy[1])) }
            if verb == "double" { return ok(.double(x: xy[0], y: xy[1])) }
            var button: MouseButton?
            var count: Int?
            for t in tokens.dropFirst(2) {
                let tl = t.lowercased()
                if button == nil, let b = MouseButton(rawValue: tl) {
                    button = b
                } else if count == nil, tl.utf8.count == 2, tl.first == "x", let n = Int(tl.dropFirst()) {
                    guard (1...3).contains(n) else { return bad("click count must be 1-3") }
                    count = n
                } else {
                    return bad("unknown click option '\(t)'")
                }
            }
            if verbRaw == "rightclick" || verbRaw == "right_click" {
                guard button == nil || (bracketed && button == .right) else { return bad("conflicting or repeated right click") }
                button = .right
            }
            return ok(.click(x: xy[0], y: xy[1], button: button ?? .left, count: count ?? 1))
        case "drag":
            guard let v = nums(tokens, 4) else { return bad("drag needs X1 Y1 X2 Y2") }
            if !(inBounds(v[0], v[1]) && inBounds(v[2], v[3])) { return bad("drag point outside screenshot") }
            return ok(.drag(x1: v[0], y1: v[1], x2: v[2], y2: v[3]))
        case "scroll":
            guard let v = nums(tokens, 4) else { return bad("scroll needs X Y DX DY") }
            if !inBounds(v[0], v[1]) { return bad("scroll point outside screenshot") }
            return ok(.scroll(x: v[0], y: v[1], dx: v[2], dy: v[3]))
        case "inspect":
            guard let v = nums(tokens, 4) else { return bad("inspect needs X Y W H") }
            if v[2] <= 0 || v[3] <= 0 { return bad("inspect needs positive W H") }
            return ok(.inspect(x: v[0], y: v[1], w: v[2], h: v[3]))
        case "copy":
            guard let v = nums(tokens, 4) else { return bad("copy needs X Y W H") }
            if v[2] < 8 || v[3] < 8 { return bad("copy needs W and H of at least 8") }
            if !inBounds(v[0], v[1]) { return bad("copy region starts outside screenshot") }
            return ok(.copyRegion(x: v[0], y: v[1], w: v[2], h: v[3]))
        case "press":
            guard !rest.isEmpty else { return bad("press needs KEY[+KEY]") }
            guard let keys = Keys.parseCombo(rest) else { return bad("unknown key in '\(rest)'") }
            return ok(.press(keys: keys))
        case "hold", "release":
            guard let first = tokens.first, tokens.count <= (first.lowercased() == "mouse" ? 2 : 1) else {
                return bad("\(verb) needs KEY")
            }
            if first.lowercased() == "mouse" {
                let b = tokens.count > 1 ? tokens[1].lowercased() : "left"
                guard let button = MouseButton(rawValue: b) else { return bad("unknown mouse button '\(tokens[1])'") }
                return ok(verb == "release" ? .releaseMouse : .holdMouse(button: button))
            }
            if verb == "release", first.lowercased() == "all" { return ok(.release(key: "all")) }
            guard let key = Keys.normalize(first) else { return bad("unknown key '\(first)'") }
            return ok(verb == "hold" ? .hold(key: key) : .release(key: key))
        case "wait":
            guard let v = nums(tokens, 1) else { return bad("wait needs MS") }
            if !(0...maxWaitMs).contains(v[0]) { return bad("wait must be 0-\(maxWaitMs) ms") }
            return ok(.wait(ms: v[0]))
        case "task":
            let parts = rest.unicodeScalars.split(separator: " ", maxSplits: 1).map(String.init)
            let sub = parts.first?.lowercased() ?? ""
            let tail = parts.count > 1 ? parts[1].trimmingCharacters(in: .whitespaces) : ""
            switch sub {
            case "add":
                guard let text = unquote(tail) else { return bad("unterminated quoted string") }
                if text.isEmpty { return bad("task add needs text") }
                return ok(.taskAdd(text: text))
            case "activate", "done":
                let tid = tail.trimmingCharacters(in: CharacterSet(charactersIn: "\""))
                guard tid.utf8.count <= 18, tid.utf8.allSatisfy({ (48...57).contains($0) }), let id = Int(tid)
                else { return bad("task \(sub) needs a numeric ID") }
                return ok(sub == "activate" ? .taskActivate(id: id) : .taskDone(id: id))
            default:
                return bad("task needs add|activate|done")
            }
        default:
            return nil
        }
    }
}

extension CommandParser {
    /// An optional quoted label after a point (mirror of `_label`): "" when
    /// absent, nil when the tail is not one short quoted string.
    static func label(_ raw: String) -> String? {
        var tail = raw.trimmingCharacters(in: .whitespaces)
        if tail.hasPrefix(":") { tail = String(tail.dropFirst()).trimmingCharacters(in: .whitespaces) }
        if tail.isEmpty { return "" }
        guard let value = unquote(tail, required: true) else { return nil }
        let text = value.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
        guard text.unicodeScalars.count <= maxLabelChars, !text.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) })
        else { return nil }
        return text
    }

    /// `press #N`, `click #N`, `type #N "text"`, `focus #N`, `point #N` (mirror of `_element_line`).
    static func element(verb: String, verbRaw: String, verbWord: String, rest: String,
                        ok: (Command) -> ParsedLine, bad: (String) -> ParsedLine) -> ParsedLine? {
        guard let m = rest.range(of: #"^#(\p{Nd}{1,6})\b"#, options: .regularExpression),
              let n = number(String(rest[rest.index(after: m.lowerBound)..<m.upperBound]))
        else {
            return verbWord.first?.isUppercase == true ? nil : bad("\(verb) needs #N (an element id from the table)")
        }
        guard (1...maxElementID).contains(n) else { return bad("no element #\(n) in the table") }
        var tail = String(rest[m.upperBound...]).trimmingCharacters(in: .whitespaces)
        switch verb {
        case "point":
            guard let l = label(tail) else { return bad("point #N takes an optional quoted label: point #N \"label\"") }
            return ok(.pointElement(n: n, label: l))
        case "press", "click":
            if verbRaw == "rightclick" || verbRaw == "right_click" || !tail.isEmpty {
                return bad("press #N takes no options; use coordinates for right or multiple clicks")
            }
            return ok(.pressElement(n: n))
        case "focus":
            return tail.isEmpty ? ok(.focusElement(n: n)) : bad("focus #N takes no options")
        default:
            if tail.hasPrefix(":") { tail = String(tail.dropFirst()).trimmingCharacters(in: .whitespaces) }
            guard let text = unquote(tail, required: true) else { return bad("type #N needs quoted text: type #N \"text\"") }
            if text.isEmpty { return bad("type needs text") }
            if text.unicodeScalars.count > maxTypeChars { return bad("type text longer than \(maxTypeChars) chars") }
            return ok(.typeElement(n: n, text: text))
        }
    }
}

/// Feed streamed text; get complete, validated lines back immediately.
public struct LineParser {
    public var width: Int?
    public var height: Int?
    public private(set) var buffer = ""
    public private(set) var count = 0
    public private(set) var prose: [String] = []

    public init(width: Int? = nil, height: Int? = nil) {
        self.width = width
        self.height = height
    }

    public mutating func feed(_ chunk: String) -> [ParsedLine] {
        // Scan only the new bytes. Swift treats CRLF as one Character.
        var rest = chunk.utf8[...]
        var out: [ParsedLine] = []
        while let nl = rest.firstIndex(of: 10) {
            buffer += String(decoding: rest[..<nl], as: UTF8.self)
            out += flush()
            rest = rest[rest.index(after: nl)...]
        }
        if !rest.isEmpty { buffer += String(decoding: rest, as: UTF8.self) }
        return out
    }

    public mutating func flush() -> [ParsedLine] {
        if buffer.last == "\r" { buffer.removeLast() }
        var line = buffer
        buffer = ""
        let stripped = line.trimmingCharacters(in: .whitespaces)
        if stripped.isEmpty { return [] }
        if stripped.hasPrefix("```") {
            let rest = String(stripped.drop(while: { $0 == "`" })).trimmingCharacters(in: .whitespaces)
            let isTag = rest.range(of: #"^[A-Za-z0-9_-]+$"#, options: .regularExpression) != nil
            if rest.isEmpty || (isTag && !CommandParser.verbs.contains(rest.lowercased())) { return [] }
            line = rest
        }
        guard let p = CommandParser.parse(line, width: width, height: height, index: count) else {
            prose.append(stripped)
            return []
        }
        count += 1
        return [p]
    }
}
