import AppKit
import Carbon
import LetItCookCore

/// Compare the browser's native window metadata. An address field may still contain an unsubmitted draft.
struct WebDestination: Equatable {
    private let address: String

    init?(_ text: String) {
        guard let url = try? OpenTarget.linkURL(text), url.absoluteString == text,
              var parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let scheme = parts.scheme?.lowercased(), scheme == "https" || scheme == "http",
              let host = parts.percentEncodedHost else { return nil }
        parts.scheme = scheme
        parts.percentEncodedHost = host.lowercased()
        if parts.port == (scheme == "https" ? 443 : 80) { parts.port = nil }
        if parts.percentEncodedPath.isEmpty { parts.percentEncodedPath = "/" }
        guard let value = parts.string else { return nil }
        address = value
    }

    func matches(_ fields: AXNode.Attributes) -> Bool {
        guard ShortcutCheck.ready(fields) else { return false }
        let values = [fields[kAXDocumentAttribute], fields[kAXURLAttribute]].compactMap { $0 }
        return !values.isEmpty && values.allSatisfy { value in
            guard let text = value as? String ?? (value as? URL)?.absoluteString else { return false }
            return WebDestination(text) == self
        }
    }

    func matchesPage(_ fields: AXNode.Attributes) -> Bool {
        guard AXNode.readableKind(fields)?.role == "AXWebArea",
              AXNode.flag(fields["AXHidden"], default: false) == false,
              AXNode.flag(fields["AXLoaded"]) == true, AXNode.flag(fields["AXElementBusy"], default: false) == false,
              let url = fields[kAXURLAttribute] as? URL else { return false }
        return WebDestination(url.absoluteString) == self
    }
}

extension ShortcutCheck {
    static func ready(_ fields: AXNode.Attributes) -> Bool {
        FindBar.standardWindow(fields) && FindBar.permits(fields)
            && AXNode.flag(fields["AXElementBusy"], default: false) == false
    }

    init?(destination: String, app: ProcessIdentity) {
        let pane = SettingsPane(destination), web = WebDestination(destination)
        guard pane != nil || web != nil, AXPermission.trusted, CredentialWindows.readable(app.pid) else { return nil }
        let root = AXNode.application(pid: app.pid)
        guard root.limitShortcutWait() else { return nil }
        let keys = AXNode.roleKeys + FindBar.visibility + FindBar.windowKeys
        self.init(app: app) {
            guard !IsSecureEventInputEnabled() else { return false }
            guard let window = root.node(kAXFocusedWindowAttribute), window.limitShortcutWait(),
                  let state = window.read(keys), FindBar.standardWindow(state), FindBar.permits(state) else { return nil }
            if let pane {
                guard !IsSecureEventInputEnabled(), let fields = window.read(keys + ["AXElementBusy", kAXTitleAttribute]),
                      Self.ready(fields), let title = fields[kAXTitleAttribute] as? String, pane.matches(title) else { return nil }
                return root.node(kAXFocusedWindowAttribute) == window && !IsSecureEventInputEnabled()
            }
            guard let target = web, !IsSecureEventInputEnabled(),
                  let fields = window.read(keys + ["AXElementBusy", kAXDocumentAttribute, kAXURLAttribute]) else { return nil }
            if fields[kAXDocumentAttribute] != nil || fields[kAXURLAttribute] != nil {
                guard target.matches(fields) else { return nil }
            } else {
                func currentPage() -> AXNode? {
                    try? window.nativeChild("AXWebArea", stopped: IsSecureEventInputEnabled)
                }
                let pageKeys = AXNode.roleKeys + ["AXHidden", "AXLoaded", "AXElementBusy", kAXURLAttribute]
                guard let page = currentPage(), !IsSecureEventInputEnabled(), let info = page.read(pageKeys),
                      target.matchesPage(info), currentPage() == page, !IsSecureEventInputEnabled(),
                      let final = page.read(pageKeys), target.matchesPage(final) else { return nil }
            }
            return root.node(kAXFocusedWindowAttribute) == window && !IsSecureEventInputEnabled()
        }
    }
}
