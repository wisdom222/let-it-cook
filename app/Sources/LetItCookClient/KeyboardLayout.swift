import Carbon
import Combine
import Foundation
import LetItCookCore

public struct KeyStroke: Equatable, Sendable {
    public let code: UInt16
    public let flags: UInt64

    public init(code: UInt16, flags: UInt64 = 0) {
        self.code = code
        self.flags = flags
    }
}

/// Carbon must run on the main queue. Executors use immutable snapshots refreshed on input-source changes.
public final class KeyboardLayout {
    public static let shared = KeyboardLayout()

    @Published public private(set) var labels = ShortcutLayout.ansi
    private var cache = Table()
    private var layout: (id: String, ascii: String, keyboard: UInt32)?
    private let lock = NSLock()
    private var observer: NSObjectProtocol?

    private init() {
        let noteName = Notification.Name(kTISNotifySelectedKeyboardInputSourceChanged as String)
        observer = DistributedNotificationCenter.default().addObserver(
            forName: noteName,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.refreshOnMain()
        }
    }

    deinit {
        if let observer { DistributedNotificationCenter.default().removeObserver(observer) }
    }

    /// Ensure the layout table is populated on the main thread before background execution.
    public func warmUp() {
        if Thread.isMainThread {
            refreshOnMain()
        } else {
            DispatchQueue.main.sync { self.refreshOnMain() }
        }
    }

    private func read<T>(_ value: () -> T) -> T {
        if let ready = lock.withLock({ layout == nil ? nil : value() }) { return ready }
        warmUp()
        return lock.withLock(value)
    }

    public var currentLayoutID: String { read { layout?.id ?? "" } }

    /// A typed character does not use the Command layer.
    public func stroke(for char: String) -> KeyStroke? { read { cache.plain[char.lowercased()] } }
    public func keyCode(for char: String) -> UInt16? { stroke(for: char)?.code }

    /// Named keys are fixed. Printable keys follow the layout for the requested modifiers.
    public func resolveStroke(_ key: String, flags: UInt64 = 0) -> KeyStroke? {
        if key.utf8.count == 1 || key.count == 1 {
            return read { cache.stroke(key, flags: flags) ?? cache.stroke(key.lowercased(), flags: flags) }
        }
        return Keys.codes[key].map { KeyStroke(code: $0) }
    }

    public func resolve(_ key: String) -> UInt16? { resolveStroke(key)?.code }

    private func refreshOnMain() {
        dispatchPrecondition(condition: .onQueue(.main))
        let kind = UInt32(LMGetKbdType())
        guard let source = TISCopyCurrentKeyboardLayoutInputSource()?.takeRetainedValue() else {
            lock.withLock { cache = Table(); layout = nil }
            labels = .ansi
            return
        }
        func id(_ source: TISInputSource) -> String {
            guard let p = TISGetInputSourceProperty(source, kTISPropertyInputSourceID) else { return "" }
            return Unmanaged<CFString>.fromOpaque(p).takeUnretainedValue() as String
        }
        let ascii = TISCopyCurrentASCIICapableKeyboardLayoutInputSource()?.takeRetainedValue()
        let current = (id(source), ascii.map(id) ?? "", kind)
        if lock.withLock({ layout.map { $0 == current } == true && !cache.plain.isEmpty }) { return }

        var next = Self.table(for: source, kbdType: kind)
        // Use the ASCII fallback for typing. Command has its own layer even on Cyrillic and Kana.
        if let ascii, !CFEqual(ascii, source) {
            let fallback = Self.table(for: ascii, kbdType: kind)
            next.plain.merge(fallback.plain) { active, _ in active }
            if next.command.isEmpty {
                next.command = fallback.command
                next.labels.command = fallback.labels.command
            }
        }
        lock.withLock { layout = current; cache = next }
        labels = next.labels
    }

    struct Table {
        var labels = ShortcutLayout()
        var plain: [String: KeyStroke] = [:]
        var command: [String: KeyStroke] = [:]

        func stroke(_ key: String, flags: UInt64) -> KeyStroke? {
            flags & CGEventFlags.maskCommand.rawValue == 0 ? plain[key] : command[key]
        }
    }

    static func buildTable(probe: (UInt16, UInt32) -> String?) -> Table {
        let shiftMod = UInt32(shiftKey >> 8), optionMod = UInt32(optionKey >> 8)
        let shiftFlag = Keys.modifierFlags["shift"]!, optionFlag = Keys.modifierFlags["option"]!
        let layers: [(ucMod: UInt32, cgFlags: UInt64)] = [
            (0, 0),
            (shiftMod, shiftFlag),
            (optionMod, optionFlag),
            (shiftMod | optionMod, shiftFlag | optionFlag),
        ]
        // Exclude the keypad decimal on Pinyin. Include both JIS punctuation keys.
        let mainCodes: [UInt16] = Array(0...50) + [93, 94]
        func strokes(_ base: UInt32, labels: inout [UInt16: String]) -> [String: KeyStroke] {
            var out: [String: KeyStroke] = [:]
            for layer in layers {
                for code in mainCodes {
                    guard let s = probe(code, base | layer.ucMod)?.lowercased(),
                          s.count == 1, let u = s.unicodeScalars.first, u.value >= 0x20 else { continue }
                    if layer.cgFlags == 0, code != 49, !u.properties.isWhitespace, u.properties.generalCategory != .format {
                        labels[code] = s
                    }
                    if out[s] == nil || (layer.cgFlags == 0 && Keys.codes[s] == code) {
                        out[s] = KeyStroke(code: code, flags: layer.cgFlags)
                    }
                }
            }
            return out
        }
        let cmd = UInt32(cmdKey >> 8)
        var table = Table()
        table.plain = strokes(0, labels: &table.labels.plain)
        table.command = strokes(cmd, labels: &table.labels.command)
        // On US, Command-Shift-= translates to "=". Reuse the Shift layer for "+" only
        // when Command keeps the same base key. On Dvorak-QWERTY it can change the letter.
        for (key, stroke) in table.plain where stroke.flags == shiftFlag && table.command[key] == nil {
            if let base = probe(stroke.code, 0), base == probe(stroke.code, cmd), base == probe(stroke.code, cmd | shiftMod) {
                table.command[key] = stroke
            }
        }
        return table
    }

    static func table(for source: TISInputSource, kbdType: UInt32) -> Table {
        guard let raw = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData) else { return Table() }
        let data = Unmanaged<CFData>.fromOpaque(raw).takeUnretainedValue() as Data
        return data.withUnsafeBytes { (buf: UnsafeRawBufferPointer) -> Table in
            guard let layout = buf.baseAddress?.assumingMemoryBound(to: UCKeyboardLayout.self) else { return Table() }
            return buildTable { code, ucMod in
                var dead: UInt32 = 0, unit: UniChar = 0, len = 0
                let err = UCKeyTranslate(layout, code, UInt16(kUCKeyActionDown), ucMod, kbdType,
                                         OptionBits(kUCKeyTranslateNoDeadKeysMask), &dead, 1, &len, &unit)
                guard err == noErr, len == 1, let scalar = UnicodeScalar(unit) else { return nil }
                return String(scalar)
            }
        }
    }
}
