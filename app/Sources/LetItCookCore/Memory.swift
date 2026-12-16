import Foundation

/// A small local memory of the user's recent tasks and stated preferences.
///
/// Stored only in `~/.letitcook/memory.json` (folder 0700, file 0600). It
/// leaves the Mac only inside the planner prompt sent to the model the user
/// chose (`memory.set`, PROTOCOL.md). Viewable and clearable in Settings.
public final class MemoryStore {
    public struct Entry: Codable, Equatable, Sendable, Identifiable {
        public var text: String
        public var at: Date
        public var scope: String?
        public var id: String { "\(scope ?? "")|\(at.timeIntervalSince1970)|\(text)" }
        public init(text: String, at: Date, scope: String? = nil) {
            self.scope = scope
            self.text = text
            self.at = at
        }
    }

    public struct Contents: Codable, Equatable, Sendable {
        public var version = 1
        public var tasks: [Entry] = []
        public var preferences: [Entry] = []
        public init() {}
        public var isEmpty: Bool { tasks.isEmpty && preferences.isEmpty }
    }

    /// Sent only to the authenticated local process. It ranks these on the
    /// actual transcript, before calling the selected planner.
    public struct Snapshot: Encodable, Sendable {
        public var preferences: [String]
        public var tasks: [String]
        public var isEmpty: Bool { preferences.isEmpty && tasks.isEmpty }
    }

    public static let maxTasks = 12
    public static let maxPreferences = 12
    public static let maxEntryChars = 200
    public static let maxContextChars = 1_500

    public let directory: URL
    public var url: URL { directory.appendingPathComponent("memory.json") }
    public private(set) var contents = Contents()

    public static var defaultDirectory: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".letitcook")
    }

    public init(directory: URL = MemoryStore.defaultDirectory) {
        self.directory = directory
        contents = load()
    }

    public func load() -> Contents {
        guard let d = PrivateRecords.read(url, limit: 65_536),
              var saved = try? JSONDecoder.memory.decode(Contents.self, from: d), saved.version == 1 else { return Contents() }
        saved.tasks = Array(saved.tasks.prefix(Self.maxTasks))
        saved.preferences = Array(saved.preferences.prefix(Self.maxPreferences))
        return saved
    }

    /// An explicit preference is stored once. A correction replaces only a
    /// known, single-valued preference in the same sharing scope.
    public func record(task: String, scope: String? = nil, at now: Date = Date()) {
        guard let t = Self.clean(task) else { return }
        let p = Self.statedPreference(in: t).flatMap(Self.clean)
        if let p {
            let slot = Self.slot(p)
            contents.preferences.removeAll {
                $0.scope == scope && ($0.text.caseInsensitiveCompare(p) == .orderedSame || slot != nil && Self.slot($0.text) == slot)
            }
            contents.preferences.insert(Entry(text: p, at: now, scope: scope), at: 0)
            contents.preferences = Array(contents.preferences.prefix(Self.maxPreferences))
        } else {
            contents.tasks.removeAll { $0.scope == scope && $0.text.caseInsensitiveCompare(t) == .orderedSame }
            contents.tasks.insert(Entry(text: t, at: now, scope: scope), at: 0)
            contents.tasks = Array(contents.tasks.prefix(Self.maxTasks))
        }
        try? save()
    }

    public func forget(_ entry: Entry) throws {
        contents.tasks.removeAll { $0 == entry }
        contents.preferences.removeAll { $0 == entry }
        try save()
    }

    static func slot(_ preference: String) -> String? {
        let t = preference.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: ".!。！"))
        if ["call me ", "my name is ", "叫我", "请叫我", "我的名字是"].contains(where: t.hasPrefix) { return "name" }
        if ["always reply in ", "always respond in ", "reply in ", "respond in "].contains(where: t.hasPrefix)
            || t.range(of: #"^(以后|请|总是|默认)?用.{1,12}(回答|回复)[。！.]?$"#, options: .regularExpression) != nil { return "language" }
        if ["i prefer dark mode", "i prefer light mode", "我喜欢深色模式", "我喜欢浅色模式"].contains(t) { return "appearance" }
        return nil
    }

    public func clear() throws {
        contents = Contents()
        if FileManager.default.fileExists(atPath: url.path) { try FileManager.default.removeItem(at: url) }
    }

    /// Write with 0600 in a 0700 folder; refuses a folder another user owns or can write.
    public func save() throws {
        try PrivateRecords.write(JSONEncoder.memory.encode(contents), to: url)
    }

    public func snapshot(scope: String? = nil, at now: Date = Date()) -> Snapshot {
        var remaining = Self.maxContextChars
        func take(_ entries: [Entry], days: Double) -> [String] {
            entries.compactMap { e in
                guard e.scope == scope, (0...days * 86400).contains(now.timeIntervalSince(e.at)),
                      let line = Self.clean(e.text), line.unicodeScalars.count <= remaining else { return nil }
                remaining -= line.unicodeScalars.count
                return line
            }
        }
        return Snapshot(preferences: take(contents.preferences, days: 365), tasks: take(contents.tasks, days: 7))
    }

    /// "Remember that I use Arc", "I prefer dark mode", "always reply in French".
    public static func statedPreference(in text: String) -> String? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let lower = t.lowercased()
        for p in ["remember that ", "remember: ", "remember ", "请记住", "记住"] where lower.hasPrefix(p) {
            let rest = t.dropFirst(p.count).trimmingCharacters(in: CharacterSet(charactersIn: " ，,：:"))
            return rest.isEmpty ? nil : rest
        }
        if slot(t) != nil || ["我喜欢", "我习惯", "我更喜欢", "我偏好", "我常用"].contains(where: t.hasPrefix) { return t }
        for p in ["i prefer ", "i always ", "i never ", "i like ", "i use ", "call me ", "always ", "never ", "my name is "]
        where lower.hasPrefix(p) {
            return t
        }
        return nil
    }

    /// Suppress the whole request before truncation. Removing just the key
    /// could leave a misleading preference, or the rest of a dictated secret.
    public static func isPrivate(_ text: String) -> Bool {
        let lower = text.precomposedStringWithCompatibilityMapping.lowercased()
        if ["password", "passcode", "api key", "api_key", "secret", "token", "bearer ", "verification code",
            "密码", "验证码", "口令", "密钥", "令牌", "银行卡", "身份证", "私钥", "助记词", "输入", "粘贴", "听写",
            "sk-proj-", "github_pat_", "ghp_"].contains(where: lower.contains) { return true }
        if lower.range(of: #"\b(type|paste|dictate|otp|pin)\b|(?<!\d)(?:\d[ -]?){13,19}(?!\d)"#, options: .regularExpression) != nil { return true }
        return lower.split(whereSeparator: \.isWhitespace).contains { looksSecret(String($0)) }
    }

    static func clean(_ text: String) -> String? {
        guard !isPrivate(text) else { return nil }
        let t = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard !t.isEmpty, !t.unicodeScalars.contains(where: { $0.properties.generalCategory == .control || $0.properties.isBidiControl }) else { return nil }
        return t.prefixScalars(maxEntryChars)
    }

    static func looksSecret(_ w: String) -> Bool {
        let core = w.trimmingCharacters(in: .punctuationCharacters)
        if core.hasPrefix("sk-") || core.hasPrefix("aiza") { return true }
        guard core.count >= 20, core.utf8.allSatisfy({ $0 < 128 }) else { return false }
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-_./+="))
        guard core.unicodeScalars.allSatisfy(allowed.contains) else { return false }
        return core.contains(where: \.isNumber) && core.contains(where: \.isLetter)
    }
}

public enum MemoryError: Error, Equatable { case folderNotPrivate, writeFailed }

/// Shared by personal memory and task history. Only accept regular, owner-only
/// files. Publish a private temporary file atomically, even on the first save.
package enum PrivateRecords {
    private static func mode(_ url: URL, type: FileAttributeType) -> Int? {
        guard let a = try? FileManager.default.attributesOfItem(atPath: url.path),
              a[.type] as? FileAttributeType == type, (a[.ownerAccountID] as? NSNumber)?.uint32Value == getuid()
        else { return nil }
        return (a[.posixPermissions] as? NSNumber)?.intValue
    }

    package static func read(_ file: URL, limit: Int) -> Data? {
        guard let dir = mode(file.deletingLastPathComponent(), type: .typeDirectory), dir & 0o022 == 0,
              let bits = mode(file, type: .typeRegular), bits & 0o077 == 0,
              let input = try? FileHandle(forReadingFrom: file) else { return nil }
        defer { try? input.close() }
        guard let data = try? input.read(upToCount: limit + 1), data.count <= limit else { return nil }
        return data
    }

    package static func write(_ data: Data, to file: URL) throws {
        let fm = FileManager.default
        let dir = file.deletingLastPathComponent()
        if !fm.fileExists(atPath: dir.path) {
            try fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        }
        guard let bits = mode(dir, type: .typeDirectory), bits & 0o022 == 0 else { throw MemoryError.folderNotPrivate }
        if bits & 0o077 != 0 { try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: dir.path) }
        let tmp = dir.appendingPathComponent("." + UUID().uuidString)
        defer { try? fm.removeItem(at: tmp) }
        guard fm.createFile(atPath: tmp.path, contents: data, attributes: [.posixPermissions: 0o600]),
              rename(tmp.path, file.path) == 0 else { throw MemoryError.writeFailed }
    }
}

/// Which task updates go into memory: only tasks the user started (typed,
/// spoken or re-activated), when they become active, with memory on and
/// outside the first-run dry run. A task the model added (`task add
/// "Always ..."`) never becomes a stored task or preference.
public enum MemoryPolicy {
    public static func remembers(_ t: TaskUpdated, memoryOn: Bool, firstRun: Bool) -> Bool {
        memoryOn && !firstRun && t.startedByUser && t.state == "active"
    }
}

extension JSONEncoder {
    static var memory: JSONEncoder {
        let e = JSONEncoder()
        e.dateEncodingStrategy = .iso8601
        e.outputFormatting = [.prettyPrinted, .sortedKeys]
        return e
    }
}

extension JSONDecoder {
    static var memory: JSONDecoder {
        let d = JSONDecoder()
        d.dateDecodingStrategy = .iso8601
        return d
    }
}
