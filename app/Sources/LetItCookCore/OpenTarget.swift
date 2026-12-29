import Foundation

/// Exact System Settings destinations. No scheme, extension ID or anchor comes from the wire.
public struct SettingsPane: Equatable, Sendable {
    public static let app = URL(fileURLWithPath: "/System/Applications/System Settings.app", isDirectory: true)
    public static let bundleID = "com.apple.systempreferences"

    private static let pages = [
        "Accessibility": ("Accessibility-Settings.extension", "辅助功能 輔助使用"),
        "Appearance": ("Appearance-Settings.extension", "外观 外觀"),
        "Bluetooth": ("BluetoothSettings", "蓝牙 藍牙"),
        "Displays": ("Displays-Settings.extension", "显示器 顯示器"),
        "Keyboard": ("Keyboard-Settings.extension", "键盘 鍵盤"),
        "Mouse": ("Mouse-Settings.extension", "鼠标 滑鼠"),
        "Notifications": ("Notifications-Settings.extension", "通知"),
        "Privacy & Security": ("settings.PrivacySecurity.extension", "隐私与安全性 隱私權與安全性 私隱與保安"),
        "Sound": ("Sound-Settings.extension", "声音 聲音"),
        "Trackpad": ("Trackpad-Settings.extension", "触控板 觸控式軌跡板 觸控板"),
        "Wallpaper": ("Wallpaper-Settings.extension", "墙纸 背景圖片"),
        "Wi-Fi": ("wifi-settings-extension", "Wi‑Fi"),
    ]

    public let url: URL
    private let titles: [String]
    public init?(_ target: String) {
        let suffix = " Settings"
        let name = String(target.dropLast(suffix.count))
        guard target.hasSuffix(suffix), let (extensionID, aliases) = Self.pages[name],
              let address = URL(string: "x-apple.systempreferences:com.apple." + extensionID) else { return nil }
        url = address
        titles = [name] + aliases.components(separatedBy: " ")
    }

    public func matches(_ title: String) -> Bool { titles.contains(title) }
}

/// An app, plain folder, System Settings page, web link or mail draft.
///
/// Pure: the file system is injected, so tests need no real apps. Paths
/// resolve only to existing plain folders (never a file, a package or a
/// program). A name can identify an app, a known folder or an explicitly
/// named directory under home. The client opens folders in Finder and apps with
/// NSWorkspace; nothing here launches anything.
public enum OpenTarget: Equatable, Sendable {
    case folder(path: String)
    case app(path: String)
    case link(url: URL, browser: URL?)
    case settings(SettingsPane)

    public enum LinkError: String, Error {
        case scheme = "open_scheme_refused"
        case invalid = "open_invalid_url"
    }

    /// A refused scheme never falls through to an application lookup.
    public static func linkURL(_ name: String) throws -> URL? {
        let text = name.trimmingCharacters(in: .whitespaces)
        guard text.range(of: #"^[a-zA-Z][a-zA-Z0-9+.-]*:"#, options: .regularExpression) != nil else { return nil }
        let scheme = text.prefix { $0 != ":" }.lowercased()
        guard ["http", "https", "mailto"].contains(scheme) else { throw LinkError.scheme }
        guard text.count <= 200, !text.contains("\\"),
              let decoded = text.removingPercentEncoding,
              decoded.rangeOfCharacter(from: .controlCharacters) == nil,
              let url = URL(string: text, encodingInvalidCharacters: false),
              let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.user == nil, parts.password == nil else { throw LinkError.invalid }
        if scheme == "mailto" {
            guard parts.host == nil, parts.fragment == nil,
                  parts.percentEncodedPath.range(of: #"^[^@/:,;?&%]+@[\w.-]+$"#, options: .regularExpression) != nil,
                  (parts.queryItems ?? []).allSatisfy({ ["subject", "body"].contains($0.name.lowercased()) && $0.value != nil })
            else { throw LinkError.invalid }
        } else {
            // Foundation also reports nil for an empty or overflowing port.
            guard let host = parts.percentEncodedHost, !host.isEmpty, !host.contains("%"),
                  let raw = parts.string, let end = parts.rangeOfHost?.upperBound,
                  parts.port.map({ (1...65535).contains($0) }) ?? !raw[end...].hasPrefix(":") else { throw LinkError.invalid }
        }
        return url
    }

    /// Spoken folder names -> path under the home folder ("" = home itself),
    /// or an absolute path.
    public static let folders: [String: String] = [
        "home": "", "home folder": "", "desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
        "pictures": "Pictures", "music": "Music", "movies": "Movies", "public": "Public",
        "applications": "/Applications",
    ]

    public static func appDirectories(home: String) -> [String] {
        ["/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
         home + "/Applications"]
    }

    /// - Parameters:
    ///   - isFolder: true when `path` is an existing plain folder (not a package).
    ///   - list: the entry names of a directory.
    ///   - fallback: running and localized names, only after a filename miss.
    public static func resolve(_ name: String, home: String, isFolder: (String) -> Bool,
                               list: (String) -> [String], directories: [String]? = nil,
                               fallback: (String, [String]) -> OpenTarget? = { _, _ in nil }) -> OpenTarget? {
        let n = name.trimmingCharacters(in: .whitespaces)
        guard !n.isEmpty, n.rangeOfCharacter(from: .controlCharacters) == nil else { return nil }
        if n.hasPrefix("/") || n == "~" || n.hasPrefix("~/") {
            let raw = n.hasPrefix("~") ? home + n.dropFirst() : n
            let path = (raw as NSString).standardizingPath
            return isFolder(path) ? .folder(path: path) : nil
        }
        guard !n.contains("/"), !n.hasPrefix("~") else { return nil }
        let low = n.lowercased()
        let qualifier = [" folder", " app", " application"].first(where: low.hasSuffix)
        let query = String(n.dropLast(qualifier?.count ?? 0)).trimmingCharacters(in: .whitespaces)
        let bare = query.lowercased()
        guard !bare.isEmpty else { return nil }
        // Music is normally the player. Home and Downloads normally mean folders.
        if qualifier == " folder" || (qualifier == nil && bare != "music" && folders[bare] != nil) {
            guard !bare.hasPrefix("."), !bare.hasSuffix(".app"), !bare.contains(":") else { return nil }
            let sub = folders[bare] ?? query
            let path = sub.hasPrefix("/") ? sub : sub.isEmpty ? home : home + "/" + sub
            return isFolder(path) ? .folder(path: path) : nil
        }
        let paths = (directories ?? appDirectories(home: home)).flatMap { dir in
            list(dir).compactMap { $0.lowercased().hasSuffix(".app") ? dir + "/" + $0 : nil }
        }
        let suffix = "/" + (bare.hasSuffix(".app") ? bare : bare + ".app")
        let hits = paths.filter { $0.lowercased().hasSuffix(suffix) }
        if hits.isEmpty { return fallback(query, paths) }
        return hits.count == 1 ? .app(path: hits[0]) : nil
    }
}
