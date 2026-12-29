import AppKit
import Carbon
import LetItCookClient
import LetItCookCore

/// Local, brain-free commands: read the AX tree, locate elements, run lines.
enum Probe {
    static func checkDesktop(_ active: Bool = MacDesktop.active(), releasing exec: Executor? = nil) {
        if !active {
            exec?.releaseAll()
            fail("Mac inactive. Run the command again when you return.")
        }
        if IsSecureEventInputEnabled() {
            exec?.releaseAll()
            fail("Secure Input is active. Try again after leaving the protected field.")
        }
    }

    static func app(_ name: String) -> NSRunningApplication {
        checkDesktop()
        guard let a = Apps.find(name) else { fail("app '\(name)' is not running") }
        guard !CredentialWindows.hidden(a) else { fail("cannot inspect a protected app") }
        return a
    }

    static func node(app name: String, id: String) -> AXNode {
        let root = AXNode.application(pid: app(name).processIdentifier)
        let match: (AXNode) -> Bool = { $0.identifier == id || (!id.isEmpty && $0.title == id) }
        // An app can take a moment to answer AX after launch: retry for 3 s.
        for _ in 0..<15 {
            checkDesktop()
            if let n = root.allWindows.lazy.compactMap({ $0.first(where: match) }).first { return n }
            usleep(200_000)
        }
        fail("no element '\(id)' in \(name)")
    }

    static func dump(app name: String, depth: Int) {
        let root = AXNode.application(pid: app(name).processIdentifier)
        func walk(_ n: AXNode, _ d: Int) {
            checkDesktop()
            let text = n.describe(includeID: true)
            guard !text.isEmpty else { return }
            let f = n.frame.map { String(format: " @%.0f,%.0f %.0fx%.0f", $0.minX, $0.minY, $0.width, $0.height) } ?? ""
            checkDesktop()
            print(String(repeating: "  ", count: d) + text + f)
            if d < depth { for c in n.children { walk(c, d + 1) } }
        }
        // Windows only: the menu bar holds system menus (recent items etc.).
        print(root.description)
        let wins = root.allWindows
        if wins.isEmpty { print("  (no AX windows)") }
        for w in wins { walk(w, 1) }
    }

    /// Both probes use the same display and optional target-app crop.
    private static func frame(_ name: String, _ id: String, _ appFrame: Bool) -> (CGRect, Mapping) {
        let n = node(app: name, id: id)
        guard let f = n.frame else { fail("element '\(id)' has no frame") }
        var d = Displays.containing(CGPoint(x: f.midX, y: f.midY)) ?? Displays.main
        if appFrame, let r = ScreenCapturer.appRegion(pid: n.pid, in: d) { d = r }
        checkDesktop()
        return (f, Displays.mapping(for: d))
    }

    static func locate(app name: String, id: String, appFrame: Bool = false) -> (x: Int, y: Int, mapping: Mapping) {
        let (f, m) = frame(name, id, appFrame)
        guard let s = m.toShot(f.midX, f.midY) else { fail("element is off screen") }
        return (s.x, s.y, m)
    }

    /// Element bounds in frame pixels: x y w h (for click-accuracy benches).
    /// appFrame: in the cropped target-app frame, like `locate --in-app-frame`.
    static func locateRect(app name: String, id: String, appFrame: Bool = false) -> (x: Int, y: Int, w: Int, h: Int) {
        let (f, m) = frame(name, id, appFrame)
        guard let a = m.toShot(f.minX, f.minY), let b = m.toShot(f.maxX, f.maxY) else { fail("element is off screen") }
        return (a.x, a.y, b.x - a.x, b.y - a.y)
    }

    static func read(app name: String, id: String) -> String {
        let n = node(app: name, id: id)
        guard let value = n.probeText else { fail("cannot read a protected or unavailable field") }
        checkDesktop()
        return value
    }

    /// Run command lines locally (no brain). Coordinates are frame pixels of
    /// the main display (or the display holding --app's first window).
    static func act(lines: [String], mode: InputMode, app name: String?, preferAX: Bool = true) {
        if name != nil || mode == .background { checkDesktop() }
        var display = Displays.main
        if let name, let a = Apps.find(name), let w = AXNode.application(pid: a.processIdentifier).windows.first?.frame {
            display = Displays.containing(CGPoint(x: w.midX, y: w.midY)) ?? display
        }
        let mapping = Displays.mapping(for: display)
        print("mode=\(mode.rawValue) target=\(name ?? "app under point") frame=\(mapping.shotW)x\(mapping.shotH) display=\(display.id)")
        let pointer = mode == .background ? Displays.pointer : nil
        if let pointer { print("before: frontmost=\(Apps.frontmost?.localizedName ?? "?") pointer=\(fmt(pointer))") }
        var parser = LineParser(width: mapping.shotW, height: mapping.shotH)
        let exec = Executor(mode: mode, targetApp: name)
        exec.preferAX = preferAX
        run(lines.flatMap { parser.feed($0 + "\n") }, with: exec, mapping: mapping)
        guard let pointerBefore = pointer else { print("events_posted=\(exec.postedCount)"); return }
        let pointerAfter = Displays.pointer
        let warped = exec.postedCount > 0 && pointerAfter != pointerBefore
        print("after:  frontmost=\(Apps.frontmost?.localizedName ?? "?") pointer=\(fmt(pointerAfter)) "
            + "pointer_delta=\(String(format: "%.1f", hypot(pointerAfter.x - pointerBefore.x, pointerAfter.y - pointerBefore.y)))pt "
            + "events_posted=\(exec.postedCount)\(warped ? " (pointer changed while events were posted; check for user motion)" : "")")
    }

    /// The element table the client sends for the app (cropped app frame,
    /// like `let-it-cook-client connect --target-app`), then element lines run against it
    /// (`press #2`, `type #1 "Jev"`) with the same re-check as a session.
    static func elements(app name: String, lines: [String], mode: InputMode) {
        let a = app(name)
        var d = Displays.main
        if let w = AXNode.application(pid: a.processIdentifier).allWindows.first?.frame {
            d = Displays.containing(CGPoint(x: w.midX, y: w.midY)) ?? d
        }
        if let r = ScreenCapturer.appRegion(pid: a.processIdentifier, in: d) { d = r }
        let m = Displays.mapping(for: d)
        let start = Date()
        var (entries, truncated) = ElementReader.table(of: a, mapping: m)
        let first = Date().timeIntervalSince(start) * 1000
        checkDesktop()
        var timing = String(format: "read %.0f ms", first)
        if lines.isEmpty || entries.isEmpty || truncated {  // Measure a warm read or retry an incomplete tree.
            let t = Date()
            (entries, truncated) = ElementReader.table(of: a, mapping: m)
            timing += String(format: " (warm %.0f ms)", Date().timeIntervalSince(t) * 1000)
            checkDesktop()
        }
        print("frame \(m.shotW)x\(m.shotH), \(entries.count) elements\(truncated ? " (truncated)" : ""), \(timing)")
        for e in entries {
            let i = e.info
            let name = [i.title, i.label, i.placeholder, i.id].compactMap { $0 }.first ?? ""
            let value = i.value.map { " = \"\($0.prefix(40))\"" } ?? ""
            print("#\(i.n ?? 0) \(i.role) \"\(name)\"\(value)\(i.enabled == false ? " (disabled)" : "") @\(i.x + i.w / 2),\(i.y + i.h / 2)")
        }
        guard !lines.isEmpty else { return }
        let exec = Executor(mode: mode, targetApp: name)
        run(lines.map { CommandParser.parse($0) }, with: exec, mapping: m, entries: entries)
    }

    private static func run(_ lines: [ParsedLine?], with exec: Executor, mapping: Mapping, entries: [ElementEntry<AXNode>]? = nil) {
        let active = exec.mode == .background || exec.targetApp != nil ? MacDesktop.protect(exec) : { true }
        defer { exec.releaseAll() }
        for (index, parsed) in lines.enumerated() {
            guard let line = parsed else { print("  REJECT line \(index + 1): not an element line"); continue }
            guard let cmd = line.command else {
                print("  REJECT line \(index + 1): invalid command")
                continue
            }
            checkDesktop(active(), releasing: exec)
            let start = Date(), out: ExecOutcome
            if let entries {
                guard let n = cmd.element else { print("  REJECT line \(index + 1): not an element line"); continue }
                guard n > 0, n <= entries.count else { print("  FAIL line \(index + 1): no element #\(n)"); continue }
                let e = entries[n - 1]
                out = exec.executeElement(cmd, node: e.ref, expected: e.snapshot, mapping: mapping)
            } else {
                out = exec.execute(cmd, mapping: mapping)
            }
            let timing = entries == nil ? "" : String(format: "  %.0f ms", Date().timeIntervalSince(start) * 1000)
            checkDesktop(active(), releasing: exec)
            print("  \(out.report(cmd, timing: timing))")
            if exec.mode == .dryRun { for e in out.planned { print("        \(e.describe)") } }
            if exec.mode == .background, index + 1 < lines.count { usleep(entries == nil ? 120_000 : 150_000) }
        }
    }

    static func fmt(_ p: CGPoint) -> String { String(format: "%.1f,%.1f", p.x, p.y) }
}

extension ExecOutcome {
    func report(_ command: Command?, timing: String = "") -> String {
        // A raw command, a parser error or an AX title can contain the text just typed.
        let action = (command?.verb ?? "unknown") + (command?.element.map { " #\($0)" } ?? "")
        let id = command?.isShow == true ? observed["id"].map { " id=\($0)" } ?? "" : ""
        let failure = error.map { " error=\($0.prefix { $0 != ":" })" } ?? ""
        return "\(ok ? "ok" : "FAIL") \(action)  via=\(via)\(failure)\(timing)\(id)"
    }
}

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write(Data(("let-it-cook-client: " + msg + "\n").utf8))
    exit(1)
}
