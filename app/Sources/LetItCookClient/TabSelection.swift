import AppKit
import Carbon
import LetItCookCore

enum TabAction: String {
    case next, previous, new

    var command: Command {
        switch self {
        case .next: return .press(keys: ["control", "tab"])
        case .previous: return .press(keys: ["control", "shift", "tab"])
        case .new: return .press(keys: ["cmd", "t"])
        }
    }
}

/// Compare identities in native tab order. A title can change without a tab switch.
struct TabSelection<T: Hashable>: Equatable {
    let tabs: [T]
    let index: Int

    init?(_ tabs: [T], selected: T) {
        guard let index = tabs.firstIndex(of: selected), Set(tabs).count == tabs.count else { return nil }
        self.tabs = tabs
        self.index = index
    }

    func check(_ action: TabAction, _ after: Self) -> Bool? {
        let selected = after.tabs[after.index]
        if action == .new {
            if selected == tabs[index] { return nil }  // insertion may precede selection
            return after.tabs.count == tabs.count + 1 && after.tabs.filter { $0 != selected } == tabs
        }
        guard tabs == after.tabs, tabs.count > 1 else { return false }
        if index == after.index { return nil }
        return after.index == (index + (action == .next ? 1 : tabs.count - 1)) % tabs.count
    }
}

extension AXNode {
    /// Search only the native window structure. Never enter a webpage, sheet or tab's contents.
    func tabGroup(stopped: () -> Bool = { false }) throws -> AXNode? {
        var pending: [(AXNode, AXNode?)] = [(self, nil)], match: AXNode?
        let owner = pid, deadline = DispatchTime.now() + .milliseconds(100)
        var visited = Set<AXUIElement>()
        while let (node, parent) = pending.popLast() {
            let path = parent == nil ? FindBar.windowKeys : [kAXParentAttribute]
            guard .now() < deadline, !stopped(), visited.insert(node.element).inserted, node.limitShortcutWait(),
                  let fields = node.read(Self.roleKeys + FindBar.visibility + path),
                  let (role, subrole) = Self.kind(fields) else { return nil }
            if fields["AXHidden"] as? Bool == true { continue }
            if ElementContext.layer(role: role, subrole: subrole) != nil || FindBar.windowKeys.contains(where: { fields[$0] as? Bool == true }) {
                throw OffTarget()
            }
            guard FindBar.permits(fields) else { continue }
            if let parent {
                guard [kAXToolbarRole, kAXGroupRole, kAXSplitGroupRole, kAXTabGroupRole].contains(role) else { continue }
                guard let actual = try? node.link(fields[kAXParentAttribute]), CFEqual(actual.element, parent.element) else { return nil }
            } else if !FindBar.standardWindow(fields) { return nil }
            if role == kAXTabGroupRole {
                guard match == nil else { return nil }
                match = node
                continue
            }
            guard .now() < deadline, !stopped(), let children = node.attr(kAXChildrenAttribute) as? [AXUIElement],
                  visited.count + pending.count + children.count <= 64 else { return nil }
            for child in children.map(AXNode.init) where child.pid == owner { pending.append((child, node)) }
        }
        return match
    }

    func tabSelection(in window: AXNode) -> TabSelection<AXUIElement>? {
        guard let fields = read(Self.roleKeys + FindBar.visibility + [kAXWindowAttribute, kAXTabsAttribute, kAXValueAttribute]),
              FindBar.permits(fields), fields[kAXRoleAttribute] as? String == kAXTabGroupRole,
              let parent = try? link(fields[kAXWindowAttribute]), CFEqual(parent.element, window.element),
              let tabs = fields[kAXTabsAttribute] as? [AXUIElement], tabs.count <= 256,
              let selected = try? link(fields[kAXValueAttribute]) else { return nil }
        let owner = pid
        guard tabs.allSatisfy({ AXNode($0).pid == owner }) else { return nil }
        return TabSelection(tabs, selected: selected.element)
    }
}

extension ShortcutCheck {
    init?(_ action: TabAction, app: ProcessIdentity, root: AXNode, stopped: () -> Bool) throws {
        guard let window = root.node(kAXFocusedWindowAttribute) else { return nil }
        func current() -> Bool {
            guard !IsSecureEventInputEnabled(), let active = root.node(kAXFocusedWindowAttribute) else { return false }
            return CFEqual(active.element, window.element)
        }
        let group = try window.tabGroup(stopped: stopped)
        guard !stopped(), current() else { throw AXNode.OffTarget() }
        let before = group?.tabSelection(in: window)
        guard !stopped(), current() else { throw AXNode.OffTarget() }
        guard let group, let before else { return nil }
        self.init(app: app) {
            guard current(), let after = group.tabSelection(in: window) else { return false }
            guard let changed = before.check(action, after) else { return nil }
            guard changed, let visible = try? window.tabGroup(), CFEqual(visible.element, group.element) else { return false }
            return group.tabSelection(in: window) == after && current()
        }
    }
}
