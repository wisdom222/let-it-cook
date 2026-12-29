import AppKit
import LetItCookCore

/// Reads the target app's element table (`ax.elements`) with the same walk
/// `ax.query` uses (`AXSearch`), and re-reads one element before acting.
///
/// Privacy: only the app the capture is bound to (pid plus start time) is
/// read, never another app; password fields and what is under them are never
/// listed; elements whose top-left is not on the frame are skipped.
public enum ElementReader {
    /// Roles the model acts on directly (listed first).
    static let actionable: Set<String> = AXNode.textRoles.union(AXNode.pressRoles).union(["AXCell", "AXRow"])

    /// One reading, never stored on the live AX handle. Only a non-secure
    /// element with a known role may be asked for labels or traversed.
    struct Control {
        static let layout = AXNode.roleKeys + [kAXPositionAttribute, kAXSizeAttribute, kAXEnabledAttribute]
        static let names = AXNode.labels + [kAXIdentifierAttribute, "AXPlaceholderValue"]
        static let details = names + [kAXHelpAttribute]
        static let content = details + [kAXValueAttribute]
        let role, subrole, title, label, id, placeholder, help, value: String
        let frame: CGRect?
        let enabled, inexact: Bool
        let selection: Int8?
        let box: (x: Int, y: Int, w: Int, h: Int)?
        let children: [AXNode]

        init?(_ read: ([String]) -> AXNode.Attributes?, mapping: Mapping? = nil, window: AXNode? = nil,
              readFieldValues: Bool = true, incomplete: () -> Void = {}) {
            guard let layout = read(Self.layout), let kind = AXNode.kind(layout),
                  let active = AXNode.flag(layout[kAXEnabledAttribute], default: true) else {
                incomplete()
                return nil
            }
            (role, subrole) = kind
            guard !AXSearch.isSecure(role: role, subrole: subrole) else { return nil }
            frame = AXNode.rect(layout[kAXPositionAttribute], layout[kAXSizeAttribute])
            enabled = active
            var clipped = false
            if let m = mapping, AXSearch.roles.contains(role), let f = frame, f.width > 1, f.height > 1,
               let a = m.toShot(f.minX, f.minY),
               let b = m.toShot(min(f.maxX, m.display.x + m.display.widthPt - 0.5), min(f.maxY, m.display.y + m.display.heightPt - 0.5)) {
                box = (a.x, a.y, max(1, b.x - a.x), max(1, b.y - a.y))
                clipped = f.maxX > m.display.x + m.display.widthPt || f.maxY > m.display.y + m.display.heightPt
            } else { box = nil }
            // Only selections need a value during the pre-action name check.
            let field = AXNode.textRoles.contains(role)
            let choice = role == "AXCheckBox" || role == "AXRadioButton"
            let readValue = mapping == nil ? choice : box != nil && (readFieldValues || !field)
            var keys = mapping == nil ? Self.names : AXNode.labels
            if box != nil { keys = readValue ? Self.content : Self.details }
            else if readValue { keys.append(kAXValueAttribute) }
            if window != nil { keys.append(kAXWindowAttribute) }
            if mapping != nil && !field { keys.append(kAXChildrenAttribute) }
            guard let fields = read(keys), let current = AXNode.kind(fields), current == kind else { incomplete(); return nil }
            if let window {
                guard let now = fields[kAXWindowAttribute], CFEqual(now, window.element) else { return nil }
            }
            func text(_ key: String) -> String { AXNode.text(fields[key]) ?? "" }
            title = text(kAXTitleAttribute)
            label = text(kAXDescriptionAttribute)
            id = text(kAXIdentifierAttribute)
            placeholder = text("AXPlaceholderValue")
            let tip = text(kAXHelpAttribute), raw = readValue ? text(kAXValueAttribute) : ""
            help = String(tip.prefix(ElementContext.nameLimit))
            value = String(raw.prefix(120))
            selection = choice ? Int8(raw) : nil
            inexact = clipped || tip != help || raw != value
            children = (fields[kAXChildrenAttribute] as? [AXUIElement])?.map(AXNode.init) ?? []
        }

        var reportedRole: String { AXSearch.reportedRole(role: role, subrole: subrole) }

        func info(ancestor: String, dialog: String, layer: String?, includeUnnamedFields: Bool = false) -> AXElementInfo? {
            guard let box else { return nil }
            let unnamed = title.isEmpty && label.isEmpty && id.isEmpty && placeholder.isEmpty
            guard !unnamed || !value.isEmpty || (includeUnnamedFields && AXNode.textRoles.contains(role)) ||
                  ElementContext.listsUnnamed(pressable: AXNode.pressRoles.contains(role), help: help, ancestor: ancestor)
            else { return nil }
            return AXElementInfo(role: reportedRole, title: title.nilIfEmpty, label: label.nilIfEmpty,
                                 placeholder: placeholder.nilIfEmpty, id: id.nilIfEmpty, value: value.nilIfEmpty,
                                 x: box.x, y: box.y, w: box.w, h: box.h, enabled: enabled ? nil : false,
                                 help: help.nilIfEmpty, ancestor: unnamed && help.isEmpty ? ancestor.nilIfEmpty : nil,
                                 dialog: dialog.nilIfEmpty, layer: layer, inexact: inexact ? true : nil)
        }

        var observedLabels: [String: String] {
            ["role": role, "title": title, "id": id, "label": label].filter { !$0.value.isEmpty }
        }

        func snapshot(_ f: CGRect, pid: pid_t) -> ElementSnapshot {
            ElementSnapshot(role: reportedRole, name: [title, label, placeholder, id].joined(separator: "\u{1F}"),
                            frame: [f.minX, f.minY, f.width, f.height], enabled: enabled, pid: pid, selection: selection)
        }
    }

    /// The executor always takes a fresh reading, including the field's current subrole.
    public static func snapshot(_ n: AXNode) -> ElementSnapshot? {
        guard let control = Control(n.read), let f = control.frame else { return nil }
        return control.snapshot(f, pid: n.pid)
    }

    /// A named control can have a twin outside the capture. Use labels from
    /// the existing walk locally. Only the visible row gets an inexact flag.
    struct HiddenNames {
        private var names = Set<String>()

        static func key(_ name: String) -> String {
            // Fold width before comparing separators. Keep ASCII labels off the Foundation path.
            let folded = name.utf8.allSatisfy { $0 < 127 } ? name.lowercased() :
                name.folding(options: [.caseInsensitive, .widthInsensitive], locale: nil)
            var bytes = [UInt8](), gap = false
            bytes.reserveCapacity(folded.utf8.count)
            for u in folded.unicodeScalars {
                if !u.isASCII && (u.properties.generalCategory == .format || u.properties.isDefaultIgnorableCodePoint) { continue }
                let space = u.value < 127 ? u.value <= 32 : u.properties.isWhitespace || u.properties.generalCategory == .control
                if space || u == "-" || u == "_" { gap = !bytes.isEmpty; continue }
                if gap { bytes.append(32); gap = false }
                if u.isASCII { bytes.append(UInt8(u.value)) } else { bytes.append(contentsOf: u.utf8) }
            }
            return String(decoding: bytes, as: UTF8.self)
        }

        mutating func add(_ name: String) {
            if !name.isEmpty { names.insert(Self.key(name)) }
        }

        func mark<Ref>(_ rows: inout [ElementEntry<Ref>]) {
            guard !names.isEmpty else { return }
            for i in rows.indices where rows[i].info.role == "AXButton" || rows[i].info.role == "AXCheckBox" {
                let info = rows[i].info
                if [info.title, info.label].compactMap({ $0 }).contains(where: { names.contains(Self.key($0)) }) {
                    rows[i].info.inexact = true
                }
            }
        }
    }

    /// The numbered table for one frame: actionable and enabled first, at most `limit`.
    public static func table(of app: NSRunningApplication?, mapping: Mapping?, limit: Int = ElementOrdering.defaultLimit,
                             verifyButtons: Bool = false)
        -> (entries: [ElementEntry<AXNode>], truncated: Bool)
    {
        var hidden = HiddenNames()
        let (_, entries, incomplete) = AXSearch.collect(of: app, mapping: mapping, limit: limit * 3, maxNodes: 4000,
                                                       offscreen: { hidden.add($0) }) { node, info, control, f, window in
            let snap = control.snapshot(f, pid: node.pid)
            return ElementEntry(info: info, actionable: actionable.contains(info.role), snapshot: snap, ref: node, window: window)
        }
        return numbered(entries, limit: limit, incomplete: incomplete, hidden: hidden, verifyButtons: verifyButtons)
    }

    /// Only a wire limit, never an interrupted walk, can leave a provably unique button.
    static func numbered<Ref>(_ entries: [ElementEntry<Ref>], limit: Int, incomplete: Bool, hidden: HiddenNames = HiddenNames(),
                              verifyButtons: Bool = true)
        -> ([ElementEntry<Ref>], Bool)
    {
        var (rows, cut) = ElementOrdering.numbered(entries, limit: limit)
        hidden.mark(&rows)
        guard cut, !incomplete, verifyButtons, rows.contains(where: { $0.info.role == "AXButton" }) else {
            return (rows, cut || incomplete)
        }
        var owners = [String: Int]()
        for (i, entry) in entries.enumerated() {
            let e = entry.info
            guard e.layer == nil && e.dialog == nil else { return (rows, true) }
            for case let name? in [e.title, e.label, e.placeholder, e.id, e.help, e.value, e.ancestor] {
                let key = HiddenNames.key(name)
                if let previous = owners.updateValue(i, forKey: key), previous != i { owners[key] = -1 }
            }
        }
        for i in rows.indices {
            let e = rows[i].info
            guard e.role == "AXButton", e.enabled != false, e.inexact != true, rows[i].window != nil,
                  let name = e.title ?? e.label, let owner = owners[HiddenNames.key(name)], owner >= 0 else { continue }
            rows[i].info.unique_button = true
        }
        return (rows, true)
    }
}
