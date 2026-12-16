import Foundation

/// A small local memory of the user's recent tasks and stated preferences.
///
/// Stored only in `~/.letitcook/memory.json` (folder 0700, file 0600). It
/// leaves the Mac only inside the planner prompt sent to the model the user
/// chose (`memory.set`, protocol/README.md). Viewable and clearable in Settings.
public final class MemoryStore {
    public struct Entry: Codable, Equatable, Sendable, Identifiable {
        public var text: String
        public var at: Date
        public var scope: String?
        public var id: String { "\(scope ?? "")|\(at.timeIntervalSince1970)|\(text)" }
        public init(text: String, at: Date, scope: String? = nil) {
            self.scope = scope
            self.text = text
            // Match the whole-second ISO dates in the file when comparing a reloaded row.
            self.at = Date(timeIntervalSince1970: at.timeIntervalSince1970.rounded(.down))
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
        public var expires: [Int]  // Unix seconds, preferences then tasks, local service only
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
    public func record(task: String, scope: String? = nil, at now: Date = Date()) throws {
        guard let t = Self.clean(task) else { return }
        var next = contents
        let p = Self.statedPreference(in: t).flatMap(Self.clean)
        if let p {
            let slot = Self.slot(p)
            next.preferences.removeAll {
                $0.scope == scope && ($0.text.caseInsensitiveCompare(p) == .orderedSame || slot != nil && Self.slot($0.text) == slot)
            }
            next.preferences.insert(Entry(text: p, at: now, scope: scope), at: 0)
            next.preferences = Array(next.preferences.prefix(Self.maxPreferences))
        } else {
            next.tasks.removeAll { $0.scope == scope && $0.text.caseInsensitiveCompare(t) == .orderedSame }
            next.tasks.insert(Entry(text: t, at: now, scope: scope), at: 0)
            next.tasks = Array(next.tasks.prefix(Self.maxTasks))
        }
        try save(next)
    }

    public func forget(_ entry: Entry) throws {
        var next = contents
        next.tasks.removeAll { $0 == entry }
        next.preferences.removeAll { $0 == entry }
        try save(next)
    }

    // Keep the same vocabulary as server/recall.py. "Reply in Slack" is a task.
    private static let replyLanguage =
        #"^(always )?(reply|respond|answer) in (english|spanish|french|german|portuguese|arabic|hindi|japanese|korean|"#
        + #"russian|italian|dutch|polish|turkish|ukrainian|mandarin|cantonese|((simplified|traditional) )?chinese)$"#
        + #"|^(以后|以後|请|請|总是|總是|默认|預設)?用((简体|簡體|繁体|繁體)?中文|普通[话話]|[粤粵][语語]|廣東話|广东话|"#
        + #"[英法德日中俄韩韓][语語文]|西班牙[语語文]|葡萄牙[语語文])(回答|回复|回覆)$"#

    static func slot(_ preference: String) -> String? {
        let t = preference.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: ".!。！"))
        if t.range(of: #"^(my name is |call me (?!later\b|back\b|tomorrow\b|tonight\b|when\b|at\b|on\b|in\b|after\b|now\b|if\b)|[请請]?叫我|我的名字是).+"#, options: .regularExpression) != nil {
            return "name"
        }
        if t.range(of: replyLanguage, options: .regularExpression) != nil { return "language" }
        if ["i prefer dark mode", "i prefer light mode"].contains(t)
            || t.range(of: #"^我更?喜[欢歡][深浅淺]色模式$"#, options: .regularExpression) != nil { return "appearance" }
        return nil
    }

    public func clear() throws {
        try PrivateRecords.remove(url)
        contents = Contents()
    }

    // The UI and the next snapshot must agree with the last successful write.
    func save(_ next: Contents) throws {
        try PrivateRecords.write(JSONEncoder.memory.encode(next), to: url)
        contents = next
    }

    public func snapshot(scope: String? = nil, at now: Date = Date()) -> Snapshot {
        var remaining = Self.maxContextChars
        var expires = [Int]()
        func take(_ entries: [Entry], days: Double) -> [String] {
            entries.compactMap { e in
                let end = e.at.addingTimeInterval(days * 86400)
                guard e.scope == scope, e.at <= now && now < end, let line = Self.clean(e.text),
                      line.unicodeScalars.count <= remaining else { return nil }
                remaining -= line.unicodeScalars.count
                expires.append(Int(end.timeIntervalSince1970))
                return line
            }
        }
        let preferences = take(contents.preferences, days: 365)
        let tasks = take(contents.tasks, days: 7)
        return Snapshot(preferences: preferences, tasks: tasks, expires: expires)
    }

    /// "Remember that I use Arc", "I prefer dark mode", "always reply in French".
    public static func statedPreference(in text: String) -> String? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let lower = t.lowercased()
        if lower.hasPrefix("remember to ") { return nil }
        for p in ["remember that ", "remember: ", "remember ", "请记住", "记住", "請記住", "記住"] where lower.hasPrefix(p) {
            let rest = t.dropFirst(p.count).trimmingCharacters(in: CharacterSet(charactersIn: " ，,：:"))
            return rest.isEmpty ? nil : rest
        }
        let prefixes = ["我喜欢", "我習慣", "我习惯", "我更喜欢", "我更喜歡", "我喜歡", "我偏好", "我常用",
                        "i prefer ", "i always ", "i never ", "i like ", "i use ", "always ", "never "]
        return prefixes.contains(where: lower.hasPrefix) || slot(t) != nil ? t : nil
    }

    /// Suppress the whole request before truncation. Removing just the key
    /// could leave a misleading preference, or the rest of a dictated secret.
    public static func isPrivate(_ text: String) -> Bool {
        let lower = text.precomposedStringWithCompatibilityMapping.lowercased()
        if ["password", "passcode", "passphrase", "api key", "api-key", "api_key", "apikey", "secret", "token", "bearer ", "verification code",
            "密码", "验证码", "口令", "密钥", "令牌", "银行卡", "身份证", "私钥", "助记词", "输入", "粘贴", "听写",
            "密碼", "驗證碼", "金鑰", "密鑰", "權杖", "銀行卡", "身分證", "私鑰", "助記詞", "輸入", "貼上", "聽寫",
            "do not remember", "don't remember", "don’t remember", "never remember", "不要记住", "不要記住", "别记住", "別記住",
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

    static func remove(_ file: URL) throws {
        let dir = file.deletingLastPathComponent()
        guard let bits = mode(dir, type: .typeDirectory), bits & 0o022 == 0 else {
            if access(dir.path, F_OK) != 0 && errno == ENOENT { return }
            throw MemoryError.folderNotPrivate
        }
        // Never recurse if a directory has appeared at the file's path.
        guard unlink(file.path) == 0 || errno == ENOENT else { throw MemoryError.writeFailed }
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
