import AppKit
import LetItCookCore
import SwiftUI

enum ShortcutAction: UInt32 { case talk = 1, stop, open }

extension AppState {
    /// A layout change may disable a binding temporarily. Never rewrite the user's choice.
    func applyShortcuts(systemHolds: (Shortcut) -> Bool, bind: (ShortcutAction, Shortcut?) -> Bool) {
        let c = companion, layout = shortcutLayout
        func issue(_ action: ShortcutAction, _ key: Shortcut?, others: [Shortcut] = []) -> String? {
            guard let key else { _ = bind(action, nil); return nil }
            if let p = ShortcutRules.conflict(key, others: others, layout: layout), p.blocking {
                _ = bind(action, nil)
                return p.message
            }
            if !bind(action, key) { return "\(layout.display(key)) is already used by another app. Pick another shortcut." }
            return nil
        }
        let talk = issue(.talk, c.talk)
        let stop = issue(.stop, c.stop, others: [c.talk])
        if let held = audioTake?.shortcut, talk != nil || held != c.talk { stopListening(cancel: true) }
        talkAvailable = talk == nil
        shortcutNote = talk ?? stop ?? (systemHolds(c.talk) ? SystemShortcuts.note(c.talk, layout: layout) : nil)

        let problem = CommandBox.openShortcutProblem(open: c.open, talk: c.talk, stop: c.stop,
                                                     systemHeld: c.open.map(systemHolds) ?? false, layout: layout)
        if problem != nil || c.open == nil {
            _ = bind(.open, nil)
            openShortcutNote = problem
        } else {
            openShortcutNote = issue(.open, c.open)
        }
    }
}

/// Shows a shortcut and records a new one: press Change, then the keys.
/// Esc cancels. A shortcut macOS already uses is refused with the reason;
/// a soft conflict (input source switching) is kept with a warning.
struct ShortcutRecorder: View {
    var layout: ShortcutLayout
    var current: Shortcut?
    /// The other Let it Cook shortcuts: a new one must differ from each.
    var others: [Shortcut?]
    var clearable: Bool
    var onSet: (Shortcut?) -> Void

    @ViewState private var recording = false
    @ViewState private var monitor: Any?
    @ViewState private var problem: ShortcutRules.Conflict?

    var body: some View {
        VStack(alignment: .trailing, spacing: 4) {
            HStack(spacing: 6) {
                Keycap(text: recording ? "Press keys" : current.map(layout.display) ?? "None")
                    .accessibilityLabel(recording ? "Press keys" : current.map(layout.words) ?? "None")
                Button(recording ? "Cancel" : "Change") { recording ? stop() : start() }
                if clearable, current != nil, !recording {
                    Button("Remove") {
                        problem = nil
                        onSet(nil)
                    }
                }
            }
            if let p = problem ?? current.flatMap(conflict) {
                Text(p.message).font(T.caption).foregroundStyle(p.blocking ? P.cutaway : P.hold)
                    .multilineTextAlignment(.trailing).frame(maxWidth: 280, alignment: .trailing)
            }
        }
        .onDisappear { stop() }
        .onChange(of: layout) { problem = nil; stop() }
    }

    func conflict(_ s: Shortcut) -> ShortcutRules.Conflict? {
        ShortcutRules.conflict(s, others: others.compactMap { $0 }, layout: layout)
    }

    func start() {
        problem = nil
        recording = true
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { e in
            let s = Shortcut(keyCode: e.keyCode, modifiers: Shortcut.modifiers(fromFlags: UInt64(e.modifierFlags.rawValue)))
            if s.keyCode == Shortcut.escapeKeyCode && s.modifiers.isEmpty {
                stop()
                return nil
            }
            let c = conflict(s)
            problem = c
            if !(c?.blocking ?? false) { onSet(s) }
            stop()
            return nil  // the recorded keys go nowhere else
        }
    }

    func stop() {
        recording = false
        if let m = monitor { NSEvent.removeMonitor(m) }
        monitor = nil
    }
}
