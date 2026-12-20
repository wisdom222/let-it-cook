import AppKit
import Carbon
import LetItCookCore

/// Resolve a native document command without reading document text or typing a shortcut.
enum FindMenu {
    static let apps = ["/System/Applications/TextEdit.app", "/System/Applications/Preview.app",
                       "/System/Applications/Notes.app"]
    private static let edit = ["Edit", "编辑", "編輯", "Edición"]
    private static let group = ["Find", "查找", "尋找", "Buscar"]
    private static let titles = ["Find…", "查找…", "尋找⋯", "Buscar…"]
    static let labels = [kAXRoleAttribute, kAXTitleAttribute, kAXEnabledAttribute, kAXSelectedAttribute]
    static let attributes = labels + [kAXMenuItemCmdCharAttribute, kAXMenuItemCmdModifiersAttribute]

    static func accepts(_ fields: AXNode.Attributes) -> Bool {
        guard let title = fields[kAXTitleAttribute] as? String, titles.contains(title),
              let mods = fields[kAXMenuItemCmdModifiersAttribute], CFGetTypeID(mods) == CFNumberGetTypeID() else { return false }
        return fields[kAXRoleAttribute] as? String == kAXMenuItemRole
            && fields[kAXEnabledAttribute] as? Bool == true
            && fields[kAXSelectedAttribute] as? Bool != true
            && fields[kAXMenuItemCmdCharAttribute] as? String == "F"
            && mods as? Int == 0  // Command alone
    }

    static func item(in root: AXNode, stopped: () -> Bool) -> AXNode? {
        func unique(_ parent: AXNode, names: [String], role: String) -> AXNode? {
            guard !stopped() else { return nil }
            var match: AXNode?
            let children = parent.children
            guard children.count <= 128 else { return nil }
            for node in children {
                guard !stopped(), node.limitShortcutWait(), let fields = node.read(labels),
                      fields[kAXSelectedAttribute] as? Bool != true else { return nil }
                guard let name = fields[kAXTitleAttribute] as? String, names.contains(name) else { continue }
                guard match == nil, fields[kAXRoleAttribute] as? String == role,
                      fields[kAXEnabledAttribute] as? Bool == true else { return nil }
                match = node
            }
            return match
        }
        func submenu(_ parent: AXNode, _ names: [String], _ role: String) -> AXNode? {
            guard let item = unique(parent, names: names, role: role), !stopped() else { return nil }
            let children = item.children
            guard children.count == 1, !stopped(), children[0].limitShortcutWait(), children[0].role == kAXMenuRole else { return nil }
            return children[0]
        }
        guard !stopped(), let bar = root.node(kAXMenuBarAttribute), bar.limitShortcutWait(), bar.role == kAXMenuBarRole,
              let edit = submenu(bar, edit, kAXMenuBarItemRole), let find = submenu(edit, group, kAXMenuItemRole),
              let item = unique(find, names: titles, role: kAXMenuItemRole), !stopped(),
              let fields = item.read(attributes), accepts(fields), item.actions.contains(kAXPressAction) else { return nil }
        return item
    }
}

extension Executor {
    func openFind(in window: AXNode) -> ExecOutcome {
        let pid = window.pid
        guard pid > 0, pid != ownPID, !interrupted, frontmostPID() == pid else { return .staleTarget }
        let root = AXNode.application(pid: pid)
        let deadline = DispatchTime.now() + .milliseconds(240)
        func stopped() -> Bool { .now() >= deadline || interrupted }
        func current() -> Bool {
            guard !stopped(), !IsSecureEventInputEnabled(), let (active, focus) = FindBar.focus(in: root),
                  CFEqual(active.element, window.element),
                  FindBar.contains(focus, in: window, requireFind: false, stopped: stopped) else { return false }
            return !stopped() && frontmostPID() == pid
        }
        guard root.limitShortcutWait(), current() else { return .staleTarget }
        guard let item = FindMenu.item(in: root, stopped: stopped), !stopped() else {
            if stopped() { return .staleTarget }
            return ExecOutcome(ok: false, error: "no_find_menu", via: "none")
        }
        guard beforeShortcut?(pid) != false, current(), let fields = item.read(FindMenu.attributes),
              FindMenu.accepts(fields), !stopped() else { return .staleTarget }
        return axAction(item.perform(kAXPressAction))
    }
}
