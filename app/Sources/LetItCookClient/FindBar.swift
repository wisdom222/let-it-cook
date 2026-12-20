import AppKit
import Carbon
import LetItCookCore

/// One Find request. Only the focus transition leaves the Mac, never the field value.
struct FindBar {
    let app: ProcessIdentity
    let check: () -> Bool?  // nil while the original view still has focus

    func wait(current: () -> Bool) -> Bool {
        let until = DispatchTime.now() + .milliseconds(360)
        while .now() < until && current() {
            if let focused = check() { return focused && .now() < until && current() }
            usleep(20_000)
        }
        return false
    }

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
            && ["AXProtectedContent", "AXHidden"].allSatisfy { fields[$0] == nil || fields[$0] as? Bool == false }
    }

    private static func confirms(_ field: AXNode, in window: AXNode) -> Bool {
        let safe = AXNode.roleKeys + ["AXProtectedContent", "AXHidden"]
        let path = safe + [kAXParentAttribute]
        let bounds = [kAXPositionAttribute, kAXSizeAttribute]
        guard AXUIElementSetMessagingTimeout(field.element, 0.04) == .success,
              let kind = field.read(safe), permits(kind),
              let data = field.read(path + bounds + [kAXTitleAttribute, kAXDescriptionAttribute, "AXPlaceholderValue",
                                                    kAXEnabledAttribute, kAXFocusedAttribute, kAXWindowAttribute]),
              matches(data), let owner = try? field.link(data[kAXWindowAttribute]), CFEqual(owner.element, window.element),
              let box = AXNode.rect(data[kAXPositionAttribute], data[kAXSizeAttribute]), !box.isEmpty else { return false }
        var next = try? field.link(data[kAXParentAttribute])
        for _ in 0..<12 {
            guard let node = next, AXUIElementSetMessagingTimeout(node.element, 0.04) == .success else { return false }
            let atWindow = CFEqual(node.element, window.element)
            let extra = atWindow ? bounds + [kAXModalAttribute, kAXMinimizedAttribute] : []
            guard let fields = node.read(path + extra), permits(fields) else { return false }
            if atWindow || fields[kAXRoleAttribute] as? String == kAXWindowRole {
                return atWindow && fields[kAXRoleAttribute] as? String == kAXWindowRole
                    && fields[kAXSubroleAttribute] as? String == kAXStandardWindowSubrole
                    && fields[kAXModalAttribute] as? Bool == false && fields[kAXMinimizedAttribute] as? Bool == false
                    && AXNode.rect(fields[kAXPositionAttribute], fields[kAXSizeAttribute])?.contains(box) == true
            }
            next = try? node.link(fields[kAXParentAttribute])
        }
        return false
    }
}

extension FindBar {
    init?(_ pid: pid_t) {
        guard pid > 0, pid != getpid(), AXPermission.trusted, !IsSecureEventInputEnabled(),
              let app = ProcessIdentity.of(pid) else { return nil }
        let root = AXNode.application(pid: pid)
        func focus() -> (AXNode, AXNode)? {
            guard let data = root.read([kAXFocusedWindowAttribute, kAXFocusedUIElementAttribute]),
                  let window = try? root.link(data[kAXFocusedWindowAttribute]),
                  let field = try? root.link(data[kAXFocusedUIElementAttribute]) else { return nil }
            return (window, field)
        }
        guard AXUIElementSetMessagingTimeout(root.element, 0.04) == .success, let (window, before) = focus() else { return nil }
        self.init(app: app) {
            guard !IsSecureEventInputEnabled(), let (active, field) = focus(),
                  CFEqual(active.element, window.element) else { return false }
            if CFEqual(field.element, before.element) { return nil }
            guard Self.confirms(field, in: window), let (last, current) = focus() else { return false }
            return CFEqual(last.element, window.element) && CFEqual(current.element, field.element)
        }
    }
}
