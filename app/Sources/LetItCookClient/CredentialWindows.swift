import AppKit

/// A password manager can show secrets in ordinary labels and popovers.
package struct CredentialWindows {
    private static let ids: Set<String> = [
        "com.apple.passwords", "com.apple.passwords-settings.extension", "com.apple.securityagent", "com.apple.keychainaccess",
        "com.1password.1password", "com.agilebits.onepassword7", "com.agilebits.onepassword-osx",
        "com.bitwarden.desktop", "org.keepassxc.keepassxc", "com.dashlane.dashlane", "com.dashlane.dashlanephonefinal",
        "com.lastpass.lastpass", "me.proton.pass.electron", "ch.protonmail.pass", "com.keepassium.mac", "com.keepassium.ios",
        "com.markmcguill.strongbox.mac", "com.markmcguill.strongbox", "com.hicknhacksoftware.macpass"
    ]
    private static let names = ["1password", "bitwarden", "keepass", "dashlane", "lastpass", "protonpass",
                                "keychainaccess", "strongbox", "macpass"]
    private static let settings = "com.apple.systempreferences"
    private static let passwords = ["passwords", "密码", "密碼"]

    private static func normalized(_ name: String) -> String { name.lowercased().filter { $0.isLetter || $0.isNumber } }

    // Only System Settings uses these window titles. Read its shipped translations once.
    private static let panes = paneTitles(in: "/System/Cryptexes/App/System/Library/CoreServices/PasswordsSettingsExtension.appex/Contents/Resources")

    static func paneTitles(in root: String) -> Set<String> {
        var titles = Set(passwords + ["autofillpasswords", "自动填充与密码", "自動填寫與密碼"])
        let files = (try? FileManager.default.contentsOfDirectory(atPath: root)) ?? []
        for tag in files where tag.hasSuffix(".lproj") {
            let strings = ApplicationNames.translations("\(root)/\(tag)/InfoPlist.strings")
            for key in ["CFBundleDisplayName", "AutoFill & Passwords"] {
                if let name = strings?[key] as? String { titles.insert(normalized(name)) }
            }
        }
        titles.remove("")
        return titles
    }

    static func protected(_ id: String?, _ name: String?) -> Bool {
        if let id, ids.contains(id.lowercased()) { return true }
        guard let name else { return false }
        let key = normalized(name)
        return passwords.contains(key) || key == "钥匙串访问" || key == "鑰匙圈存取" || names.contains(where: key.hasPrefix)
    }

    /// Check panels too. A window above a vault may be transparent or absent from capture.
    static func rects(_ rows: NSArray?, only: pid_t? = nil, bundle: (pid_t) -> String?) -> [CGRect]? {
        guard let rows else { return nil }
        var owners = [pid_t: (name: String?, hidden: Bool, settings: Bool)](), out = [CGRect]()
        for case let row as NSDictionary in rows {
            if row[kCGWindowIsOnscreen] as? Bool == false { continue }
            guard let pid = row[kCGWindowOwnerPID] as? pid_t else { return nil }
            if let only, only != pid { continue }
            let name = row[kCGWindowOwnerName] as? String
            if owners[pid] == nil || owners[pid]?.name != name {
                let id = bundle(pid)
                owners[pid] = (name, protected(id, name), id?.lowercased() == settings)
            }
            guard let app = owners[pid], app.hidden
                    || (app.settings && panes.contains(normalized(row[kCGWindowName] as? String ?? ""))) else { continue }
            guard let rect = AppWindow.rect(row) else { return nil }
            out.append(rect)
        }
        return out
    }

    static func visible(only pid: pid_t? = nil) -> [CGRect]? {
        let rows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
        return rects(rows as NSArray?, only: pid) { NSRunningApplication(processIdentifier: $0)?.bundleIdentifier }
    }

    package static func hidden(_ app: NSRunningApplication) -> Bool {
        protected(app.bundleIdentifier, app.localizedName)
            || (app.bundleIdentifier?.lowercased() == settings && visible(only: app.processIdentifier)?.isEmpty != true)
    }

    static func readable(_ pid: pid_t) -> Bool {
        guard pid > 0, let app = NSRunningApplication(processIdentifier: pid) else { return false }
        return !hidden(app)
    }

    // The pixels can precede a move or close. Keep only bounds across consecutive reads.
    private var previous = [CGRect]()
    mutating func mask(_ scope: SecureFieldMask.Scope, _ verdict: SecureFieldMask.Verdict,
                       windows: () -> [CGRect]? = { visible() }) -> SecureFieldMask.Verdict {
        guard case .mask(let fields) = verdict else { return verdict }
        if case .app(let pid) = scope {
            return Self.readable(pid) ? verdict : .hold(.credentials)
        }
        guard let current = windows() else { return .hold(.credentials) }
        defer { previous = current }
        if current == previous { return current.isEmpty ? verdict : .mask(fields + current) }
        return .mask(fields + previous + current)
    }
}
