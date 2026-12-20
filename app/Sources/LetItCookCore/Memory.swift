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
        public func expires(preference: Bool) -> Date { at.addingTimeInterval((preference ? 365 : 7) * 86400) }

        func current(in scope: String?, at now: Date, preference: Bool) -> Bool {
            self.scope == scope && !(now < at) && now < expires(preference: preference)
        }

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
        // Only canonical, validated text enters the store, including after a
        // restart with a file written by an older version.
        func valid(_ e: Entry) -> Bool { Self.clean(e.text) == e.text }
        saved.tasks = saved.tasks.prefix(Self.maxTasks).filter(valid)
        // Newer spellings can make two legacy entries refer to one preference.
        var seen = [String?: Set<MemoryTopic>]()
        saved.preferences = saved.preferences.prefix(Self.maxPreferences).filter { entry in
            guard valid(entry) else { return false }
            guard let slot = Self.slot(entry.text) else { return true }
            return seen[entry.scope, default: []].insert(slot).inserted
        }
        return saved
    }

    /// An explicit preference is stored once. A correction replaces only a
    /// known, single-valued preference in the same sharing scope.
    public func record(task: String, scope: String? = nil, at now: Date = Date(), allowName: Bool = true) throws {
        guard let t = Self.clean(task) else { return }
        if let preference = Self.statedPreference(in: t) {
            guard task.unicodeScalars.count <= Self.maxEntryChars, allowName || Self.slot(preference) != .name else { return }
            return try addPreference(preference, scope: scope, at: now)
        }
        var next = contents
        next.tasks.removeAll { $0.scope == scope && $0.text.caseInsensitiveCompare(t) == .orderedSame }
        next.tasks.insert(Entry(text: t, at: now, scope: scope), at: 0)
        next.tasks = Array(next.tasks.prefix(Self.maxTasks))
        try save(next)
    }

    /// Direct edits never start a task, require a connection or silently truncate.
    public func addPreference(_ text: String, scope: String? = nil, at now: Date = Date()) throws {
        guard text.unicodeScalars.count <= Self.maxEntryChars, let p = Self.clean(text) else {
            throw MemoryError.invalidPreference
        }
        let slot = Self.slot(p)
        var next = contents
        next.preferences.removeAll {
            $0.scope == scope && ($0.text.caseInsensitiveCompare(p) == .orderedSame || slot != nil && Self.slot($0.text) == slot)
        }
        next.preferences.insert(Entry(text: p, at: now, scope: scope), at: 0)
        next.preferences = Array(next.preferences.prefix(Self.maxPreferences))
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
        #"^((please )?(always )?(reply|respond|answer)|i prefer (replies|answers|responses)) in "#
        + #"(english|spanish|french|german|portuguese|arabic|hindi|japanese|korean|russian|italian|dutch|polish|"#
        + #"turkish|ukrainian|mandarin|cantonese|((simplified|traditional) )?chinese)$"#
        + #"|^([请請]?(以[后後]|[总總]是|默认|預設)?[请請]?|我(更?喜[欢歡]|偏好)你?)用"#
        + #"((简体|簡體|繁体|繁體)?中文|普通[话話]|[粤粵][语語]|廣東話|广东话|[英法德日中俄韩韓][语語文]|"#
        + #"西班牙[语語文]|葡萄牙[语語文])(回答|回[复覆])我?$"#

    // A question, a phone call or a second instruction cannot replace a name.
    private static let nameStatement =
        #"^(my name is |(please )?call me (?!(a|an|later|back|today|tomorrow|tonight|next|this|when|at|on|in|after|"#
        + #"now|if|again|before|during|soon|once|to|about|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b)"#
        + #"|[请請]?叫我|我的名字是)"#
        + #"(?!\s*((what|who|not)\b|什[么麼]|啥|[谁誰]|去|[记記]得))(?!.*(\b(and|then|or|but|at|when|open|send|click|search)\b|然[后後]|"#
        + #"不是|起床|[买買]菜|吃[饭飯]|[今明]天|明早|[开開][会會]|提醒|[帮幫]我|打[开開]|[点點][钟鐘]))"#
        + #"(?!(?:\S+ ){4})[^\d.,，。?？!！:：;；、]+(?<![吗嗎呢])$"#

    private static let slots: [(MemoryTopic, NSRegularExpression)] = [
        (.name, try! NSRegularExpression(pattern: nameStatement)),
        (.language, try! NSRegularExpression(pattern: replyLanguage)),
        (.appearance, try! NSRegularExpression(pattern: #"^(i (prefer|like) (dark|light) mode|我(更?喜[欢歡]|偏好)[深浅淺]色模式)$"#)),
    ]

    static func slot(_ preference: String) -> MemoryTopic? {
        let t = preference.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: ".!。！"))
        let range = NSRange(t.startIndex..., in: t)
        return slots.first { $0.1.firstMatch(in: t, range: range) != nil }?.0
    }

    package static func isNameStatement(_ text: String) -> Bool {
        text.unicodeScalars.count <= maxEntryChars && clean(text) == text && slot(text) == .name
    }

    /// Read the original entry, independent of the planner's smaller prompt budget.
    public func preference(_ slot: MemoryTopic, scope: String?, at now: Date = Date()) -> Entry? {
        contents.preferences.first { $0.current(in: scope, at: now, preference: true) && Self.slot($0.text) == slot }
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
        func take(_ entries: [Entry], preference: Bool) -> [String] {
            entries.compactMap { e in
                guard e.current(in: scope, at: now, preference: preference) else { return nil }
                let length = e.text.unicodeScalars.count
                guard length <= remaining else { return nil }
                remaining -= length
                expires.append(Int(e.expires(preference: preference).timeIntervalSince1970))
                return e.text
            }
        }
        let preferences = take(contents.preferences, preference: true)
        let tasks = take(contents.tasks, preference: false)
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
        guard !t.contains("?"), !t.contains("？"), !t.contains("还是"), !t.contains("還是"),
              !["吗", "嗎", "呢"].contains(t.last) else { return nil }
        let prefixes = ["我喜欢", "我習慣", "我习惯", "我更喜欢", "我更喜歡", "我喜歡", "我偏好", "我常用",
                        "i prefer ", "i always ", "i never ", "i like ", "i use ", "always ", "never "]
        return prefixes.contains(where: lower.hasPrefix) || slot(t) != nil ? t : nil
    }

    private static let privateTerms = try? NSRegularExpression(pattern:
        #"\b(type|paste|dictate|otp|pin)\b|password|passcode|passphrase|api[ _-]?key|secret|token|verification code|bearer\b"#
        + #"|(?:do not|don['’]?t|never)(?: want (?:you )?to)? "#
        + #"(?:remember|memori[sz]e|save|store|record|retain|keep|recall|(?:share|say|mention|reveal) (?:this|that|it|my|any))(?![a-z])"#
        + #"|(?:skip|avoid) (?:remembering|memori[sz]ing|saving|storing|recording|retaining|keeping) (?:this|that|it|my|any)"#
        + #"|(?:不[要用必]|不(?:想|希望)(?:[让讓]?你)?|[别別勿]|跳[过過]) ?再?(?:[把将將].{0,16}?)?(?:[记記存]|保[存留]|留存|[录錄]音|[说說]出|提起|透露|分享)"#
        + #"|密码|验证码|口令|密钥|令牌|银行卡|身份证|私钥|助记词|输入|粘贴|听写"#
        + #"|密碼|驗證碼|金鑰|密鑰|權杖|銀行卡|身分證|私鑰|助記詞|輸入|貼上|聽寫"#
        + #"|sk-proj-|github_pat_|ghp_|(?<!\d)(?:\d[ -]?){13,19}(?!\d)"#)

    /// Suppress the whole request before truncation. Removing just the key
    /// could leave a misleading preference, or the rest of a dictated secret.
    public static func isPrivate(_ text: String) -> Bool {
        let lower = text.precomposedStringWithCompatibilityMapping.lowercased()
            .split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard let privateTerms, privateTerms.firstMatch(in: lower, range: NSRange(lower.startIndex..., in: lower)) == nil else { return true }
        return lower.split(whereSeparator: \.isWhitespace).contains { looksSecret(String($0)) }
    }

    static func clean(_ text: String) -> String? {
        guard !isPrivate(text) else { return nil }
        let t = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        // Match the local service's printable-text check, preserving joined emoji.
        guard !t.isEmpty, t.unicodeScalars.allSatisfy({ scalar in
            switch scalar.properties.generalCategory {
            case .format: return scalar.value == 0x200D
            case .control, .privateUse, .unassigned, .surrogate: return false
            default: return true
            }
        }) else { return nil }
        let line = t.prefixScalars(maxEntryChars)
        return line == t || !isPrivate(line) ? line : nil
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

public enum MemoryError: Error, Equatable { case folderNotPrivate, writeFailed, invalidPreference }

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
        memoryOn && !firstRun && t.startedByUser && t.state == "active" && t.title != RoutinePlan.searchTitle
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
