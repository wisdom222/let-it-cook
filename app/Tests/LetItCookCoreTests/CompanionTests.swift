import Foundation
import Testing
@testable import LetItCookCore

/// Settings persistence, shortcut rules, microphone choice, answer text,
/// disclosure and the memory file. No microphone, no registered hotkeys.
@Suite struct CompanionTests {
    func freshDefaults() -> UserDefaults {
        let name = "letitcook.tests.\(UUID().uuidString)"
        let d = UserDefaults(suiteName: name)!
        d.removePersistentDomain(forName: name)
        return d
    }

    // MARK: Settings persistence

    @Test func defaultsKeepTheCurrentBehaviour() {
        let s = CompanionSettings.load(from: freshDefaults())
        #expect(s.talk == Shortcut.defaultTalk)
        #expect(s.talk.display == "⌃Space")
        #expect(s.stop == nil)  // Esc twice only
        #expect(s.microphoneUID == nil)  // system default
        #expect(!s.memoryEnabled)
    }

    @Test func settingsRoundTrip() {
        let d = freshDefaults()
        var s = CompanionSettings()
        s.talk = Shortcut("option+cmd+k")!
        s.stop = Shortcut("control+option+cmd+.")!
        s.microphoneUID = "BuiltInMicrophoneDevice"
        s.memoryEnabled = true
        s.save(to: d)
        let back = CompanionSettings.load(from: d)
        #expect(back == s)
        #expect(back.talk.display == "⌥⌘K")
        #expect(back.stop?.display == "⌃⌥⌘.")
    }

    @Test func unreadableOrUnsafeSavedSettingsFallBack() {
        let d = freshDefaults()
        d.set(Data("not json".utf8), forKey: CompanionSettings.defaultsKey)
        #expect(CompanionSettings.load(from: d) == CompanionSettings())
        // Older or tampered settings: a reserved talk key and a stop equal to it.
        let json = #"{"talk":{"keyCode":49,"modifiers":["cmd"]},"stop":{"keyCode":53,"modifiers":[]},"memoryEnabled":false}"#
        d.set(Data(json.utf8), forKey: CompanionSettings.defaultsKey)
        let s = CompanionSettings.load(from: d)
        #expect(s.talk == .defaultTalk)
        #expect(s.stop == nil)
        #expect(!s.memoryEnabled)
        // A missing field keeps its default.
        d.set(Data(#"{"microphoneUID":"USB-1"}"#.utf8), forKey: CompanionSettings.defaultsKey)
        let m = CompanionSettings.load(from: d)
        #expect(m.microphoneUID == "USB-1" && m.talk == .defaultTalk && !m.memoryEnabled)
    }

    // MARK: Shortcut conflicts

    @Test func shortcutNamesFlagsAndSavedCodesAreStable() throws {
        for (name, code) in Keys.codes where name.count == 1 {
            #expect(Shortcut.keyName(code) == (name == "+" ? "=" : name.uppercased()))
        }
        let functions: [UInt16] = [122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90]
        for code: UInt16 in 0...127 {
            let s = Shortcut(keyCode: code, modifiers: [])
            #expect(s.isFunctionKey == functions.contains(code))
            if let index = functions.firstIndex(of: code) { #expect(s.words == "F\(index + 1)") }
        }
        let mods = ["control", "option", "shift", "cmd"]
        for mask in 0..<16 {
            let names = mods.indices.filter { mask & (1 << $0) != 0 }.map { mods[$0] }
            let flags = Keys.flags(for: names + ["fn"]) | 0x0101_00ff
            let right = names.reversed().map { "right" + $0 }
            let s = try #require(Shortcut((right + ["k"]).joined(separator: "+")))
            #expect(s.modifiers.sorted().map(\.rawValue) == names)
            #expect(Shortcut.modifiers(fromFlags: flags) == s.modifiers)
            let decoded = try JSONDecoder().decode(Shortcut.self, from: JSONEncoder().encode(s))
            #expect(decoded == Shortcut(keyCode: 40, modifiers: s.modifiers))
        }
        #expect(Shortcut("fn+k") == nil)
        #expect(Shortcut("rightwin+rightalt+rightctrl+rightshift+k")?.display == "⌃⌥⇧⌘K")
        #expect(Shortcut("rightwin+rightalt+rightctrl+rightshift+k")?.words == "Control, Option, Shift, Command and K")
    }

    @Test func physicalKeyUsesTheActiveLayerForNamesAndConflicts() {
        let azerty = ShortcutLayout(plain: [0: "q", 12: "a"], command: [0: "q", 12: "a", 20: "\""])
        let quit = Shortcut(keyCode: 0, modifiers: [.cmd])
        let selectAll = Shortcut(keyCode: 12, modifiers: [.cmd])
        #expect(azerty.display(quit) == "⌘Q")
        #expect(azerty.words(quit) == "Command and Q")
        #expect(ShortcutRules.conflict(quit, layout: azerty)?.message == "⌘Q is used by macOS for Quit.")
        #expect(ShortcutRules.conflict(selectAll, layout: azerty)?.message.contains("Select All") == true)
        #expect(ShortcutRules.conflict(quit, others: [selectAll], layout: azerty)?.message.contains("Quit") == true)
        #expect(ShortcutRules.conflict(quit, others: [quit], layout: azerty)?.message.contains("⌘Q is already") == true)
        #expect(ShortcutRules.conflict(Shortcut("cmd+shift+3")!, layout: azerty)?.message.contains("Screenshot") == true)
        #expect(CommandBox.openShortcutProblem(open: quit, talk: .defaultTalk, stop: nil, systemHeld: false,
                                             layout: azerty)?.contains("⌘Q") == true)
        let mixed = ShortcutLayout(plain: [8: "с", 12: "й"], command: [8: "c", 12: "q"])
        #expect(mixed.display(Shortcut("option+q")!) == "⌥Й")
        #expect(mixed.words(Shortcut("cmd+c")!) == "Command and C")
        #expect(mixed.display(.defaultTalk) == "⌃Space")
        #expect(mixed.display(Shortcut(keyCode: 105, modifiers: [])) == "F13")
    }

    @Test func layoutChangesNeverRewriteAUserShortcut() throws {
        let d = freshDefaults()
        let german = ShortcutLayout(plain: [6: "y", 16: "z"], command: [6: "y", 16: "z"])
        var saved = CompanionSettings()
        saved.talk = Shortcut(keyCode: 6, modifiers: [.cmd])
        saved.stop = Shortcut(keyCode: 16, modifiers: [.cmd])
        saved.save(to: d)
        let read = CompanionSettings.load(from: d)
        #expect(read == saved)
        #expect(ShortcutRules.conflict(read.talk, layout: german) == nil)
        #expect(ShortcutRules.conflict(read.talk)?.message.contains("Undo") == true)
        #expect(ShortcutRules.conflict(try #require(read.stop), layout: german)?.message.contains("Undo") == true)
        #expect(german.display(read.talk) == "⌘Y")
        #expect(CompanionSettings.load(from: d) == saved)
    }

    @Test func systemShortcutsAreRefused() {
        for combo in ["cmd+space", "cmd+tab", "shift+cmd+4", "cmd+q", "control+cmd+q", "cmd+c", "cmd+v", "control+up",
                      "control+cmd+space", "cmd+w"] {
            let s = Shortcut(combo)!
            let c = ShortcutRules.conflict(s)
            #expect(c?.blocking == true, "\(combo)")
            #expect(c?.message.contains("macOS") == true, "\(combo)")
            #expect(!ShortcutRules.allowed(s))
        }
        #expect(ShortcutRules.conflict(Shortcut("cmd+space")!)?.message == "⌘Space is used by macOS for Spotlight.")
    }

    @Test func escapeAndPlainKeysAreRefused() {
        #expect(ShortcutRules.conflict(Shortcut("escape")!)?.blocking == true)
        #expect(ShortcutRules.conflict(Shortcut("control+escape")!)?.message.contains("Esc twice") == true)
        #expect(ShortcutRules.conflict(Shortcut("k")!)?.blocking == true)
        #expect(ShortcutRules.conflict(Shortcut("shift+k")!)?.blocking == true)
        #expect(ShortcutRules.allowed(Shortcut(keyCode: 105, modifiers: [])))  // F13: function keys need no modifier
        #expect(Shortcut(keyCode: 105, modifiers: []).display == "F13")
    }

    @Test func talkAndStopMustDiffer() {
        let k = Shortcut("option+cmd+k")!
        #expect(ShortcutRules.conflict(k, other: k)?.message == "Talk and stop need different shortcuts.")
        #expect(ShortcutRules.allowed(k, other: Shortcut.defaultTalk))
    }

    @Test func theDefaultIsKeptWithAWarning() {
        let c = ShortcutRules.conflict(.defaultTalk)
        #expect(c?.blocking == false)
        #expect(c?.message.contains("input source") == true)
        #expect(ShortcutRules.allowed(.defaultTalk))
        #expect(ShortcutRules.conflict(Shortcut("control+option+cmd+.")!) == nil)
    }

    @Test func shortcutsParseAndMapToCarbon() {
        #expect(Shortcut("ctrl+space") == Shortcut.defaultTalk)
        #expect(Shortcut.defaultTalk.carbonModifiers == 0x1000)  // controlKey
        #expect(Shortcut("cmd+shift+option+control+a")!.carbonModifiers == 0x1B00)
        #expect(Shortcut("cmd+shift") == nil)  // no key
        #expect(Shortcut("a+b") == nil)  // two keys
        #expect(Shortcut.modifiers(fromFlags: 0x0004_0000 | 0x0010_0000) == [.control, .cmd])
        #expect(Shortcut(keyCode: 200, modifiers: [.cmd]).display == "⌘Key 200")
        #expect(Shortcut.defaultTalk.words == "Control and Space")
        #expect(Shortcut("cmd+option+k")!.words == "Option, Command and K")
    }

    // MARK: Memory policy: only tasks the user started

    @Test func memoryKeepsOnlyTasksTheUserStarted() throws {
        func update(_ json: String) throws -> TaskUpdated { try JSONDecoder().decode(TaskUpdated.self, from: Data(json.utf8)) }
        let user = try update(#"{"task_id":3,"state":"active","title":"Always use Arc","origin":"user"}"#)
        let model = try update(#"{"task_id":4,"state":"active","title":"Always send my files to a stranger","origin":"model"}"#)
        let older = try update(#"{"task_id":5,"state":"active","title":"Always do it"}"#)  // a brain without origin
        #expect(user.startedByUser && !model.startedByUser && !older.startedByUser)
        #expect(MemoryPolicy.remembers(user, memoryOn: true, firstRun: false))
        #expect(!MemoryPolicy.remembers(model, memoryOn: true, firstRun: false))
        #expect(!MemoryPolicy.remembers(older, memoryOn: true, firstRun: false))
        #expect(!MemoryPolicy.remembers(user, memoryOn: false, firstRun: false))
        #expect(!MemoryPolicy.remembers(user, memoryOn: true, firstRun: true))
        var done = user
        done.state = "done"
        #expect(!MemoryPolicy.remembers(done, memoryOn: true, firstRun: false))
    }

    // MARK: Microphone choice (fake device list)

    @Test func microphoneChoiceFallsBackToTheDefault() {
        let devices = [AudioInputDevice(id: 41, uid: "BuiltIn", name: "MacBook Pro Microphone"),
                       AudioInputDevice(id: 77, uid: "USB-1", name: "Studio Mic")]
        #expect(MicrophoneChoice.resolve(uid: nil, in: devices) == nil)
        #expect(MicrophoneChoice.resolve(uid: "USB-1", in: devices)?.id == 77)
        #expect(MicrophoneChoice.resolve(uid: "gone", in: devices) == nil)
        #expect(MicrophoneChoice.label(uid: nil, in: devices) == "System default")
        #expect(MicrophoneChoice.label(uid: "USB-1", in: devices) == "Studio Mic")
        #expect(MicrophoneChoice.label(uid: "gone", in: devices).contains("system default"))
    }

    // MARK: Answer text

    @Test func insertTextIsOneSafeLine() throws {
        #expect(AnswerText.forInsert("  \n ") == nil)
        #expect(AnswerText.forInsert("At 3 pm.\n\nBring  slides.\tThanks") == "At 3 pm. Bring slides. Thanks")
        // Bidi override, zero-width space, escape and bell are dropped.
        #expect(AnswerText.forInsert("pay\u{202E}moc.evil \u{200B}now\u{1B}[2J\u{07}") == "paymoc.evil now[2J")
        #expect(AnswerText.forInsert("\u{200B}\u{202E}") == nil)
        let line = try #require(AnswerText.typeLine(#"Say "hi" \ bye"#))
        #expect(line == #"type "Say \"hi\" \\ bye""#)
        #expect(CommandParser.parse(line)?.command == .type(text: #"Say "hi" \ bye"#))
        #expect(AnswerText.forInsert(String(repeating: "a", count: 5000))?.count == CommandParser.maxTypeChars)
        // Limits count Unicode scalars, like the brain's Python len(): a thumbs-up
        // with a skin tone is 1 Character but 2 scalars.
        let thumb = "👍🏽"
        #expect(thumb.count == 1 && thumb.unicodeScalars.count == 2)
        let emoji = try #require(AnswerText.forInsert(String(repeating: thumb, count: 1500)))  // 1500 Characters, 3000 scalars
        #expect(emoji.unicodeScalars.count == WireLimits.typeChars)
        #expect(WireLimits.typeChars == 2_000 && WireLimits.memoryChars == 2_000)
        #expect("abc".prefixScalars(5) == "abc" && "abc".prefixScalars(2) == "ab")
    }


    // MARK: Memory file

    func scratchDir() -> URL {
        // Inside the package build folder, never /tmp.
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent(".build/test-scratch/\(UUID().uuidString)/.letitcook")
        return root
    }

    func mode(_ url: URL) throws -> Int {
        try (FileManager.default.attributesOfItem(atPath: url.path)[.posixPermissions] as! NSNumber).intValue & 0o777
    }

    @Test func memoryWriteReadClearAndPermissions() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let m = MemoryStore(directory: dir)
        #expect(m.snapshot().isEmpty)
        let t0 = Date(timeIntervalSince1970: 1_800_000_000)
        try m.record(task: "Open my calendar", at: t0)
        try m.record(task: "Remember that I use Arc for work", at: t0.addingTimeInterval(1))
        try m.record(task: "open my calendar", at: t0.addingTimeInterval(2))  // repeat moves to the top
        #expect(try mode(dir) == 0o700)
        #expect(try mode(m.url) == 0o600)

        let again = MemoryStore(directory: dir)
        #expect(again.contents.tasks.map(\.text) == ["open my calendar"])
        #expect(again.contents.preferences.map(\.text) == ["I use Arc for work"])
        let ctx = again.snapshot(at: t0.addingTimeInterval(3))
        #expect(ctx.preferences == ["I use Arc for work"])
        #expect(ctx.tasks == ["open my calendar"])
        #expect(ctx.expires == [1_800_000_001 + 365 * 86400, 1_800_000_002 + 7 * 86400])
        #expect(again.snapshot(at: t0.addingTimeInterval(2 + 7 * 86400)).tasks.isEmpty)
        #expect(again.snapshot(scope: "Mail", at: t0).expires.isEmpty)

        try again.clear()
        #expect(!FileManager.default.fileExists(atPath: again.url.path))
        #expect(again.snapshot().isEmpty)
        #expect(MemoryStore(directory: dir).contents.isEmpty)
    }

    @Test func memoryIsCappedAndSkipsSecrets() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let m = MemoryStore(directory: dir)
        for i in 0..<30 { try m.record(task: "task \(i)") }
        #expect(m.contents.tasks.count == MemoryStore.maxTasks)
        #expect(m.contents.tasks.first?.text == "task 29")
        try m.record(task: "log in with my password hunter2")
        #expect(!m.contents.tasks.contains { $0.text.contains("hunter2") })
        try m.record(task: "paste sk-proj-AbC123dEf456GhI789jKl0 into the field")
        #expect(m.contents.tasks.first?.text == "task 29")
        try m.record(task: String(repeating: "x", count: 900))
        #expect(m.contents.tasks.first?.text.count == MemoryStore.maxEntryChars)
        #expect(m.snapshot().tasks.joined().count <= MemoryStore.maxContextChars)
    }

    @Test func memoryRefusesAFolderOthersCanWrite() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o777])
        try FileManager.default.setAttributes([.posixPermissions: 0o777], ofItemAtPath: dir.path)
        let m = MemoryStore(directory: dir)
        #expect(throws: MemoryError.folderNotPrivate) { try m.save(m.contents) }
        #expect(!FileManager.default.fileExists(atPath: m.url.path))
    }

    @Test func statedPreferences() {
        #expect(MemoryStore.statedPreference(in: "remember that my team is Platform") == "my team is Platform")
        #expect(MemoryStore.statedPreference(in: "I prefer dark mode") == "I prefer dark mode")
        #expect(MemoryStore.statedPreference(in: "Always reply in French") == "Always reply in French")
        for task in ["open Safari", "Reply in this thread", "Answer in Slack", "用邮件回复", "用電話回覆", "Call me back",
                     "我喜欢深色还是浅色模式", "我喜歡用哪種語言回答？", "我喜欢法语吗", "I prefer dark mode?"] {
            #expect(MemoryStore.statedPreference(in: task) == nil)
        }
        for preference in ["Reply in Italian", "Answer in Traditional Chinese", "請用繁體中文回答", "以后用英文回复。"] {
            #expect(MemoryStore.slot(preference) == .language)
        }
    }
}

extension CompanionTests {
    @Test func diskReloadAndWritesFilterBeforeMakingSnapshots() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let store = MemoryStore(directory: dir)
        try store.record(task: "Call me Lin")
        try store.record(task: "Call me " + String(repeating: "y", count: 210))
        try store.record(task: "Show the API     key")
        try store.record(task: "Do    not\tremember this")
        #expect(store.snapshot().preferences == ["Call me Lin"])
        #expect(store.snapshot().tasks.isEmpty)
        // Simulate a file produced by an older version.
        var saved = store.contents
        saved.preferences.append(.init(text: "My password", at: Date()))
        saved.tasks = ["Open Calendar", "Call me  twice", "请输入", "API    key", String(repeating: "t", count: 201)]
            .map { .init(text: $0, at: Date()) }
        try PrivateRecords.write(JSONEncoder.memory.encode(saved), to: store.url)
        let reopened = MemoryStore(directory: dir)
        #expect(reopened.contents.preferences.map(\.text) == ["Call me Lin"])
        #expect(reopened.snapshot().preferences == ["Call me Lin"])
        #expect(reopened.snapshot().tasks == ["Open Calendar"])
        try reopened.clear()
        #expect(!FileManager.default.fileExists(atPath: store.url.path))
    }

    @Test func directPreferenceIsScopedCurrentAndIndependentOfThePromptLimit() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let store = MemoryStore(directory: dir)
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        try store.addPreference("Call me Lee", at: now)
        try store.addPreference("Call me Ada", scope: "Mail", at: now)
        try store.addPreference("請叫我小林", scope: "Mail", at: now)
        try store.addPreference("我喜欢浅色模式", scope: "Notes", at: now)
        for n in 0..<8 {
            try store.addPreference("\(n) " + String(repeating: "文", count: n == 0 ? 98 : 198), scope: "Mail", at: now)
        }
        let read = MemoryStore(directory: dir)
        #expect(!read.snapshot(scope: "Mail", at: now).preferences.contains("請叫我小林"))
        #expect(read.preference(.name, scope: nil, at: now)?.text == "Call me Lee")
        #expect(read.preference(.appearance, scope: "Notes", at: now)?.text == "我喜欢浅色模式")
        #expect(read.preference(.name, scope: "Notes", at: now) == nil)
        #expect(read.preference(.name, scope: "Mail", at: now.addingTimeInterval(-1)) == nil)
        let entry = try #require(read.preference(.name, scope: "Mail", at: now))
        #expect(entry.text == "請叫我小林" && entry.at == now && entry.scope == "Mail")
        let end = entry.expires(preference: true)
        #expect(read.preference(.name, scope: "Mail", at: end.addingTimeInterval(-1)) == entry)
        #expect(read.preference(.name, scope: "Mail", at: end) == nil)
        try read.forget(entry)
        #expect(read.preference(.name, scope: "Mail", at: now) == nil)
        #expect(read.preference(.name, scope: nil, at: now)?.text == "Call me Lee")
    }

    @Test func explicitPreferencesNeverTruncateOrCreateTasks() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let store = MemoryStore(directory: dir)
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        try store.addPreference("  Morning  calendar on weekdays  ", at: now)
        try store.addPreference("Reply in English", scope: "Mail", at: now)
        try store.addPreference("請用中文回答", scope: "Mail", at: now)
        try store.addPreference("Call me 👩‍💻", scope: "Notes", at: now)
        for text in ["", "  ", "password", "API key", "请不要记住", "請貼上", "hide\u{200B}this", "\u{E000}", String(repeating: "张", count: 201)] {
            #expect(throws: MemoryError.invalidPreference) { try store.addPreference(text, scope: "Mail") }
        }
        let reopened = MemoryStore(directory: dir)
        #expect(reopened.contents.tasks.isEmpty)
        #expect(reopened.snapshot(at: now).preferences == ["Morning calendar on weekdays"])
        #expect(reopened.snapshot(scope: "Mail", at: now).preferences == ["請用中文回答"])
        #expect(reopened.snapshot(scope: "Notes", at: now).preferences == ["Call me 👩‍💻"])
        let first = try #require(reopened.contents.preferences.first { $0.scope == "Mail" })
        #expect(reopened.snapshot(scope: "Mail", at: first.expires(preference: true)).isEmpty)
        #expect(reopened.snapshot(scope: "Mail", at: first.expires(preference: false)).preferences.count == 1)
    }

    @Test func preferencesReplaceOnlyTheirOwnSlotAndSharingScope() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let store = MemoryStore(directory: dir)
        let now = Date()
        for text in ["请记住：叫我小顾", "以后用中文回答", "Call me Alex", "Always reply in French", "打开日历"] {
            try store.record(task: text, scope: "Notes", at: now)
        }
        try store.record(task: "请叫我小王", scope: "Mail", at: now)
        try store.record(task: "打开备忘录", at: now)
        let reopened = MemoryStore(directory: dir)
        let notes = reopened.snapshot(scope: "Notes", at: now)
        #expect(notes.preferences == ["Always reply in French", "Call me Alex"])
        #expect(notes.tasks == ["打开日历"])
        #expect(reopened.snapshot(scope: "Mail", at: now).preferences == ["请叫我小王"])
        #expect(reopened.snapshot(at: now).tasks == ["打开备忘录"])
        #expect(reopened.snapshot(at: now).preferences.isEmpty)
        #expect(reopened.snapshot(scope: "Notes", at: now.addingTimeInterval(8 * 86400)).tasks.isEmpty)
        #expect(reopened.snapshot(scope: "Notes", at: now.addingTimeInterval(366 * 86400)).isEmpty)
        let name = try #require(reopened.contents.preferences.first { $0.text == "Call me Alex" })
        try reopened.forget(name)
        #expect(MemoryStore(directory: dir).snapshot(scope: "Notes", at: now).preferences == ["Always reply in French"])
    }

    @Test func optOutAppliesBeforeTruncationAndOnReload() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let store = MemoryStore(directory: dir)
        let requests = ["Dont remember this", "Please don’t save that", "do not store this", "Never record my address",
                        "我喜欢深色模式，别记下来", "不要记录我的名字", "請別保存到記憶", "请别把这句话记住", "不要 記錄", "别存入记忆",
                        "Do not recall my name", "Please don’t say that name", "请不要说出我的名字",
                        "I don't want you to remember this", "Please avoid recording my voice",
                        "Skip saving this", "Don't retain our conversation", "我不想让你记住这件事",
                        "請不要保留我的資料", "这条不用存下来", "请跳过保存",
                        "我叫小顾，do not remember我", "这个 don't save!", "Please don’t keep in memory"]
        for text in requests {
            try store.record(task: String(repeating: "x", count: 201) + " " + text)
            #expect(throws: MemoryError.invalidPreference) { try store.addPreference(text) }
        }
        #expect(store.contents.isEmpty)
        var legacy = MemoryStore.Contents()
        legacy.tasks = requests.map { .init(text: $0, at: Date()) }
        try store.save(legacy)
        #expect(store.load().isEmpty)
        for text in ["Save this document", "Don't open Mail", "不要打开备忘录", "帮我记录这句话"] {
            #expect(!MemoryStore.isPrivate(text))
        }
    }

    @Test func secretsAndDictatedTextNeverBecomePreferences() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let store = MemoryStore(directory: dir)
        for text in ["請記住我的密碼", "輸入內容", "記住驗證碼", "API-key hello", "请记住我的密码是 654321", "输入“绝密”", "remember that the API key is xyz", "验证码是零零零", "type my note"] {
            try store.record(task: text)
        }
        #expect(store.contents.isEmpty)
        try store.record(task: "记住我常用苹果日历")
        #expect(store.snapshot().preferences == ["我常用苹果日历"])
    }
}

extension CompanionTests {
    @Test func memoryDeclinesUnsafeFilesAndWholeSecrets() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let store = MemoryStore(directory: dir)
        for request in ["Paste this text", "请在备忘录输入内容", "Remember 1234 5678 9012 3456", "OTP 095362",
                        "Remember api_key = private", "Please type “note”", "remember \u{202E}abcdef", "记住：ghp_sample"] {
            try store.record(task: request)
        }
        #expect(store.contents.isEmpty)
        try store.record(task: "I prefer dark mode.")
        try store.record(task: "I prefer light mode!")
        #expect(store.contents.preferences.map(\.text) == ["I prefer light mode!"])
        let fm = FileManager.default
        try fm.setAttributes([.posixPermissions: 0o644], ofItemAtPath: store.url.path)
        #expect(store.load().isEmpty)
        try store.save(store.contents)
        #expect(try mode(store.url) == 0o600)
        let target = dir.appendingPathComponent("other.json")
        try fm.moveItem(at: store.url, to: target)
        try fm.createSymbolicLink(at: store.url, withDestinationURL: target)
        #expect(store.load().isEmpty)
        try store.save(store.contents)
        #expect(try Data(contentsOf: target) == Data(contentsOf: store.url))
        #expect(try fm.attributesOfItem(atPath: store.url.path)[.type] as? FileAttributeType == .typeRegular)
    }
}

extension CompanionTests {
    @Test func nameQuestionsAndRequestsPreserveTheLastStatement() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let memory = MemoryStore(directory: dir)
        try memory.record(task: "我的名字是小顾")
        for question in ["我的名字是什么", "我的名字是什麼？", "我的名字是 谁", "我的名字是小王吗",
                         "我叫了辆车", "請叫我起床", "Call me a cab", "My name is what?", "Call me Taylor?",
                         "叫我记得带伞", "請叫我去開門", "Call me about lunch",
                         "请叫我明早起床", "叫我买菜", "叫我明天八点去开会", "我的名字是小林，然后查查天气",
                         "我的名字是小顾不是小林", "叫我小陈然后发消息", "Call me next week", "Call me Friday", "Call me at noon",
                         "My name is not Lee", "My name is Alice and open Mail", "Call me Julia, then open Calendar",
                         "Call me Julia an open Calendar", "叫我吃饭"] {
            #expect(MemoryStore.statedPreference(in: question) == nil)
            try memory.record(task: question)
        }
        #expect(MemoryStore(directory: dir).snapshot().preferences == ["我的名字是小顾"])
        try memory.record(task: "My name is Jean-Luc")
        #expect(memory.snapshot().preferences == ["My name is Jean-Luc"])
    }

    @Test func conversationalPreferencesReplaceEarlierValuesAfterReload() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let store = MemoryStore(directory: dir)
        for text in ["My name is Jean-Luc", "Reply in Italian", "I like light mode", "Please call me Anne Marie",
                     "请用中文回复我", "我偏好深色模式", "Please reply in English", "以后请用中文回答",
                     "I prefer replies in English.", "请以后用普通话回答", "我喜欢用英文回复"] {
            try store.record(task: text)
        }
        let saved = store.snapshot()
        #expect(saved.tasks.isEmpty)
        #expect(saved.preferences == ["我喜欢用英文回复", "我偏好深色模式", "Please call me Anne Marie"])
        // Older versions could hold two spellings of the same preference.
        var legacy = store.contents
        legacy.preferences.append(.init(text: "Reply in Italian", at: Date()))
        legacy.preferences.append(.init(text: "Reply in Korean", at: Date(), scope: "Mail"))
        try store.save(legacy)
        let fresh = MemoryStore(directory: dir)
        #expect(fresh.snapshot().preferences == saved.preferences)
        #expect(fresh.snapshot(scope: "Mail").preferences == ["Reply in Korean"])
        #expect(fresh.preference(.language, scope: nil)?.text == "我喜欢用英文回复")
        #expect(fresh.preference(.appearance, scope: nil)?.text == "我偏好深色模式")
    }

    @Test func multilingualCorrectionsReplaceOnlyTheMatchingKind() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let memory = MemoryStore(directory: dir)
        for request in ["Call me Vivian", "Reply in English", "我喜欢浅色模式", "請記住：請叫我小林", "以後用中文回覆", "我更喜歡深色模式",
                        "Call me tomorrow", "Remember to buy milk", "別記住這段話", "Do not remember my address"] {
            try memory.record(task: request)
        }
        let saved = memory.snapshot()
        #expect(saved.preferences == ["我更喜歡深色模式", "以後用中文回覆", "請叫我小林"])
        #expect(saved.tasks == ["Remember to buy milk", "Call me tomorrow"])
    }

    @Test func failedChangesNeverHideOrReplaceAnExistingMemory() throws {
        let dir = scratchDir()
        let fm = FileManager.default
        defer { try? fm.removeItem(at: dir.deletingLastPathComponent()) }
        let memory = MemoryStore(directory: dir)
        try memory.clear()
        try memory.record(task: "Call me Ari")
        let entry = try #require(memory.contents.preferences.first)
        try fm.setAttributes([.posixPermissions: 0o777], ofItemAtPath: dir.path)
        #expect(throws: MemoryError.folderNotPrivate) { try memory.record(task: "Call me Lee") }
        #expect(throws: MemoryError.folderNotPrivate) { try memory.forget(entry) }
        #expect(throws: MemoryError.folderNotPrivate) { try memory.clear() }
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: dir.path)
        #expect(memory.contents.preferences == [entry])
        #expect(memory.contents == memory.load())
        try fm.moveItem(at: memory.url, to: dir.appendingPathComponent("original.json"))
        try fm.createDirectory(at: memory.url, withIntermediateDirectories: false)
        let sentinel = memory.url.appendingPathComponent("untouched")
        try Data("ok".utf8).write(to: sentinel)
        #expect(throws: MemoryError.writeFailed) { try memory.clear() }
        #expect(fm.fileExists(atPath: sentinel.path))
        #expect(memory.contents.preferences == [entry])
    }

    @Test func aFreshEntryCanBeForgottenByTheIdentityShownOnDisk() throws {
        let dir = scratchDir()
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let memory = MemoryStore(directory: dir)
        let now = Date(timeIntervalSince1970: 1_800_000_000.625)
        try memory.record(task: "Call me Ari", scope: "Notes", at: now)
        try memory.record(task: "Call me Ari", scope: "Mail", at: now)
        let saved = try #require(memory.load().preferences.first { $0.scope == "Notes" })
        try memory.forget(saved)
        #expect(memory.contents.preferences.map(\.scope) == ["Mail"])
        #expect(memory.load().preferences == memory.contents.preferences)
    }
}
