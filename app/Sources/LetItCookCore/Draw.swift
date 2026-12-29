import Foundation

/// Draw lines, mirror of `letitcook/draw.py`: shapes, ink
/// and the answer card on the overlay. They never act.
///
///     box X Y W H ["label"] | box #N          circle X Y R | circle #N
///     ellipse X Y W H | ellipse #N            line X1 Y1 X2 Y2
///     arrow X1 Y1 X2 Y2 ["label"] | arrow #N  stroke X1 Y1 X2 Y2 ...
///     step K X Y ["label"] | step K #N        label X Y "text" | label #N "text"
///     card X Y "text" | card #N "text"        text X Y "text"
///     pen X Y DX DY ...    marker X Y DX DY ...
///     erase @id | erase X Y W H               clear
///     answer "markdown" | answer #N "..." | answer X Y "..."
///
/// Options: @id, color=NAME|#RRGGBB[AA] (or a bare colour name), keep,
/// icon=NAME, width=N, speed=N|slow|normal|fast, straight.
public enum DrawShape: String, Sendable, CaseIterable {
    case box, highlight, circle, ellipse, line, arrow, stroke, step, label, card, text, pen, marker, erase, answer

    /// Shapes that also take `#N` (an element of the turn's table).
    public var takesElement: Bool { takesLabel || (needsText && self != .text) }
    var takesLabel: Bool { [.box, .highlight, .circle, .ellipse, .arrow, .step].contains(self) }
    var needsText: Bool { [.label, .card, .text, .answer].contains(self) }
    var takesWidth: Bool { [.line, .arrow, .stroke, .pen, .marker, .box, .highlight, .circle, .ellipse].contains(self) }
    var takesIcon: Bool { [.label, .card, .step, .answer].contains(self) }
    var paced: Bool { [.stroke, .pen, .marker].contains(self) }
    /// Ink drawn at a pace, with the companion moving along it.
    public var isInk: Bool { self == .pen || self == .marker }
}

public struct DrawSpec: Equatable, Sendable {
    public var shape: DrawShape
    /// Frame pixels as written: box/ellipse/erase X Y W H, circle X Y R,
    /// line/arrow X1 Y1 X2 Y2, stroke X1 Y1 ..., pen/marker X Y DX DY ...,
    /// step/label/card/text/answer X Y. Empty with `element` or for `answer "..."`.
    public var nums: [Int] = []
    public var element: Int?
    /// K of `step K ...`.
    public var step: Int?
    /// The label, or the text of label, card, text and answer.
    public var text: String?
    public var id: String?
    public var color: String?
    public var keep = false
    public var icon: String?
    public var width: Int?
    public var speed: Int?
    public var straight = false

    public init(shape: DrawShape, nums: [Int] = [], element: Int? = nil, step: Int? = nil, text: String? = nil,
                id: String? = nil, color: String? = nil, keep: Bool = false, icon: String? = nil, width: Int? = nil,
                speed: Int? = nil, straight: Bool = false) {
        self.shape = shape
        self.nums = nums
        self.element = element
        self.step = step
        self.text = text
        self.id = id
        self.color = color
        self.keep = keep
        self.icon = icon
        self.width = width
        self.speed = speed
        self.straight = straight
    }
}

public enum DrawLimits {
    public static let maxLabel = 120, maxText = 120, maxCard = 600, maxAnswer = 4000
    public static let maxStrokePoints = 48, maxInkMoves = 64, maxStep = 99, maxWidth = 24
    public static let minSpeed = 50, maxSpeed = 4000
    public static let speedPresets = ["slow": 300, "normal": 700, "fast": 1600]
    /// Drawings on screen at once (the oldest one not kept goes first) and kept ones.
    public static let maxOnScreen = 24, maxKept = 8
    /// Seconds a drawing stays before it fades (unless kept).
    public static let life = 6.0
    public static let colors = ["red", "orange", "yellow", "green", "mint", "teal", "cyan", "blue", "indigo", "purple",
                                "pink", "brown", "gray", "white", "black"]
}

public enum DrawParser {
    public static let verbs: Set<String> = Set(DrawShape.allCases.map(\.rawValue)).union(["clear"])
    public static let aliases: [String: String] = [
        "rect": "box", "rectangle": "box", "oval": "ellipse", "polyline": "stroke", "highlighter": "marker",
        "badge": "step", "eraser": "erase", "callout": "card",
    ]

    enum Failure: Error { case bad(String) }

    /// Split on spaces and commas outside quotes (mirror of `draw.tokens`).
    static func tokens(_ rest: String, plainAnswer: Bool) throws -> [String] {
        let s = Array(rest.unicodeScalars)
        var out: [String] = []
        var i = 0
        while true {
            while i < s.count, s[i].properties.isWhitespace || s[i] == "," { i += 1 }
            if i >= s.count { return out }
            if let q = CommandParser.quotes[s[i]] {
                var j = i + 1
                var closed = false
                while j < s.count {
                    if s[j] == "\\" { j += 2; continue }
                    if s[j] == q { closed = true; break }
                    j += 1
                }
                guard closed, j < s.count else { throw Failure.bad("unterminated quoted string") }
                out.append(String(String.UnicodeScalarView(s[i...j])))
                i = j + 1
            } else {
                var j = i
                while j < s.count, !s[j].properties.isWhitespace, s[j] != ",", CommandParser.quotes[s[j]] == nil { j += 1 }
                let word = String(String.UnicodeScalarView(s[i..<j]))
                // Apostrophes and button names in an unplaced answer are literal.
                if plainAnswer && out.isEmpty && elementRef(word) == nil && CommandParser.number(word) == nil {
                    if word.range(of: #"^(?:#\d+|[+-]?(?:\d*\.)?\d+)$"#, options: .regularExpression) != nil {
                        throw Failure.bad("invalid answer placement")
                    }
                    return [rest]
                }
                out.append(word)
                i = j
            }
        }
    }

    static func quoted(_ t: String) -> Bool {
        t.unicodeScalars.first.flatMap { CommandParser.quotes[$0] } != nil
    }

    static func elementRef(_ t: String) -> Int? {
        guard t.utf8.first == UInt8(ascii: "#"), t.range(of: #"^#\p{Nd}{1,6}$"#, options: .regularExpression) != nil else { return nil }
        return CommandParser.number(String(t.dropFirst()))
    }

    static func printable(_ s: String, allowNewlines: Bool = false) -> Bool {
        !s.unicodeScalars.contains {
            CharacterSet.controlCharacters.contains($0) && !(allowNewlines && ($0 == "\n" || $0 == "\t"))
        }
    }

    static func text(_ raw: String, _ shape: DrawShape) throws -> String {
        guard let t = CommandParser.unquote(raw) else { throw Failure.bad("unterminated quoted string") }
        let s: String
        if shape == .card || shape == .answer {
            let limit = shape == .card ? DrawLimits.maxCard : DrawLimits.maxAnswer
            let body = t.trimmingCharacters(in: .whitespacesAndNewlines)
            if body.unicodeScalars.count > limit { throw Failure.bad("\(shape.rawValue) text longer than \(limit) chars") }
            if !printable(body, allowNewlines: true) { throw Failure.bad("\(shape.rawValue) text has control characters") }
            s = stripLinks(body).trimmingCharacters(in: .whitespacesAndNewlines)
        } else {
            s = t.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
            let limit = shape == .text ? DrawLimits.maxText : DrawLimits.maxLabel
            if s.unicodeScalars.count > limit || !printable(s) {
                throw Failure.bad("\(shape.rawValue) text must be 1-\(limit) printable chars on one line")
            }
        }
        if shape.needsText && s.isEmpty { throw Failure.bad("\(shape.rawValue) needs text") }
        if asksForSecret(s) { throw Failure.bad("\(shape.rawValue) text asks for a password or code: Let it Cook never asks for one on screen") }
        return s
    }

    /// Icons a drawing may not wear (they would pass a mark off as the system's).
    public static let refusedIcons: Set<String> = ["apple.logo", "applelogo"]
    /// Lowest alpha in `#RRGGBBAA` (mirror of `draw.MIN_ALPHA`).
    public static let minAlpha = 0x40

    /// Text that asks the user for a credential (mirror of `draw._ASKS_SECRET`).
    private static let secret = try! NSRegularExpression(
        pattern: #"\b(?:enter|type|give|send|share|tell|provide|paste|input|write|re-?enter|confirm|submit|say|read out|"#
            + #"what(?:['‘’]s| is))\b[^.\n]{0,30}?\b(?:password|passcode|passphrase|pin|"#
            + #"(?:verification|security|one[- ]time|2fa|login|sms|authentication) code)s?\b"#
            + #"|(?:^|[\s。！？：:；,，])(?:[请請]\s*)?(?:在这里|在這裡|在此)?"#
            + #"(?:(?:[输輸]入|提供|[贴貼]上|粘[贴貼]|告[诉訴]我|[发發][给給]我|念出|[读讀]出)"#
            + #"[^。！？，,；\n]{0,16}?(?:密[码碼]|[验驗][证證][码碼]|安全[码碼]|PIN(?:\s*[码碼]|\b))"#
            + #"|[把将將][^。！？，,；\n]{0,12}?(?:密[码碼]|[验驗][证證][码碼]|安全[码碼]|PIN)"#
            + #"\s*(?:告[诉訴]我|[发發][给給]我|念出|[读讀]出))"#,
        options: .caseInsensitive
    )

    public static func asksForSecret(_ s: String) -> Bool {
        secret.firstMatch(in: s, range: NSRange(s.startIndex..., in: s)) != nil
    }

    /// `[text](url)` becomes `text` and `<scheme:...>` its plain address
    /// (mirror of `draw.strip_links`): nothing on the overlay is a live link.
    public static func stripLinks(_ s: String) -> String {
        var out = s
        if s.utf8.contains(UInt8(ascii: "[")) {
            out = s.replacingOccurrences(of: #"\[([^\]\n]*)\]\(([^)\n]*)\)"#, with: "$1", options: .regularExpression)
        }
        if out.utf8.contains(UInt8(ascii: "<")) {
            out = out.replacingOccurrences(of: #"<([a-zA-Z][a-zA-Z0-9+.-]*:[^>\s]*)>"#, with: "$1", options: .regularExpression)
        }
        return out
    }

    static func options(_ spec: inout DrawSpec, _ opts: ArraySlice<String>) throws {
        let verb = spec.shape.rawValue
        for o in opts {
            let parts = o.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
            let key = parts[0].lowercased(), eq = o.contains("="), value = parts.count > 1 ? parts[1] : ""
            if o.hasPrefix("@") || (key == "id" && eq) {
                let name = o.hasPrefix("@") ? String(o.dropFirst()) : value
                guard name.range(of: #"^[A-Za-z0-9_-]{1,24}$"#, options: .regularExpression) != nil else {
                    throw Failure.bad("bad id '\(o)': 1-24 letters, digits, - or _")
                }
                spec.id = name
            } else if key == "keep" && !eq {
                spec.keep = true
            } else if key == "straight" && !eq && spec.shape == .arrow {
                spec.straight = true
            } else if ((key == "color" || key == "colour") && eq) || (!eq && DrawLimits.colors.contains(key)) {
                let c = eq ? value : key
                if DrawLimits.colors.contains(c.lowercased()) {
                    spec.color = c.lowercased()
                } else if c.range(of: #"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$"#, options: .regularExpression) != nil {
                    if c.count == 9, let a = Int(c.suffix(2), radix: 16), a < minAlpha {
                        throw Failure.bad("color '\(c)' is nearly invisible: alpha at least \(String(format: "%02x", minAlpha))")
                    }
                    spec.color = c.lowercased()
                } else {
                    throw Failure.bad("unknown color '\(c)': use a name (red, orange, yellow, green, mint, teal...) or #RRGGBB")
                }
            } else if key == "icon" && eq && spec.shape.takesIcon {
                guard value.range(of: #"^[a-z0-9.]{1,48}$"#, options: .regularExpression) != nil else {
                    throw Failure.bad("bad icon '\(value)': an SF Symbol name like star.fill")
                }
                if refusedIcons.contains(value) {
                    throw Failure.bad("icon '\(value)' is not allowed: a drawing never wears the system's marks")
                }
                spec.icon = value
            } else if key == "width" && eq && spec.shape.takesWidth {
                guard let w = CommandParser.number(value), (1...DrawLimits.maxWidth).contains(w) else {
                    throw Failure.bad("width must be 1-\(DrawLimits.maxWidth)")
                }
                spec.width = w
            } else if key == "speed" && eq && spec.shape.paced {
                guard let s = DrawLimits.speedPresets[value.lowercased()] ?? CommandParser.number(value),
                      (DrawLimits.minSpeed...DrawLimits.maxSpeed).contains(s) else {
                    throw Failure.bad("speed must be slow, normal, fast or \(DrawLimits.minSpeed)-\(DrawLimits.maxSpeed)")
                }
                spec.speed = s
            } else {
                throw Failure.bad("unknown \(verb) option '\(o)'")
            }
        }
    }

    static let needs: [DrawShape: String] = [
        .box: "box needs X Y W H or #N", .highlight: "highlight needs X Y W H", .ellipse: "ellipse needs X Y W H or #N",
        .circle: "circle needs X Y R", .line: "line needs X1 Y1 X2 Y2", .arrow: "arrow needs X1 Y1 X2 Y2",
        .label: "label needs X Y \"text\" or #N \"text\"", .card: "card needs X Y \"text\" or #N \"text\"",
        .text: "text needs X Y \"text\"", .stroke: "stroke needs 2-48 points: X1 Y1 X2 Y2 ...",
        .pen: "pen needs X Y then moves DX DY", .marker: "marker needs X Y then moves DX DY",
        .step: "step needs K X Y or K #N", .erase: "erase needs @id or X Y W H",
        .answer: "answer needs \"text\" (answer \"...\", answer #N \"...\", answer X Y \"...\")",
    ]

    /// One draw line (`verb` already lowercased and de-aliased). nil = prose
    /// ("Label the field"). `inBounds`: the point is inside the screenshot.
    public static func parse(verb: String, verbWord: String, rest: String, width: Int?, height: Int?,
                             inBounds: (Int, Int) -> Bool) -> ParsedLine.Result? {
        let proseOK = verbWord.first?.isUppercase == true
        func bad(_ r: String) -> ParsedLine.Result? { proseOK ? nil : .rejected(r) }
        if verb == "clear" { return rest.isEmpty ? .command(.clearInk) : nil }
        guard let shape = DrawShape(rawValue: verb) else { return nil }
        let plainAnswer = shape == .answer && !proseOK
        let body = shape == .answer && rest.hasPrefix(":") ? String(rest.dropFirst()).trimmingCharacters(in: .whitespaces) : rest
        var spec = DrawSpec(shape: shape)
        do {
            let toks = try tokens(body, plainAnswer: plainAnswer)
            guard let first = toks.first, plainAnswer || quoted(first) || (shape == .erase && first.hasPrefix("@"))
                    || elementRef(first) != nil || CommandParser.number(first) != nil else { return nil }
            var i = 0
            var nums: [Int] = []
            if shape == .step {
                guard let k = CommandParser.number(first) else { throw Failure.bad(needs[.step]!) }
                guard (1...DrawLimits.maxStep).contains(k) else { throw Failure.bad("step number must be 1-\(DrawLimits.maxStep)") }
                spec.step = k
                i = 1
            }
            if i < toks.count, let n = elementRef(toks[i]) {
                guard shape.takesElement else { throw Failure.bad("\(verb) takes coordinates, not #N") }
                guard (1...CommandParser.maxElementID).contains(n) else { throw Failure.bad("no element #\(n) in the table") }
                spec.element = n
                i += 1
            } else {
                while i < toks.count, let v = CommandParser.number(toks[i]) { nums.append(v); i += 1 }
            }
            if i < toks.count, quoted(toks[i]) || (plainAnswer && i == 0) {
                let t = try text(toks[i], shape)
                guard shape.takesLabel || shape.needsText else { throw Failure.bad("\(verb) takes no text") }
                spec.text = t
                i += 1
            }
            try options(&spec, toks[i...])
            if shape.needsText && spec.text == nil { throw Failure.bad(needs[shape]!) }
            if spec.element == nil {
                try geometry(&spec, nums, width: width, height: height, inBounds: inBounds)
            }
        } catch Failure.bad(let r) {
            return bad(r)
        } catch {
            return bad("bad \(verb) line")
        }
        if spec.text == "" { spec.text = nil }
        return .command(.draw(spec))
    }

    static func geometry(_ spec: inout DrawSpec, _ nums: [Int], width w: Int?, height h: Int?,
                         inBounds: (Int, Int) -> Bool) throws {
        let shape = spec.shape, verb = shape.rawValue, n = nums.count
        let invalid = Failure.bad(needs[shape]!)
        switch shape {
        case .erase where n == 0:
            guard spec.id != nil, spec.color == nil, !spec.keep else { throw invalid }
        case .box, .highlight, .ellipse, .erase:
            guard n == 4, shape != .erase || (spec.id == nil && spec.color == nil && !spec.keep) else { throw invalid }
            let (x, y, bw, bh) = (nums[0], nums[1], nums[2], nums[3])
            if !inBounds(x, y) { throw Failure.bad("\(verb) corner \(x),\(y) outside screenshot") }
            if bw <= 0 || bh <= 0 { throw Failure.bad("\(verb) needs positive W H") }
            if let w, let h, x + bw > w || y + bh > h { throw Failure.bad("\(verb) \(x),\(y) \(bw)x\(bh) runs outside screenshot") }
        case .circle:
            guard n == 3 else { throw invalid }
            if !inBounds(nums[0], nums[1]) { throw Failure.bad("circle centre \(nums[0]),\(nums[1]) outside screenshot") }
            if nums[2] <= 0 { throw Failure.bad("circle needs a positive R") }
            if let w, let h, nums[2] > max(w, h) { throw Failure.bad("circle R larger than the screenshot") }
        case .line, .arrow:
            guard n == 4 else { throw invalid }
            if !(inBounds(nums[0], nums[1]) && inBounds(nums[2], nums[3])) { throw Failure.bad("\(verb) point outside screenshot") }
            if nums[0] == nums[2] && nums[1] == nums[3] { throw Failure.bad("\(verb) needs two different points") }
        case .stroke:
            guard n % 2 == 0, (4...2 * DrawLimits.maxStrokePoints).contains(n) else { throw invalid }
            for j in stride(from: 0, to: n, by: 2) where !inBounds(nums[j], nums[j + 1]) {
                throw Failure.bad("stroke point outside screenshot")
            }
        case .pen, .marker:
            guard n % 2 == 0, (4...2 + 2 * DrawLimits.maxInkMoves).contains(n) else {
                throw Failure.bad("\(verb) needs X Y then 1-\(DrawLimits.maxInkMoves) moves DX DY")
            }
            var cx = nums[0], cy = nums[1]
            if !inBounds(cx, cy) { throw Failure.bad("\(verb) start \(cx),\(cy) outside screenshot") }
            for j in stride(from: 2, to: n, by: 2) {
                cx += nums[j]
                cy += nums[j + 1]
                if !inBounds(cx, cy) { throw Failure.bad("\(verb) runs outside screenshot at \(cx),\(cy)") }
            }
        case .answer where n == 0: break
        case .answer, .step, .label, .card, .text:
            guard n == 2 else { throw invalid }
            if !inBounds(nums[0], nums[1]) { throw Failure.bad("\(verb) \(nums[0]),\(nums[1]) outside screenshot") }
        }
        spec.nums = nums
    }
}
