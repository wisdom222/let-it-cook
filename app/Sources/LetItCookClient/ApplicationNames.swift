import Foundation
import LetItCookCore

/// Exact names published by the application, including those for locales
/// other than the current user's. No substring or frontmost-app fallback.
enum ApplicationNames {
    private static let keys = ["CFBundleDisplayName", "CFBundleName"]

    /// Read small translation tables once per lookup. Only Bundle can confirm
    /// a match. An unknown layout or oversized resource uses Bundle directly.
    private static func translations(_ file: String) -> NSDictionary? {
        var info = stat()
        guard lstat(file, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_size <= 1_048_576,
              let data = FileManager.default.contents(atPath: file) else { return nil }
        return (try? PropertyListSerialization.propertyList(from: data, format: nil)) as? NSDictionary
    }

    private static func localized(_ bundle: Bundle, matching equal: (String?) -> Bool) -> Bool {
        let root = bundle.resourcePath
        var table: NSDictionary?
        if #available(macOS 15.4, *) { table = root.flatMap { translations($0 + "/InfoPlist.loctable") } }
        for tag in bundle.localizations where !tag.contains("/") && !tag.contains("\0") {
            let row = tag == "Base" ? nil : table?[tag] as? NSDictionary
            // One locale can publish the two names in different files.
            let strings = keys.allSatisfy { row?[$0] != nil } ? nil : root.flatMap {
                translations($0 + "/\(tag).lproj/InfoPlist.strings")
            }
            for key in keys {
                if let name = row?[key] ?? strings?[key], !equal(name as? String) { continue }
                let value: String?
                if #available(macOS 15.4, *), tag != "Base" {
                    value = bundle.localizedString(forKey: key, value: nil, table: "InfoPlist",
                                                   localizations: [Locale.Language(identifier: tag)])
                } else {
                    value = bundle.url(forResource: tag, withExtension: "lproj")
                        .flatMap { Bundle(url: $0) }?.localizedString(forKey: key, value: nil, table: "InfoPlist")
                }
                if value != key, equal(value) { return true }
            }
        }
        return false
    }

    static func plainFolder(_ path: String) -> Bool {
        let url = URL(fileURLWithPath: path, isDirectory: true)
        let info = try? url.resourceValues(forKeys: [.isDirectoryKey, .isPackageKey, .isSymbolicLinkKey])
        return info?.isDirectory == true && info?.isPackage == false && info?.isSymbolicLink == false
    }

    /// Read each directory once. Only load translations after all identities miss.
    static func installed(_ name: String, directories: [String]? = nil,
                          running: (String) -> URL? = { _ in nil }) -> OpenTarget? {
        let fm = FileManager.default
        return OpenTarget.resolve(name, home: fm.homeDirectoryForCurrentUser.path, isFolder: plainFolder,
                                  list: { (try? fm.contentsOfDirectory(atPath: $0)) ?? [] }, directories: directories) { query, paths in
            func equal(_ candidate: String?) -> Bool { candidate?.caseInsensitiveCompare(query) == .orderedSame }
            let bundles = paths.compactMap { Bundle(url: URL(fileURLWithPath: $0, isDirectory: true)) }
            var hits = bundles.filter { bundle in
                equal(bundle.bundleIdentifier) || keys.contains { equal(bundle.infoDictionary?[$0] as? String) }
            }
            if hits.isEmpty { hits = bundles.filter { localized($0, matching: equal) } }
            if hits.isEmpty { return running(query).map { .app(path: $0.path) } }
            return hits.count == 1 ? .app(path: hits[0].bundlePath) : nil
        }
    }
}
