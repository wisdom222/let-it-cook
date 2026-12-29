import AppKit
import Carbon
import LetItCookCore

/// Local snapshot from the existing focus walk. Never send an address or read the file.
struct DocumentWindow: Equatable {
    let window: AXNode
    let file: String?

    static func file(_ value: AnyObject?) -> String? {
        guard let raw = value as? String, raw.hasPrefix("file:///"), !raw.hasPrefix("file:////"),
              let url = URL(string: raw, encodingInvalidCharacters: false), !url.hasDirectoryPath,
              url.query == nil, url.fragment == nil, !raw.lowercased().contains("%2f"),
              let path = raw.removingPercentEncoding, path.rangeOfCharacter(from: .controlCharacters) == nil,
              !path.split(separator: "/").contains(where: { $0 == "." || $0 == ".." }) else { return nil }
        return raw
    }

    private static let buttonKeys = AXNode.roleKeys + FindBar.visibility + [kAXWindowAttribute, kAXEnabledAttribute, kAXEditedAttribute]
    static func edited(_ fields: AXNode.Attributes) -> Bool? {
        guard FindBar.permits(fields), fields[kAXRoleAttribute] as? String == kAXButtonRole,
              fields[kAXSubroleAttribute] as? String == kAXCloseButtonSubrole,
              AXNode.flag(fields[kAXEnabledAttribute]) == true else { return nil }
        return AXNode.flag(fields[kAXEditedAttribute])
    }

    /// Recheck the live window even if the next focus notification is still queued.
    func focusedEditor(_ root: AXNode, until: DispatchTime) -> AXNode? {
        guard let file, !IsSecureEventInputEnabled(), let (active, focus) = root.focusedControl, active == window,
              FindBar.contains(focus, in: window, requireFind: false, stopped: { .now() >= until }),
              window.attr(kAXDocumentAttribute) as? String == file, .now() < until else { return nil }
        return focus
    }

    func current(in pid: pid_t?) -> Bool {
        guard let pid, pid == window.pid else { return false }
        let root = AXNode.application(pid: pid)
        return root.limitShortcutWait() && window.limitShortcutWait()
            && focusedEditor(root, until: .now() + .milliseconds(100)) != nil
    }

    /// AXEdited belongs to the window's accessibility close button, not the window.
    func saveCheck(json: WireCommand.JSONEdit? = nil) -> ShortcutCheck? {
        let pid = window.pid
        guard let file, json?.matches(file: file) != false, let app = ProcessIdentity.of(pid),
              let owner = NSRunningApplication(processIdentifier: pid) else { return nil }
        let root = AXNode.application(pid: pid)
        let keys = AXNode.roleKeys + FindBar.visibility + FindBar.windowKeys + [kAXDocumentAttribute, kAXCloseButtonAttribute]
        guard root.limitShortcutWait(), window.limitShortcutWait() else { return nil }
        var editor: AXNode?
        return Self.saveCheck(app: app) {
            let until = DispatchTime.now() + .milliseconds(100)
            guard owner.isActive, !owner.isHidden, !IsSecureEventInputEnabled(),
                  let fields = window.read(keys), FindBar.permits(fields), FindBar.standardWindow(fields),
                  fields[kAXDocumentAttribute] as? String == file,
                  let close = try? window.link(fields[kAXCloseButtonAttribute]), close.limitShortcutWait(),
                  let button = close.read(Self.buttonKeys), (try? close.link(button[kAXWindowAttribute])) == window,
                  let dirty = Self.edited(button), let focus = focusedEditor(root, until: until) else { return nil }
            if let json {
                guard editor == nil || editor == focus, focus.isSettable(kAXValueAttribute), json.matches(focus.read),
                      .now() < until, window.attr(kAXDocumentAttribute) as? String == file,
                      root.matchesFocus(focus) == true, !IsSecureEventInputEnabled(), .now() < until else { return nil }
                editor = focus
            }
            return (close, dirty)
        }
    }

    static func saveCheck(app: ProcessIdentity, read: @escaping () -> (AXNode, Bool)?) -> ShortcutCheck? {
        guard let (button, dirty) = read(), dirty else { return nil }
        var clean = false
        return ShortcutCheck(app: app) {
            guard let (current, edited) = read(), current == button else { return false }
            if clean { return !edited }  // require a second matching read on a later poll
            clean = !edited
            return nil
        }
    }
}

extension WireCommand.JSONEdit {
    func matches(file address: String?) -> Bool {
        guard let address, let name = URL(string: address)?.lastPathComponent else { return false }
        return file.lowercased().hasSuffix(".json") && name.utf8.elementsEqual(file.utf8)
    }

    /// Read only a small, focused editor after checking its role and length. No disk access.
    func matches(_ read: ([String]) -> AXNode.Attributes?) -> Bool {
        let keys = AXNode.roleKeys + FindBar.visibility + [kAXFocusedAttribute, kAXEnabledAttribute, kAXNumberOfCharactersAttribute]
        func length(_ data: AXNode.Attributes) -> Int? {
            guard FindBar.permits(data), data[kAXRoleAttribute] as? String == kAXTextAreaRole,
                  AXNode.flag(data[kAXFocusedAttribute]) == true, AXNode.flag(data[kAXEnabledAttribute], default: true) == true
            else { return nil }
            return data[kAXNumberOfCharactersAttribute] as? Int
        }
        guard let first = read(keys), let size = length(first), (2...16384).contains(size),
              let second = read(keys + [kAXValueAttribute]), length(second) == size,
              let text = second[kAXValueAttribute] as? NSString, text.length == size else { return false }
        return matches(text: text as String)
    }

    func matches(text: String) -> Bool {
        // Foundation coalesces duplicate keys and accepts trailing commas. Count actual
        // top-level properties before decoding, ignoring punctuation in strings.
        var depth = 0, properties = 0, quoted = false, escaped = false, comma = false
        for c in text.unicodeScalars {
            if quoted {
                if escaped { escaped = false }
                else if c == "\\" { escaped = true }
                else if c == "\"" { quoted = false }
                continue
            }
            if c.properties.isWhitespace { continue }
            switch c {
            case "\"": quoted = true
            case "{", "[":
                depth += 1
                if depth > 64 { return false }
            case "}", "]":
                if comma { return false }
                depth -= 1
            case ":" where depth == 1: properties += 1
            default: break
            }
            comma = c == ","
        }
        guard let object = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any],
              object.count == properties, let number = object[key] as? NSNumber,
              object.keys.contains(where: { $0.utf8.elementsEqual(key.utf8) }) else { return false }
        if CFGetTypeID(number) == CFBooleanGetTypeID() { return value == (number.boolValue ? "true" : "false") }
        return !CFNumberIsFloatType(number) && number.stringValue == value
    }
}

/// Resolve a native document command without typing a shortcut.
enum DocumentMenu: String {
    case find, save

    var command: Command { .press(keys: ["cmd", self == .save ? "s" : "f"]) }
    static let apps = ["/System/Applications/TextEdit.app", "/System/Applications/Preview.app",
                       "/System/Applications/Notes.app"]
    private var section: [String] { self == .save ? ["File", "文件", "檔案", "Archivo"] : ["Edit", "编辑", "編輯", "Edición"] }
    private var titles: [String] { self == .save ? ["Save", "保存", "儲存", "Guardar"] : ["Find…", "查找…", "尋找⋯", "Buscar…"] }
    static let labels = [kAXRoleAttribute, kAXTitleAttribute, kAXEnabledAttribute, kAXSelectedAttribute]
    static let attributes = labels + [kAXMenuItemCmdCharAttribute, kAXMenuItemCmdModifiersAttribute]

    func accepts(_ fields: AXNode.Attributes) -> Bool {
        guard let title = fields[kAXTitleAttribute] as? String, titles.contains(title),
              let mods = fields[kAXMenuItemCmdModifiersAttribute], CFGetTypeID(mods) == CFNumberGetTypeID() else { return false }
        return fields[kAXRoleAttribute] as? String == kAXMenuItemRole
            && AXNode.flag(fields[kAXEnabledAttribute]) == true
            && AXNode.flag(fields[kAXSelectedAttribute], default: false) == false
            && fields[kAXMenuItemCmdCharAttribute] as? String == (self == .save ? "S" : "F")
            && mods as? Int == 0  // Command alone
    }

    func item(in root: AXNode, stopped: () -> Bool) -> AXNode? {
        func unique(_ parent: AXNode, names: [String], role: String) -> AXNode? {
            guard !stopped() else { return nil }
            var match: AXNode?
            let children = parent.children
            guard children.count <= 128 else { return nil }
            for node in children {
                guard !stopped(), node.limitShortcutWait(), let fields = node.read(Self.labels),
                      AXNode.flag(fields[kAXSelectedAttribute], default: false) == false else { return nil }
                guard let name = fields[kAXTitleAttribute] as? String, names.contains(name) else { continue }
                guard match == nil, fields[kAXRoleAttribute] as? String == role,
                      AXNode.flag(fields[kAXEnabledAttribute]) == true else { return nil }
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
              let top = submenu(bar, section, kAXMenuBarItemRole),
              let group = self == .find ? submenu(top, ["Find", "查找", "尋找", "Buscar"], kAXMenuItemRole) : top,
              let item = unique(group, names: titles, role: kAXMenuItemRole), !stopped(),
              let fields = item.read(Self.attributes), accepts(fields), item.actions.contains(kAXPressAction) else { return nil }
        return item
    }
}

extension Executor {
    func pressMenu(_ menu: DocumentMenu, in window: AXNode) -> ExecOutcome {
        let pid = window.pid
        guard pid > 0, pid != ownPID, !interrupted, frontmostPID() == pid else { return .staleTarget }
        let root = AXNode.application(pid: pid)
        let deadline = DispatchTime.now() + .milliseconds(240)
        func stopped() -> Bool { .now() >= deadline || interrupted }
        func current() -> Bool {
            guard !stopped(), !IsSecureEventInputEnabled(), let (active, focus) = root.focusedControl, active == window,
                  FindBar.contains(focus, in: window, requireFind: false, stopped: stopped) else { return false }
            return !stopped() && frontmostPID() == pid
        }
        guard root.limitShortcutWait(), current() else { return .staleTarget }
        guard let item = menu.item(in: root, stopped: stopped), !stopped() else {
            if stopped() { return .staleTarget }
            return .refused("no_\(menu.rawValue)_menu")
        }
        guard beforeShortcut?(pid) == true else { return .refused(menu == .save ? "no_save_menu" : "stale_target") }
        guard (menu == .save || current()), !stopped(), let fields = item.read(DocumentMenu.attributes),
              menu.accepts(fields), !stopped(), frontmostPID() == pid else { return .staleTarget }
        return axAction(item.perform(kAXPressAction))
    }
}
