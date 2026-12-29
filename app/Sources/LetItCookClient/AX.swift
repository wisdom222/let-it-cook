import AppKit
import ApplicationServices

/// Accessibility reads stay in one process. Input distinguishes an absent
/// attribute from an explicit reference to a different process.
public struct AXNode: CustomStringConvertible {
    public let element: AXUIElement

    public init(_ element: AXUIElement) { self.element = element }

    public static func application(pid: pid_t) -> AXNode { AXNode(AXUIElementCreateApplication(pid)) }

    public func attr(_ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(element, name as CFString, &value)
        return err == .success ? value : nil
    }

    public func string(_ name: String) -> String? {
        Self.text(attr(name))
    }

    static func text(_ value: CFTypeRef?) -> String? {
        value as? String ?? (value as? NSNumber)?.stringValue
    }

    typealias Attributes = [String: AnyObject]
    static let roleKeys = [kAXRoleAttribute, kAXSubroleAttribute]
    static let labels = roleKeys + [kAXTitleAttribute, kAXDescriptionAttribute]

    static func kind(_ fields: Attributes) -> (role: String, subrole: String)? {
        guard let role = fields[kAXRoleAttribute] as? String, !role.isEmpty,
              fields[kAXSubroleAttribute] == nil || fields[kAXSubroleAttribute] is String else { return nil }
        return (role, fields[kAXSubroleAttribute] as? String ?? "")
    }

    /// Ignore only absent attributes. Any other per-slot failure invalidates
    /// the read, even when macOS reports success for the whole batch.
    static func checked(_ names: [String], _ items: [AnyObject]) -> Attributes? {
        guard items.count == names.count else { return nil }
        var values = Attributes(minimumCapacity: names.count)
        for (key, value) in zip(names, items) {
            if value is NSNull { continue }
            if CFGetTypeID(value) == AXValueGetTypeID(), AXValueGetType(value as! AXValue) == .axError {
                var error = AXError.success
                guard AXValueGetValue(value as! AXValue, .axError, &error), error == .noValue || error == .attributeUnsupported else { return nil }
            } else {
                values[key] = value
            }
        }
        return values
    }

    func read(_ names: [String]) -> Attributes? {
        var raw: CFArray?
        let error = AXUIElementCopyMultipleAttributeValues(element, names as CFArray, [], &raw)
        if error == .notImplemented {
            var values = Attributes()
            for name in names {
                var value: CFTypeRef?
                let status = AXUIElementCopyAttributeValue(element, name as CFString, &value)
                guard status == .success || status == .noValue || status == .attributeUnsupported else { return nil }
                if status == .success { values[name] = value }
            }
            return values
        }
        guard error == .success, let values = raw as? [AnyObject] else { return nil }
        return Self.checked(names, values)
    }

    public var role: String { string(kAXRoleAttribute) ?? "" }
    public var subrole: String { string(kAXSubroleAttribute) ?? "" }
    public var title: String { string(kAXTitleAttribute) ?? "" }
    public var identifier: String { string(kAXIdentifierAttribute) ?? "" }
    public var label: String { string(kAXDescriptionAttribute) ?? "" }
    public var value: String? { string(kAXValueAttribute) }
    public var enabled: Bool { (attr(kAXEnabledAttribute) as? Bool) ?? true }
    public var pid: pid_t {
        var p: pid_t = 0
        AXUIElementGetPid(element, &p)
        return p
    }

    public var children: [AXNode] { nodes(kAXChildrenAttribute) }
    public var windows: [AXNode] { nodes(kAXWindowsAttribute) }
    public var parent: AXNode? { node(kAXParentAttribute) }
    public var focused: AXNode? { node(kAXFocusedUIElementAttribute) }

    private func nodes(_ name: String) -> [AXNode] {
        guard let items = attr(name) as? [AXUIElement], !items.isEmpty else { return [] }
        let owner = pid
        guard owner > 0 else { return [] }
        return items.lazy.map(AXNode.init).filter { $0.pid == owner }
    }

    /// A missing link may allow an event fallback. A link to another process must stop input.
    struct OffTarget: Error {}
    func owned(_ candidate: AXNode?) throws -> AXNode? {
        guard let candidate else { return nil }
        let owner = pid
        guard owner > 0, candidate.pid == owner else { throw OffTarget() }
        return candidate
    }

    func node(_ name: String) -> AXNode? { try? related(name) }

    func related(_ name: String) throws -> AXNode? {
        try link(attr(name))
    }

    func link(_ value: CFTypeRef?) throws -> AXNode? {
        guard let v = value, CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
        return try owned(AXNode(v as! AXUIElement))
    }

    func matchesFocus(_ node: AXNode) -> Bool? {
        do { return try related(kAXFocusedUIElementAttribute).map { CFEqual($0.element, node.element) } }
        catch { return false }
    }

    /// Every window we can reach. `AXWindows` can come back empty (for example
    /// while the app's windows sit on another Space), so also try the main and
    /// focused window, the focused element's window, and window children.
    public var allWindows: [AXNode] {
        var out = windows
        let focus = focused
        let extra = [node(kAXMainWindowAttribute), node(kAXFocusedWindowAttribute), focus?.node(kAXWindowAttribute),
                     focus.flatMap { $0.role == "AXWindow" ? $0 : nil }]
        for case let w? in extra where !out.contains(where: { CFEqual($0.element, w.element) }) { out.append(w) }
        for c in children where c.role == "AXWindow" && !out.contains(where: { CFEqual($0.element, c.element) }) { out.append(c) }
        return out
    }

    /// Frame in Quartz global points (top-left origin).
    public var frame: CGRect? {
        Self.rect(attr(kAXPositionAttribute), attr(kAXSizeAttribute))
    }

    static func rect(_ p: CFTypeRef?, _ s: CFTypeRef?) -> CGRect? {
        var point = CGPoint.zero, size = CGSize.zero
        guard let p, let s, CFGetTypeID(p) == AXValueGetTypeID(), CFGetTypeID(s) == AXValueGetTypeID(),
              AXValueGetValue(p as! AXValue, .cgPoint, &point), AXValueGetValue(s as! AXValue, .cgSize, &size),
              point.x.isFinite, point.y.isFinite, size.width.isFinite, size.height.isFinite else { return nil }
        return CGRect(origin: point, size: size)
    }

    public var actions: [String] {
        var names: CFArray?
        guard AXUIElementCopyActionNames(element, &names) == .success, let arr = names as? [String] else { return [] }
        return arr
    }

    public func isSettable(_ name: String) -> Bool {
        var settable = DarwinBoolean(false)
        return AXUIElementIsAttributeSettable(element, name as CFString, &settable) == .success && settable.boolValue
    }

    @discardableResult
    public func perform(_ action: String) -> Bool {
        AXUIElementPerformAction(element, action as CFString) == .success
    }

    @discardableResult
    public func set(_ name: String, _ value: CFTypeRef) -> Bool {
        AXUIElementSetAttributeValue(element, name as CFString, value) == .success
    }

    /// Hit test. On an application element the app itself answers, so this
    /// works even when other windows cover the point.
    public func element(at point: CGPoint) -> AXNode? { try? hit(at: point, refine: false) }

    func hit(at point: CGPoint, refine: Bool) throws -> AXNode? {
        var out: AXUIElement?
        let status = AXUIElementCopyElementAtPosition(element, Float(point.x), Float(point.y), &out)
        let hit = try owned(status == .success ? out.map(AXNode.init) : nil)
        return refine ? deepest(at: point, hit: hit) : hit
    }

    /// Hit test with a fallback: when the app does not answer the hit test
    /// (seen right after launch), walk its windows for the smallest element
    /// whose frame holds the point.
    public func elementOrDeepest(at p: CGPoint) -> AXNode? { try? hit(at: p, refine: true) }

    private func deepest(at p: CGPoint, hit: AXNode?) -> AXNode? {
        // Inactive apps can answer with an element that does not hold the point
        // (often their menu bar); ignore such hits.
        var stack: [AXNode] = []
        if let hit {
            let role = hit.role
            if role != "AXApplication", hit.frame?.contains(p) == true {
                // Refine coarse hits on containers. A hit on a leaf is final.
                guard ["AXWindow", "AXGroup", "AXScrollArea", "AXSplitGroup", "AXLayoutArea"].contains(role) else { return hit }
                stack = [hit]
            }
        }
        if stack.isEmpty { stack = allWindows }
        var best: (AXNode, CGFloat)?
        var seen = 0
        while let n = stack.popLast(), seen < 3000 {
            seen += 1
            guard let f = n.frame, f.contains(p) else { continue }
            let area = f.width * f.height
            if best == nil || area <= best!.1 { best = (n, area) }
            stack.append(contentsOf: n.children)
        }
        return best?.0
    }

    /// Depth-first search, bounded so a huge tree cannot stall the executor.
    public func first(maxNodes: Int = 4000, where match: (AXNode) -> Bool) -> AXNode? {
        var stack = [self]
        var seen = 0
        while let n = stack.popLast(), seen < maxNodes {
            seen += 1
            if match(n) { return n }
            if !n.isSecure { stack.append(contentsOf: n.children.reversed()) }
        }
        return nil
    }

    public static let textRoles: Set<String> = ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"]
    public static let pressRoles: Set<String> = [
        "AXButton", "AXCheckBox", "AXRadioButton", "AXMenuItem", "AXMenuButton", "AXPopUpButton",
        "AXLink", "AXDisclosureTriangle", "AXMenuBarItem", "AXTab",
    ]

    public var isText: Bool { Self.textRoles.contains(role) }

    /// A password field (NSSecureTextField reports role AXTextField with
    /// subrole AXSecureTextField). Its value is never read back or reported.
    public var isSecure: Bool { AXSearch.isSecure(role: role, subrole: subrole) }

    public var summary: [String: String] {
        guard CredentialWindows.readable(pid), let fields = read(Self.labels + [kAXIdentifierAttribute]),
              let kind = Self.kind(fields) else { return [:] }
        var d = ["role": kind.role]
        d["title"] = Self.text(fields[kAXTitleAttribute])?.nilIfEmpty
        d["id"] = Self.text(fields[kAXIdentifierAttribute])?.nilIfEmpty
        d["label"] = Self.text(fields[kAXDescriptionAttribute])?.nilIfEmpty
        if !AXSearch.isSecure(role: kind.role, subrole: kind.subrole), let v = value?.nilIfEmpty { d["value"] = String(v.prefix(200)) }
        return d
    }

    public var description: String {
        let d = summary
        let name = d["title"] ?? d["label"] ?? d["id"]
        return (d["role"] ?? "") + (name.map { " '\($0)'" } ?? "") + (d["value"].map { " value='\($0.prefix(60))'" } ?? "")
    }
}

public enum AXPermission {
    public static let pane = "Privacy_Accessibility"
    public static let settings = guide(for: ProcessInfo.processInfo.operatingSystemVersion)

    /// The same settings link has three destinations across supported Macs.
    static func guide(for version: OperatingSystemVersion) -> (name: String, page: String, note: String?) {
        switch (version.majorVersion, version.minorVersion) {
        case (..<27, _):
            return ("Accessibility", "Accessibility", nil)
        case (27, ..<3):
            let page = "Device Control and Data Access"
            return ("Accessibility", page, "Find Accessibility under \(page).")
        default:
            let page = "System & App Protection Override"
            return (page, page, "When prompted, choose only the apps you want Let it Cook to control.")
        }
    }

    public static var trusted: Bool { AXIsProcessTrusted() }

    /// Shows the system prompt only when `prompt` is true.
    public static func check(prompt: Bool) -> Bool {
        let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
        return AXIsProcessTrustedWithOptions([key: prompt] as CFDictionary)
    }
}

/// Finding running apps by name or bundle id.
public enum Apps {
    /// A tie at one level must never fall through to a different process.
    static func unique<T>(_ apps: [T], by rules: ((T) -> Bool)...) -> T? {
        for rule in rules {
            let hits = apps.filter(rule)
            if !hits.isEmpty { return hits.count == 1 ? hits[0] : nil }
        }
        return nil
    }

    public static func find(_ nameOrBundle: String) -> NSRunningApplication? {
        let q = nameOrBundle.lowercased()
        return unique(NSWorkspace.shared.runningApplications, by: { $0.bundleIdentifier?.lowercased() == q },
                      { $0.localizedName?.lowercased() == q }, { $0.executableURL?.lastPathComponent.lowercased() == q })
    }

    public static var frontmost: NSRunningApplication? { NSWorkspace.shared.frontmostApplication }

    /// The app that owns the on-screen window under a global point.
    public static func pidAt(_ p: CGPoint, excluding: Set<pid_t> = []) -> pid_t? {
        AppWindow.visible().first { !excluding.contains($0.pid) && $0.frame.contains(p) }?.pid
    }
}
