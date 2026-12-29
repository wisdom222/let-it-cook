import AppKit
import Carbon
import LetItCookCore

/// A short-lived quotation. Never use the clipboard or synthesize a Copy.
public struct SelectedText: Sendable {
    public package(set) var text: String
    public let source: String
    let owner: ProcessIdentity
    let session: String
    package let omitted: Bool

    init(text: String, source: String, owner: ProcessIdentity, session: String) {
        // Allow trimming locally. Never turn an oversized selection into an ordinary command box.
        omitted = text.utf8.count > 64 * 1024
        self.text = omitted ? "" : text
        self.source = source
        self.owner = owner
        self.session = session
    }

    static func read(_ read: ([String]) -> AXNode.Attributes?) -> String? {
        let fields = AXNode.content(read, keys: [kAXSelectedTextAttribute]) { role, subrole in
            switch role {
            case "AXTextArea", "AXStaticText", "AXWebArea": return true
            case "AXTextField", "AXSearchField": return subrole != nil
            default: return false
            }
        }
        return fields?[kAXSelectedTextAttribute] as? String
    }

    package static func valid(_ text: String) -> Bool {
        text.unicodeScalars.prefix(2001).count <= 2000 && !text.allSatisfy(\.isWhitespace)
    }

    func payload(question: String, session: String?) -> [String: String]? {
        guard self.session == session, !omitted, Self.valid(text), Self.valid(question) else { return nil }
        return ["text": question, "quote": text]
    }
}

extension ClientSession {
    private func permitsSelection(from owner: ProcessIdentity) -> Bool {
        guard brainVerified, config.ownerToken?.isEmpty == false, config.captureEnabled, !config.capture.includeOwnWindows,
              live == nil, liveRequest == nil, onDesktop,
              framesHeld == nil, !busy, !stopped, AXPermission.trusted, !IsSecureEventInputEnabled(),
              ProcessIdentity.of(owner.pid) == owner, CredentialWindows.readable(owner.pid) else { return false }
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
              let text = SelectedText.read(node.read), !text.isEmpty, root.matchesFocus(node) == true,
              Apps.frontmost?.processIdentifier == owner.pid, permitsSelection(from: owner) else { return nil }
        return SelectedText(text: text, source: app.localizedName ?? "Selection", owner: owner, session: sessionID)
    }

    /// Never let a stale quotation turn a read-only question into an action.
    public func askAbout(_ selection: SelectedText, question: String) -> Bool {
        guard let payload = selection.payload(question: question, session: sessionID),
              permitsSelection(from: selection.owner) else { return false }
        stopSpeaking()
        send(EventType.selectionAsk, payload)
        return true
    }
}
