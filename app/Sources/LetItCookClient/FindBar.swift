import AppKit
import Carbon
import LetItCookCore

/// Keep the window and controls local. Only the requested transition leaves the Mac.
struct ShortcutCheck {
    let app: ProcessIdentity
    let check: () -> Bool?  // nil while the original state is unchanged

    func wait(current: () -> Bool) -> Bool {
        let until = DispatchTime.now() + .milliseconds(360)
        while .now() < until && current() {
            if let changed = check() { return changed && .now() < until && current() }
            usleep(20_000)
        }
        return false
    }
}

enum FindBar {
    static func matches(_ fields: AXNode.Attributes) -> Bool {
        guard permits(fields), let (role, subrole) = AXNode.kind(fields),
              fields[kAXEnabledAttribute] as? Bool == true, fields[kAXFocusedAttribute] as? Bool == true else { return false }
        let search = AXSearch.reportedRole(role: role, subrole: subrole) == "AXSearchField"
        guard search || role == kAXTextFieldRole && subrole.isEmpty else { return false }
        let name = ElementContext.name(title: fields[kAXTitleAttribute] as? String ?? "",
                                       label: fields[kAXDescriptionAttribute] as? String ?? "",
                                       placeholder: fields["AXPlaceholderValue"] as? String ?? "", help: "").lowercased()
        return search && ["find", "查找", "尋找", "buscar"].contains(name)
            || ["find in page", "find on page", "在页面中查找", "在網頁中尋找", "buscar en la página"].contains(name)
    }

    /// Reject webpage controls, sheets and detached or protected fields, even with a matching label.
    static func permits(_ fields: AXNode.Attributes) -> Bool {
        guard let (role, subrole) = AXNode.kind(fields) else { return false }
        return !["AXUnknown", "AXWebArea", "AXMenuItem", "AXMenuBarItem"].contains(role)
            && !ElementContext.isSecure(role: role, subrole: subrole)
            && ElementContext.layer(role: role, subrole: subrole) == nil
            && visibility.allSatisfy { fields[$0] == nil || fields[$0] as? Bool == false }
    }

    static let visibility = ["AXProtectedContent", "AXHidden"]
    static let windowKeys = [kAXModalAttribute, kAXMinimizedAttribute]

    static func standardWindow(_ fields: AXNode.Attributes) -> Bool {
        fields[kAXRoleAttribute] as? String == kAXWindowRole && fields[kAXSubroleAttribute] as? String == kAXStandardWindowSubrole
            && windowKeys.allSatisfy { fields[$0] as? Bool == false }
    }

    static func contains(_ field: AXNode, in window: AXNode, requireFind: Bool, stopped: () -> Bool = { false }) -> Bool {
        let safe = AXNode.roleKeys + visibility
        let path = safe + [kAXParentAttribute]
        let bounds = [kAXPositionAttribute, kAXSizeAttribute]
        guard !stopped(), field.limitShortcutWait(),
              let data = field.read(path + [kAXWindowAttribute] + (requireFind ? bounds : [])), permits(data),
              let owner = try? field.link(data[kAXWindowAttribute]), CFEqual(owner.element, window.element) else { return false }
        let box = AXNode.rect(data[kAXPositionAttribute], data[kAXSizeAttribute])
        if requireFind {
            guard box?.isEmpty == false,
                  let label = field.read(safe + [kAXTitleAttribute, kAXDescriptionAttribute, "AXPlaceholderValue",
                                                 kAXEnabledAttribute, kAXFocusedAttribute]), matches(label) else { return false }
        }
        var next = try? field.link(data[kAXParentAttribute])
        for _ in 0..<12 {
            guard !stopped(), let node = next, node.limitShortcutWait() else { return false }
            let atWindow = CFEqual(node.element, window.element)
            let extra = atWindow ? windowKeys + (requireFind ? bounds : []) : []
            guard let fields = node.read(path + extra), permits(fields) else { return false }
            if atWindow || fields[kAXRoleAttribute] as? String == kAXWindowRole {
                guard atWindow, standardWindow(fields) else { return false }
                guard let box else { return !requireFind }
                return AXNode.rect(fields[kAXPositionAttribute], fields[kAXSizeAttribute])?.contains(box) == true
            }
            next = try? node.link(fields[kAXParentAttribute])
        }
        return false
    }

    static func focus(in root: AXNode) -> (AXNode, AXNode)? {
        guard let data = root.read([kAXFocusedWindowAttribute, kAXFocusedUIElementAttribute]),
              let window = try? root.link(data[kAXFocusedWindowAttribute]),
              let field = try? root.link(data[kAXFocusedUIElementAttribute]) else { return nil }
        return (window, field)
    }
}

extension AXNode {
    func limitShortcutWait() -> Bool { AXUIElementSetMessagingTimeout(element, 0.04) == .success }
}

extension ShortcutCheck {
    init?(_ pid: pid_t, window expected: AXNode?, tab: TabAction?, stopped: () -> Bool) throws {
        guard pid > 0, pid != getpid(), AXPermission.trusted, !IsSecureEventInputEnabled(),
              let app = ProcessIdentity.of(pid) else { return nil }
        let root = AXNode.application(pid: pid)
        guard root.limitShortcutWait() else { return nil }
        if let tab {
            try self.init(tab, app: app, root: root, stopped: stopped)
            return
        }
        guard let (window, before) = FindBar.focus(in: root),
              expected.map({ CFEqual(window.element, $0.element) }) != false else { return nil }
        self.init(app: app) {
            guard !IsSecureEventInputEnabled(), let (active, field) = FindBar.focus(in: root),
                  CFEqual(active.element, window.element) else { return false }
            if CFEqual(field.element, before.element) { return nil }
            guard FindBar.contains(field, in: window, requireFind: true), let (last, current) = FindBar.focus(in: root) else { return false }
            return CFEqual(last.element, window.element) && CFEqual(current.element, field.element)
        }
    }
}
