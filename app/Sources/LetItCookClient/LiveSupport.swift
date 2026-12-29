import AVFoundation
import AppKit
import LetItCookCore

extension AXNode: ContextNode {}

/// Answers `ax.query`: the actionable elements of the target app (or, only
/// in a session without a target, the frontmost app) with their frames in
/// screenshot pixels. The brain matches spoken targets ("the search field",
/// "the second result") against these before it pays for a grounding model.
public enum AXSearch {
    static let roles: Set<String> = AXNode.textRoles.union(AXNode.pressRoles).union([
        "AXStaticText", "AXCell", "AXRow", "AXImage", "AXLink", "AXDisclosureTriangle",
    ])

    /// The app AX may read. With a target set, only that target: the process
    /// instance the capture is bound to (pid plus start time) when there is
    /// one, else the target by name, bundle id or pid; nil when it is not
    /// running. Never another app then, not even the frontmost one. Only a
    /// session without a target falls back to the frontmost app.
    public static func app(target: String?, bound: ProcessIdentity? = nil) -> NSRunningApplication? {
        if let t = target {
            if let b = bound {
                guard ProcessIdentity.stillBound(b, current: ProcessIdentity.of(b.pid)) else { return nil }
                return NSRunningApplication(processIdentifier: b.pid)
            }
            return ScreenCapturer.targetProcess(t)
        }
        let own = ProcessInfo.processInfo.processIdentifier
        if let f = Apps.frontmost, f.processIdentifier != own { return f }
        return nil
    }

    /// Password fields (NSSecureTextField reports role AXTextField with
    /// subrole AXSecureTextField) are never listed, so their values never leave.
    public static func isSecure(role: String, subrole: String) -> Bool {
        ElementContext.isSecure(role: role, subrole: subrole)
    }

    /// The role the brain sees. A search field is a text field with subrole
    /// AXSearchField and is reported as AXSearchField: the safety gate lets
    /// Return there search without asking, and never trusts a field's label
    /// for that ("Email address" is a form field).
    public static func reportedRole(role: String, subrole: String) -> String {
        role == "AXTextField" && subrole == "AXSearchField" ? "AXSearchField" : role
    }

    public static func elements(of a: NSRunningApplication?, mapping: Mapping?, limit: Int = 300, maxNodes: Int = 4000) -> (String?, [AXElementInfo]) {
        let (name, rows, incomplete) = collect(of: a, mapping: mapping, limit: limit, maxNodes: maxNodes,
                                               readFieldValues: false) { _, info, _, _, _ in info }
        return (name, incomplete ? [] : rows)
    }

    /// macOS exposes its window-sharing indicator as a nonmodal, one-button
    /// dialog over the traffic lights. It is never an app command target.
    static func sharingIndicator(_ button: CGRect, panel: CGRect?, modal: Bool?, over window: CGRect) -> Bool {
        guard modal == false, let panel, panel.insetBy(dx: -1, dy: -1) == button,
              button.width <= 100, button.height <= 30 else { return false }
        return window.contains(button) && button.minX - window.minX <= 24 && button.minY - window.minY <= 8
    }

    /// Build either wire rows or actionable entries directly from the same AX read.
    static func collect<Row>(of a: NSRunningApplication?, mapping: Mapping?, limit: Int, maxNodes: Int, readFieldValues: Bool = true,
                             offscreen: (String) -> Void = { _ in },
                             row: (AXNode, AXElementInfo, ElementReader.Control, CGRect, AXNode?) -> Row) -> (String?, [Row], Bool) {
        guard let a, let m = mapping, !CredentialWindows.hidden(a) else { return (nil, [], false) }
        let pid = a.processIdentifier, root = AXNode.application(pid: pid)
        var out = [Row]()
        let windows = root.allWindows
        // A lock transition can make every AX window reference point back to the app.
        guard !windows.contains(root) else { return (a.localizedName, [], true) }
        // Open menus, popovers, sheets and dialogs are walked first, so the
        // node and element caps never cut them for controls behind them.
        // Only this app's tree: the same root, the same secure-field rule.
        let transient = transientRoots(root, windows: windows)
        // Each node with the nearest named ancestor and the dialog text it
        // inherits (ElementContext), for the brain's safety gate, and the
        // open container it sits in (`layer`).
        // Keep the window we already walked. Transient roots have no trusted window.
        var stack: [(AXNode, String, String, String?, Bool, AXNode?)] = windows.map { ($0, "", "", nil, false, $0) }
        // An open container starts with the dialog text of the dialog it sits
        // in (a popover in a "Delete account?" dialog window), as it would
        // have had walked from its window: the gate reads it.
        stack += transient.reversed().map { ($0.node, "", ElementContext.inheritedDialogText($0.node), $0.layer, true, nil) }
        var seen = 0, incomplete = false
        while seen < maxNodes, out.count < limit, let (n, ancestor, dialog, inherited, isRoot, window) = stack.popLast() {
            seen += 1
            // Children from a batched read bypass AXNode.children. A skipped
            // control makes exact matches in this table ambiguous.
            guard n.pid == pid else { incomplete = true; continue }
            // An open container is walked once, from its own entry: not again
            // from its window, nor from a dialog window it sits in (a popover
            // or sheet inside a dialog).
            if !isRoot, transient.contains(where: { $0.node == n }) { continue }
            guard let control = ElementReader.Control(n.read, mapping: m, readFieldValues: readFieldValues,
                                                       incomplete: { incomplete = true }) else { continue }
            let role = control.role, subrole = control.subrole
            let layer = ElementContext.layer(role: role, subrole: subrole) ?? inherited
            let title = control.title, label = control.label
            if let f = control.frame, let info = control.info(ancestor: ancestor, dialog: dialog, layer: layer,
                                                              includeUnnamedFields: !readFieldValues) {
                if role == "AXButton", title == "WindowSharingSessionButton", layer == "dialog",
                   info.id == nil, label.isEmpty, info.help == nil, info.value == nil, control.children.isEmpty,
                   let panel = n.parent, panel.role == "AXWindow", panel.subrole == "AXDialog", panel.children.count == 1,
                   windows.contains(where: { w in
                       guard w.subrole == "AXStandardWindow", let frame = w.frame else { return false }
                       return sharingIndicator(f, panel: panel.frame, modal: AXNode.flag(panel.attr(kAXModalAttribute)), over: frame)
                   }) { continue }
                out.append(row(n, info, control, f, window))
            } else if control.box == nil, ElementReader.actionable.contains(role) {
                offscreen(title)
                offscreen(label)
            }
            if !control.children.isEmpty {
                let own = title.isEmpty ? label : title
                let childAncestor = ElementContext.ancestor(role: role, ownName: own, inherited: ancestor)
                let childDialog = ElementContext.isDialog(role: role, subrole: subrole, title: own) ? dialogText(n, title: own) : dialog
                stack.append(contentsOf: control.children.reversed().map { ($0, childAncestor, childDialog, layer, false, window) })
            }
        }
        // A missing row can make two matching controls appear unambiguous.
        return (a.localizedName, out, incomplete || !stack.isEmpty)
    }

    /// The app's open menus, popovers, sheets and dialogs, found cheaply
    /// (a few attribute reads, no tree walk): dialog windows, sheets and
    /// popovers directly in a window, menus and popovers hanging off the
    /// app (context and pop-up menus), the open menu of the menu bar, and
    /// the container the focused element sits in. Closed menus have no
    /// frame and are left out. Never another app: everything comes from `root`.
    static func transientRoots(_ root: AXNode, windows: [AXNode]) -> [(node: AXNode, layer: String)] {
        var out: [(node: AXNode, layer: String)] = []
        func add(_ n: AXNode) {
            guard let fields = n.read(AXNode.roleKeys), let kind = AXNode.kind(fields),
                  let layer = ElementContext.layer(role: kind.role, subrole: kind.subrole) else { return }
            guard let f = n.frame, f.width > 1, f.height > 1 else { return }
            if out.contains(where: { $0.node == n }) { return }
            out.append((n, layer))
        }
        root.children.forEach(add)  // context and pop-up menus
        for w in windows {
            add(w)  // a dialog or alert window
            w.children.forEach(add)  // its sheet or popover
        }
        // An open menu bar menu hangs off its selected item.
        if let bar = root.node(kAXMenuBarAttribute) {
            for item in bar.children where (item.attr(kAXSelectedAttribute) as? Bool) == true { item.children.forEach(add) }
        }
        // Focus sits in what just opened (a menu item, a popover's field).
        var p = root.focused
        for _ in 0..<16 {
            guard let n = p else { break }
            guard let fields = n.read(AXNode.roleKeys), let kind = AXNode.kind(fields) else { break }
            if ElementContext.layer(role: kind.role, subrole: kind.subrole) != nil {
                add(n)
                break
            }
            if kind.role == "AXApplication" || kind.role == "AXWindow" { break }
            p = n.parent
        }
        return out
    }

    /// A dialog's title and the text in it (static texts, a bounded walk,
    /// never under a password field), for the gate: "Delete “Report 12”?
    /// This cannot be undone."
    static func dialogText(_ d: AXNode, title: String, maxNodes: Int = 80) -> String {
        ElementContext.dialogText(of: d, title: title, maxNodes: maxNodes)
    }

    /// The focused element of the app AX may read (`app(target:bound:)`):
    /// its role, name (title, description, placeholder, help, else its
    /// nearest named ancestor) and the dialog around it. Never a value.
    /// Call it off the main thread: an app that hangs answers late.
    public static func focus(of a: NSRunningApplication?) -> (role: String, title: String, context: String)? {
        focus(of: a, document: false)?.info
    }

    typealias Focus = (role: String, title: String, context: String)

    static func focus(of a: NSRunningApplication?, document: Bool, passwordOnly: Bool = false) -> (info: Focus, window: DocumentWindow?, password: InputFocus?)? {
        guard let a, !CredentialWindows.hidden(a) else { return nil }
        let root = AXNode.application(pid: a.processIdentifier)
        AXUIElementSetMessagingTimeout(root.element, 0.1)
        let labels = AXNode.labels + [kAXParentAttribute] + (document ? FindBar.visibility : [])
        let keys = passwordOnly ? InputFocus.keys : labels + ["AXPlaceholderValue", kAXHelpAttribute, kAXWindowAttribute]
        guard let f = root.focused, let fields = f.read(keys),
              let (raw, subrole) = AXNode.kind(fields) else { return nil }
        if isSecure(role: raw, subrole: subrole) { return (("AXSecureTextField", "", ""), nil, InputFocus.identify(f, fields)) }
        guard !passwordOnly else { return nil }
        let role = reportedRole(role: raw, subrole: subrole)
        func text(_ key: String) -> String { AXNode.text(fields[key]) ?? "" }
        var title = ElementContext.name(title: text(kAXTitleAttribute), label: text(kAXDescriptionAttribute),
                                        placeholder: text("AXPlaceholderValue"), help: text(kAXHelpAttribute))
        var context = ""
        var inspect = document && FindBar.permits(fields)
        var window: DocumentWindow?
        var p = try? f.link(fields[kAXParentAttribute])
        for _ in 0..<12 {
            guard let n = p else { break }
            guard let fields = n.read(inspect ? labels + FindBar.windowKeys + [kAXDocumentAttribute] : labels),
                  let (parentRole, subrole) = AXNode.readableKind(fields) else { return nil }
            if parentRole == "AXApplication" { break }
            let own = AXNode.text(fields[kAXTitleAttribute])?.nilIfEmpty ?? AXNode.text(fields[kAXDescriptionAttribute]) ?? ""
            // Reuse this walk. The menu action rechecks both the window and focus before acting.
            if inspect {
                inspect = FindBar.permits(fields)
                if inspect, FindBar.standardWindow(fields) {
                    window = DocumentWindow(window: n, file: DocumentWindow.file(fields[kAXDocumentAttribute]))
                }
                if parentRole == kAXWindowRole { inspect = false }
            }
            if title.isEmpty, parentRole != "AXWindow" { title = String(own.prefix(ElementContext.nameLimit)) }
            if context.isEmpty, ElementContext.isDialog(role: parentRole, subrole: subrole, title: own) {
                context = dialogText(n, title: own)
            }
            if !title.isEmpty && !context.isEmpty { break }
            p = try? n.link(fields[kAXParentAttribute])
        }
        return ((role, title, context), window, nil)
    }

    /// The app's on-screen window rectangles in frame pixels (the same
    /// rectangles the capture mask keeps), so the brain can check that a
    /// frame shows nothing outside them.
    public static func windowRects(of a: NSRunningApplication?, mapping: Mapping?) -> [[Int]] {
        guard let a, let m = mapping, !CredentialWindows.hidden(a) else { return [] }
        return CaptureSource.maskRects(windows: ScreenCapturer.windowBounds(pid: a.processIdentifier), mapping: m)
    }
}

extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
}

/// Plays the live agent's voice (PCM16 24 kHz mono chunks) as it streams in.
public final class VoicePlayer {
    private lazy var node = AVAudioPlayerNode()
    lazy var format = AVAudioFormat(standardFormatWithSampleRate: 24_000, channels: 1)!
    lazy var engine: AVAudioEngine = {
        let graph = AVAudioEngine()
        graph.attach(node)
        graph.connect(node, to: graph.mainMixerNode, format: format)
        return graph
    }()
    private var lastPacket: UUID?
    private var echo: LiveEcho?
    var playbackTime: @Sendable () -> ContinuousClock.Instant = { .now }
    public var onLevel: ((Double) -> Void)?

    public init() {}

    func playLive(_ pcm: Data, caption: AudioCaption) {
        if echo == nil || !engine.isRunning { echo = LiveEcho() }
        // Give the caption and echo check a playback clock even for large network packets.
        // Normally 20 ms per buffer. Never schedule more than 64 for one packet.
        let size = max(960, 2 * ((pcm.count + 127) / 128))
        for i in stride(from: pcm.startIndex, to: pcm.endIndex, by: size) {
            caption.play(pcm[i...].prefix(size), on: self)
            if !engine.isRunning { break }  // do not retry a failed device on every slice
        }
    }

    func microphone(_ pcm: Data) -> Data {
        guard let echo, engine.isRunning else { return pcm }
        return echo.filter(pcm, at: playbackTime())
    }

    public func play(_ pcm: Data, played: @escaping () -> Void = {}) {
        let n = pcm.count / 2
        guard n > 0, let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(n)) else { played(); return }
        buf.frameLength = AVAudioFrameCount(n)
        let dst = buf.floatChannelData![0]
        pcm.withUnsafeBytes { bytes in
            for i in 0..<n {
                dst[i] = Float(bytes.loadUnaligned(fromByteOffset: i * 2, as: Int16.self)) / 32768
            }
        }
        if !engine.isRunning {
            if lastPacket != nil { node.stop() }  // Core Audio stopped with old samples still scheduled
            do { try engine.start() } catch { played(); return }
        }
        let id = UUID()
        lastPacket = id
        // An offline graph has no output device to acknowledge playback.
        let completion: AVAudioPlayerNodeCompletionCallbackType = engine.isInManualRenderingMode ? .dataRendered : .dataPlayedBack
        node.scheduleBuffer(buf, completionCallbackType: completion) { [weak self, weak echo, playbackTime] _ in
            if let echo {
                let when = playbackTime()
                DispatchQueue.main.async {
                    echo.played(UnsafeBufferPointer(start: buf.floatChannelData![0], count: n), at: when)
                }
            }
            played()
            // Let the next chunk arrive. Never stop a node on its audio callback.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                if self?.lastPacket == id { self?.stop() }
            }
        }
        // A running node with no scheduled samples can render a silent first block.
        if !node.isPlaying { node.play() }
        if let onLevel {
            let energy = UnsafeBufferPointer(start: dst, count: n).reduce(0.0) { $0 + Double($1) * Double($1) }
            onLevel(AudioLevel.level(rms: (energy / Double(n)).squareRoot()))
        }
    }

    /// Barge-in: drop whatever is still queued.
    public func flush() { stop() }

    public func stop() {
        echo = nil  // stop() can itself trigger callbacks for unplayed buffers
        guard lastPacket != nil else { return }
        lastPacket = nil
        node.stop()
        engine.stop()
    }
}
