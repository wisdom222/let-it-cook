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

    private static func snapshot(_ n: AXNode, _ role: String, _ f: CGRect, _ names: String?...) -> ElementSnapshot {
        ElementSnapshot(role: role, name: names.map { $0 ?? "" }.joined(separator: "\u{1F}"),
                        frame: [f.minX, f.minY, f.width, f.height], enabled: n.enabled, pid: n.pid)
    }

    /// The executor always takes a fresh reading, including the field's current subrole.
    public static func snapshot(_ n: AXNode) -> ElementSnapshot? {
        let role = n.role, subrole = n.subrole
        guard !role.isEmpty, !AXSearch.isSecure(role: role, subrole: subrole), let f = n.frame else { return nil }
        return snapshot(n, AXSearch.reportedRole(role: role, subrole: subrole), f,
                        n.title, n.label, n.string("AXPlaceholderValue"), n.identifier)
    }

    /// The numbered table for one frame: actionable and enabled first, at most `limit`.
    public static func table(of app: NSRunningApplication?, mapping: Mapping?, limit: Int = ElementOrdering.defaultLimit)
        -> (entries: [ElementEntry<AXNode>], truncated: Bool)
    {
        let (_, entries) = AXSearch.collect(of: app, mapping: mapping, limit: limit * 3, maxNodes: 4000) { node, info, f in
            let snap = snapshot(node, info.role, f, info.title, info.label, info.placeholder, info.id)
            return ElementEntry(info: info, actionable: actionable.contains(info.role), snapshot: snap, ref: node)
        }
        let (numbered, cut) = ElementOrdering.numbered(entries, limit: limit)
        return (numbered, cut || entries.count >= limit * 3)
    }
}
