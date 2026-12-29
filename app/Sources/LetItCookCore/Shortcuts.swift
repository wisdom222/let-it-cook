import Foundation

/// A global keyboard shortcut: one key plus modifiers. Pure, so the rules
/// (defaults, display, conflicts) are tested without registering anything.
public struct Shortcut: Codable, Equatable, Hashable, Sendable {
    public enum Modifier: String, Codable, CaseIterable, Comparable, Sendable {
        case control, option, shift, cmd

        // In standard Mac display order, descending Carbon hotkey bit.
        fileprivate var info: (symbol: String, word: String, carbon: UInt32) {
            switch self {
            case .control: return ("⌃", "Control", 0x1000)
            case .option: return ("⌥", "Option", 0x0800)
            case .shift: return ("⇧", "Shift", 0x0200)
            case .cmd: return ("⌘", "Command", 0x0100)
            }
        }

        public var symbol: String { info.symbol }
        public var carbon: UInt32 { info.carbon }
        public static func < (a: Self, b: Self) -> Bool { a.carbon > b.carbon }
    }

    public var keyCode: UInt16
    public var modifiers: Set<Modifier>

    public init(keyCode: UInt16, modifiers: Set<Modifier>) {
        self.keyCode = keyCode
        self.modifiers = modifiers
    }

    /// "ctrl+space" -> Shortcut; nil when a key is unknown or there is no
    /// non-modifier key.
    public init?(_ combo: String) {
        guard let keys = Keys.parseCombo(combo), !keys.contains("fn") else { return nil }
        let main = keys.filter { !Keys.isModifier($0) }
        guard main.count == 1, let key = Keys.codes[main[0]] else { return nil }
        self.init(keyCode: key, modifiers: Self.modifiers(fromFlags: Keys.flags(for: keys)))
    }

    /// Push to talk, unchanged since 0.1: hold ⌃Space.
    public static let defaultTalk = Shortcut(keyCode: 49, modifiers: [.control])
    /// Open the command box from any app: ⇧⌘Space. Not ⌃⇧Space (the talk
    /// shortcut where macOS holds ⌃Space for input sources), not ⌃⌥ (the
    /// VoiceOver keys), and none of macOS's own Space shortcuts.
    public static let defaultOpen = Shortcut(keyCode: 49, modifiers: [.shift, .cmd])

    public var carbonModifiers: UInt32 { modifiers.reduce(0) { $0 | $1.carbon } }

    // NSEvent / CGEvent flags for these four modifiers occupy bits 17...20.
    private static let flagSets = (0..<16).map { bits in
        Set(Modifier.allCases.filter { Keys.modifierFlags[$0.rawValue]! & (UInt64(bits) << 17) != 0 })
    }

    public static func modifiers(fromFlags raw: UInt64) -> Set<Modifier> {
        flagSets[Int(raw >> 17 & 15)]
    }

    /// "⌃Space", "⌥⌘K".
    public var display: String {
        modifiers.sorted().map(\.symbol).joined() + Self.keyName(keyCode)
    }

    /// For VoiceOver: "Control and Space", "Option, Command and K".
    public var words: String {
        let key = Self.keyName(keyCode)
        if modifiers.isEmpty { return key }
        return modifiers.sorted().map(\.info.word).joined(separator: ", ") + " and " + key
    }

    public static let escapeKeyCode: UInt16 = Keys.escapeKeyCode
    private static let functionKeys: [UInt16] = [
        122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90,
    ]
    public var isFunctionKey: Bool { Self.functionKeys.contains(keyCode) }

    private static let names: [UInt16: String] = {
        var names: [UInt16: String] = [
            49: "Space", 36: "Return", 48: "Tab", 51: "Delete", 53: "Esc", 117: "Fwd Delete",
            115: "Home", 119: "End", 116: "Page Up", 121: "Page Down",
            123: "←", 124: "→", 125: "↓", 126: "↑",
        ]
        for (i, code) in functionKeys.enumerated() { names[code] = "F\(i + 1)" }
        for (key, code) in Keys.codes where key.count == 1 && key != "+" { names[code] = key.uppercased() }
        return names
    }()

    public static func keyName(_ code: UInt16) -> String { names[code] ?? "Key \(code)" }
}

/// What macOS itself holds on this Mac. With more than one keyboard input
/// source, macOS switches the source on ⌃Space (and ⌃⌥Space), which is also
/// Let it Cook's talk shortcut: holding it then changes the keyboard layout
/// instead of talking. Pure: the caller reads the two preference values.
public enum SystemShortcuts {
    /// The talk shortcut on a Mac where macOS holds ⌃Space: hold ⌃⇧Space.
    public static let fallbackTalk = Shortcut(keyCode: 49, modifiers: [.control, .shift])

    /// The enabled input-source shortcuts, from `AppleSymbolicHotKeys` in
    /// `com.apple.symbolichotkeys` (60 = previous source, 61 = next source).
    /// A Mac that never changed them has no entry: the macOS defaults apply.
    public static func inputSourceShortcuts(symbolicHotKeys: [String: Any]?) -> [Shortcut] {
        let defaults: [(id: String, shortcut: Shortcut)] = [
            ("60", Shortcut(keyCode: 49, modifiers: [.control])),
            ("61", Shortcut(keyCode: 49, modifiers: [.control, .option])),
        ]
        var out: [Shortcut] = []
        for d in defaults {
            guard let entry = symbolicHotKeys?[d.id] as? [String: Any] else {
                out.append(d.shortcut)
                continue
            }
            guard (entry["enabled"] as? NSNumber)?.boolValue ?? false else { continue }
            let parameters = ((entry["value"] as? [String: Any])?["parameters"] as? [NSNumber]) ?? []
            guard parameters.count >= 3, let key = UInt16(exactly: parameters[1].intValue) else {
                out.append(d.shortcut)
                continue
            }
            out.append(Shortcut(keyCode: key, modifiers: Shortcut.modifiers(fromFlags: parameters[2].uint64Value)))
        }
        return out
    }

    /// Keyboard layouts and input methods among `AppleEnabledInputSources`
    /// (`com.apple.HIToolbox`); the emoji palette and press-and-hold do not count.
    public static func keyboardSources(_ enabled: [[String: Any]]?) -> Int {
        (enabled ?? []).filter { ($0["InputSourceKind"] as? String) != "Non Keyboard Input Method" }.count
    }

    /// True when macOS acts on `s` itself: it switches the input source.
    public static func holds(_ s: Shortcut, symbolicHotKeys: [String: Any]?, keyboardSources: Int) -> Bool {
        keyboardSources > 1 && inputSourceShortcuts(symbolicHotKeys: symbolicHotKeys).contains(s)
    }

    /// The talk shortcut for a user who never picked one: ⌃Space, or ⌃⇧Space
    /// when macOS holds ⌃Space on this Mac.
    public static func defaultTalk(symbolicHotKeys: [String: Any]?, keyboardSources: Int) -> Shortcut {
        holds(Shortcut.defaultTalk, symbolicHotKeys: symbolicHotKeys, keyboardSources: keyboardSources)
            ? fallbackTalk : Shortcut.defaultTalk
    }

    /// Shown in the popover on the launch where a saved ⌃Space was changed.
    public static func movedNote(from old: Shortcut = Shortcut.defaultTalk, to new: Shortcut = fallbackTalk) -> String {
        "Your talk shortcut is now \(new.display). macOS uses \(old.display) to switch the keyboard input source on this Mac. Change it in Settings > Shortcuts."
    }

    /// Shown in Settings > Shortcuts and the popover when the chosen shortcut is one macOS holds.
    public static func note(_ s: Shortcut) -> String {
        "\(s.display) also switches the keyboard input source on this Mac. Pick another shortcut, for example \(fallbackTalk.display)."
    }
}

/// "Is a key saved" answers, remembered for a few seconds. The popover asks
/// for every provider on each redraw while its model card shows, and each
/// answer is a Keychain query. `clear()` after a key is saved or removed.
public final class KeyPresence {
    private var seen: [String: (saved: Bool, at: Date)] = [:]
    private let lookup: (String) -> Bool
    private let now: () -> Date
    public let ttl: TimeInterval

    public init(ttl: TimeInterval = 5, now: @escaping () -> Date = Date.init, lookup: @escaping (String) -> Bool) {
        self.ttl = ttl
        self.now = now
        self.lookup = lookup
    }

    public func has(_ account: String) -> Bool {
        let t = now()
        // Date >= is unavailable on some older systems when built with newer SDKs.
        if let hit = seen[account], !(t < hit.at), t.timeIntervalSince(hit.at) < ttl { return hit.saved }
        let saved = lookup(account)
        seen[account] = (saved, t)
        return saved
    }

    public func clear() { seen.removeAll() }
}

/// Which talk and stop shortcuts are safe to use. A `blocking` conflict is
/// refused in Settings; a warning is shown but the shortcut is kept.
public enum ShortcutRules {
    public struct Conflict: Equatable, Sendable {
        public var message: String
        public var blocking: Bool
    }

    /// Common macOS system and app shortcuts, indexed once by all their chords.
    private static let table: [Shortcut: (name: String, blocking: Bool)] = {
        var index: [Shortcut: (String, Bool)] = [:]
        func reserve(_ name: String, _ combos: String..., blocking: Bool = true) {
            for combo in combos { index[Shortcut(combo)!] = (name, blocking) }
        }
        reserve("Spotlight", "cmd+space")
        reserve("Finder search", "option+cmd+space")
        reserve("Emoji & Symbols", "control+cmd+space")
        reserve("the app switcher", "cmd+tab", "shift+cmd+tab")
        reserve("switching windows", "cmd+`")
        reserve("Quit", "cmd+q")
        reserve("Log Out", "shift+cmd+q")
        reserve("Lock Screen", "control+cmd+q")
        reserve("Force Quit", "option+cmd+escape")
        reserve("Close Window", "cmd+w")
        reserve("Hide", "cmd+h")
        reserve("Hide Others", "option+cmd+h")
        reserve("Minimize", "cmd+m")
        reserve("Settings in every app", "cmd+,")
        reserve("Full Screen", "control+cmd+f")
        reserve("Copy", "cmd+c")
        reserve("Paste", "cmd+v")
        reserve("Cut", "cmd+x")
        reserve("Undo", "cmd+z")
        reserve("Redo", "shift+cmd+z")
        reserve("Select All", "cmd+a")
        reserve("Save", "cmd+s")
        reserve("Print", "cmd+p")
        reserve("New", "cmd+n")
        reserve("Open", "cmd+o")
        reserve("Find", "cmd+f")
        reserve("New Tab", "cmd+t")
        reserve("Screenshot", "shift+cmd+3", "shift+cmd+4", "shift+cmd+5")
        reserve("Help", "shift+cmd+/")
        reserve("Mission Control", "control+up")
        reserve("App Exposé", "control+down")
        reserve("switching Spaces", "control+left", "control+right")
        reserve("Select the previous input source (only with more than one keyboard input source)", "control+space", blocking: false)
        reserve("Select the next input source (only with more than one keyboard input source)", "control+option+space", blocking: false)
        return index
    }()

    /// Nil when `s` is fine. `other` is the other Let it Cook shortcut (talk vs stop).
    public static func conflict(_ s: Shortcut, other: Shortcut? = nil) -> Conflict? {
        if s.keyCode == Shortcut.escapeKeyCode {
            return Conflict(message: "Esc is kept for stopping: Esc twice always stops everything.", blocking: true)
        }
        if let other, other == s {
            return Conflict(message: "Talk and stop need different shortcuts.", blocking: true)
        }
        if s.modifiers.allSatisfy({ $0 == .shift }) && !s.isFunctionKey {
            return Conflict(message: "Add ⌃, ⌥ or ⌘ so normal typing never triggers it.", blocking: true)
        }
        if let k = table[s] {
            return Conflict(message: "\(s.display) is used by macOS for \(k.name).", blocking: k.blocking)
        }
        return nil
    }

    /// True when Settings may save `s`.
    public static func allowed(_ s: Shortcut, other: Shortcut? = nil) -> Bool {
        !(conflict(s, other: other)?.blocking ?? false)
    }

    /// The same rules against every other Let it Cook shortcut (talk, stop, open).
    public static func conflict(_ s: Shortcut, others: [Shortcut]) -> Conflict? {
        if s.keyCode != Shortcut.escapeKeyCode, others.contains(s) {
            return Conflict(message: "\(s.display) is already a Let it Cook shortcut. Each one needs its own keys.", blocking: true)
        }
        return conflict(s, other: nil)
    }

    public static func allowed(_ s: Shortcut, others: [Shortcut]) -> Bool {
        !(conflict(s, others: others)?.blocking ?? false)
    }
}
