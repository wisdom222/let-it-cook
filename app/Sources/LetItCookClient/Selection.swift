import AppKit
import Carbon
import LetItCookCore

/// A short-lived quotation. Never use the clipboard or synthesize a Copy.
public struct SelectedText: Sendable {
    public let text: String
    public let source: String
    let owner: ProcessIdentity
    let session: String

    static func readable(role: String, subrole: String?, protected: Bool) -> Bool {
        guard !protected, subrole != "AXSecureTextField" else { return false }
        switch role {
        case "AXTextArea", "AXStaticText", "AXWebArea": return true
        case "AXTextField", "AXSearchField": return subrole != nil
        default: return false
        }
    }

    static func valid(_ text: String) -> Bool {
        text.unicodeScalars.prefix(2001).count <= 2000 && !text.allSatisfy(\.isWhitespace)
    }
}

extension ClientSession {
    private func permitsSelection(from owner: ProcessIdentity) -> Bool {
        guard brainVerified, config.ownerToken != nil, config.captureEnabled, !config.capture.includeOwnWindows, onDesktop,
              framesHeld == nil, !busy, !stopped, AXPermission.trusted, !IsSecureEventInputEnabled(),
              ProcessIdentity.of(owner.pid) == owner else { return false }
        return config.captureMode == .screen && config.targetApp == nil
            || config.isPrivate && capturer?.bound == owner
    }

    /// Called only on the configured open shortcut, before our panel takes focus.
    public func selectedText() -> SelectedText? {
        if let pendingLookup, .now < pendingLookup.until { return nil }
        guard let sessionID, let app = Apps.frontmost, app.processIdentifier != getpid(),
              let owner = ProcessIdentity.of(app.processIdentifier), permitsSelection(from: owner) else { return nil }
        let root = AXNode.application(pid: owner.pid)
        guard AXUIElementSetMessagingTimeout(root.element, 0.05) == .success,
              let node = root.focused, node.pid == owner.pid,
              AXUIElementSetMessagingTimeout(node.element, 0.05) == .success,
              SelectedText.readable(role: node.role, subrole: node.string(kAXSubroleAttribute),
                                    protected: node.attr("AXProtectedContent") as? Bool == true),
              let text = node.attr(kAXSelectedTextAttribute) as? String, SelectedText.valid(text),
              Apps.frontmost?.processIdentifier == owner.pid, permitsSelection(from: owner) else { return nil }
        return SelectedText(text: text, source: app.localizedName ?? "Selection", owner: owner, session: sessionID)
    }

    /// Never let a stale quotation turn a read-only question into an action.
    public func askAbout(_ selection: SelectedText, question: String) -> Bool {
        guard selection.session == sessionID, SelectedText.valid(question), permitsSelection(from: selection.owner)
        else { return false }
        stopSpeaking()
        send(EventType.selectionAsk, ["text": question, "quote": selection.text])
        return true
    }
}
