import Darwin
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

/// Starting the local brain the way Let it Cook.app does. The live tests need the
/// repo's .venv (`make app` or `scripts/install.sh --brain`) and are skipped
/// without it. They bind only loopback and use the scripted demo model or a
/// synthetic key with no network call.
@Suite(.serialized) struct BrainProcessTests {
    static let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent().path
    static let venvPython = root + "/.venv/bin/python"
    static var hasVenv: Bool { FileManager.default.isExecutableFile(atPath: venvPython) }
    static let syntheticKey = "sk-or-v1-synthetic-\(UUID().uuidString)"

    func scratchLog(_ name: String) -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent("letitcook-test-\(name)-\(UUID().uuidString).log")
    }

    @Test(arguments: ["split", "short", "extra", "wrong", "long"])
    func readinessNeedsOneCompleteLine(_ kind: String) throws {
        let b = BrainProcess(), tool = scratchLog("readiness")
        b.logURL = scratchLog("ready")
        defer {
            b.stop()
            try? FileManager.default.removeItem(at: tool)
            try? FileManager.default.removeItem(at: b.logURL)
        }
        let reply = ["split": "printf rea; /bin/sleep 0.03; echo 'dy 54321'",
                     "short": "printf 'ready 54'; exec 1>&-", "wrong": "echo 'ready 12345'",
                     "extra": "printf 'ready 54321\\nextra\\n'", "long": "echo 'ready 054321'"]
        try ("#!/bin/sh\n" + reply[kind]! + "\nexec /bin/sleep 4\n").write(to: tool, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: tool.path)
        b.install = BrainLaunch.Install(python: tool.path, root: nil)
        b.startTimeout = 2
        b.baseEnvironment = [:]
        let started = b.start(host: "127.0.0.1", port: 54321, providerSpec: "fake:demo", keys: [:])
        #expect((started == .started) == (kind == "split"))
        #expect(b.running == (kind == "split"))
    }

    func freePort(host: String = "127.0.0.1") -> Int {
        for _ in 0..<20 {
            let p = Int.random(in: 20000...40000)
            if !BrainProcess.listening(host: host, port: p) { return p }
        }
        return 28785
    }

    /// A brain like the app's, with no key in its inherited environment, so
    /// the only way a key can reach the child is the `keys` we hand it.
    func repoBrain(_ name: String) -> BrainProcess {
        let b = BrainProcess()
        b.install = BrainLaunch.Install(python: Self.venvPython, root: Self.root)
        b.logURL = scratchLog(name)
        b.baseEnvironment = ProcessInfo.processInfo.environment.filter { !$0.key.hasSuffix("_API_KEY") }
        return b
    }

    /// `ensure` calls back on the main queue; wait for it from any thread.
    func ensure(_ b: BrainProcess, url: String, spec: String, allowAlternate: Bool = false, keys: @escaping () -> [String: String]) -> BrainProcess.Outcome {
        let lock = NSLock()
        var out: BrainProcess.Outcome?
        b.ensure(brainURL: url, providerSpec: spec, allowAlternate: allowAlternate, keys: keys) { o in lock.withLock { out = o } }
        let deadline = Date().addingTimeInterval(30)
        while lock.withLock({ out }) == nil, Date() < deadline {
            if Thread.isMainThread { RunLoop.main.run(until: Date().addingTimeInterval(0.05)) } else { Thread.sleep(forTimeInterval: 0.02) }
        }
        return lock.withLock { out } ?? .failed("timeout")
    }

    func ensure(_ b: BrainProcess, port: Int, spec: String, keys: @escaping () -> [String: String]) -> BrainProcess.Outcome {
        ensure(b, url: "ws://127.0.0.1:\(port)/v1/session", spec: spec, keys: keys)
    }

    /// argv of a running process (KERN_PROCARGS2), what `ps` shows.
    func arguments(of pid: pid_t) -> [String] {
        var mib = [CTL_KERN, KERN_PROCARGS2, pid]
        var size = 0
        guard sysctl(&mib, 3, nil, &size, nil, 0) == 0 else { return [] }
        var buf = [UInt8](repeating: 0, count: size)
        guard sysctl(&mib, 3, &buf, &size, nil, 0) == 0, size > 4 else { return [] }
        let argc = Int(buf.withUnsafeBytes { $0.load(as: Int32.self) })
        let parts = buf[4..<size].split(separator: 0, omittingEmptySubsequences: true).map { String(decoding: $0, as: UTF8.self) }
        return Array(parts.dropFirst().prefix(argc))  // drop the exec path
    }

    /// A TCP listener standing in for a brain someone else started.
    func foreignListener(port: Int) -> Int32 {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        var yes: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(UInt16(port).bigEndian)
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        _ = withUnsafePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        listen(fd, 4)
        return fd
    }

    @Test func notInstalledSaysWhatToRun() {
        let b = BrainProcess()
        b.install = BrainLaunch.Install(python: "/nonexistent/python", root: "/nonexistent")
        b.bundlePath = "/nonexistent/app/build/Let it Cook.app"
        b.logURL = scratchLog("missing")
        #expect(b.start(host: "127.0.0.1", port: freePort(), providerSpec: "fake:demo", keys: [:])
            == .failed(BrainLaunch.notInstalledMessage))
        #expect(!b.running)
    }

    @Test func processLaunchFailureDoesNotQuoteTheExecutablePath() throws {
        let b = BrainProcess(), file = scratchLog("personal-name")
        try Data().write(to: file)
        defer { try? FileManager.default.removeItem(at: file) }
        b.install = .init(python: file.path)
        b.bundlePath = "/nonexistent/Let it Cook.app"
        b.logURL = scratchLog("permission")
        guard case .failed(let why) = b.start(host: "127.0.0.1", port: freePort(), providerSpec: "fake:demo", keys: [:])
        else { Issue.record("expected a failure"); return }
        #expect(!why.contains("personal-name") && why.contains("make app"))
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func ipv6LoopbackReusesTheSameReadyChild() throws {
        let b = repoBrain("ipv6"), url = "ws://[::1]:\(freePort(host: "::1"))/v1/session"
        defer { b.stop() }
        #expect(ensure(b, url: url, spec: "fake:demo", keys: { [:] }) == .started)
        let endpoint = try #require(URL(string: url))
        let own = try #require(b.ownerConnection(for: endpoint))
        #expect(own.url.absoluteString == url)
        #expect(ensure(b, url: url, spec: "fake:demo", keys: { [:] }) == .started)
        #expect(b.ownerToken(for: own.url) == own.token)
    }

    @MainActor @Test func closingDuringHandshakeReleasesTheConnection() async throws {
        let port = freePort(), listener = foreignListener(port: port)
        defer { close(listener) }
        weak var released: BrainConnection?
        autoreleasepool {
            let connection = BrainConnection(url: URL(string: "ws://127.0.0.1:\(port)")!)
            released = connection
            connection.connect()
            connection.close()
        }
        for _ in 0..<100 where released != nil { try await Task.sleep(for: .milliseconds(20)) }
        #expect(released == nil)
    }

    @Test func brainThatExitsIsExplained() {
        let b = BrainProcess()
        b.install = BrainLaunch.Install(python: "/usr/bin/false")
        b.bundlePath = "/nonexistent/app/build/Let it Cook.app"
        b.logURL = scratchLog("exits")
        b.startTimeout = 5
        guard case .failed(let why) = b.start(host: "127.0.0.1", port: freePort(), providerSpec: "fake:demo", keys: [:]) else {
            Issue.record("expected a failure")
            return
        }
        #expect(why.contains("brain.log") || why.hasPrefix("The brain stopped"))
        #expect(!b.running)
    }

    @Test func userRunBrainGetsNoKeys() {
        let b = BrainProcess()
        b.logURL = scratchLog("foreign")
        let port = freePort()
        let fd = foreignListener(port: port)
        defer { close(fd) }
        var asked = false
        #expect(ensure(b, port: port, spec: "openrouter:x/y", keys: { asked = true; return ["OPENROUTER_API_KEY": Self.syntheticKey] })
            == .alreadyRunning)
        #expect(!asked, "the Keychain must not even be read for a brain we did not start")
        #expect(!b.running && b.process == nil)
        // A remote brain: same.
        #expect(ensure(b, url: "wss://brain.example.com/v1/session", spec: "openrouter:x/y",
                       keys: { asked = true; return [:] }) == .alreadyRunning)
        #expect(!asked && b.process == nil)
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func aForeignSocketCannotSignalReadiness() {
        let b = repoBrain("occupied")
        let port = freePort(), fd = foreignListener(port: port)
        defer { close(fd); b.stop() }
        let result = b.start(host: "127.0.0.1", port: port, providerSpec: "fake:demo", keys: [:])
        guard case .failed(let why) = result else { Issue.record("foreign port passed as our service"); return }
        #expect(why.contains("Port \(port)") && !b.running)
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func aBusyDefaultPortUsesOnlyOurOwnChild() throws {
        let b = repoBrain("alternate")
        let port = freePort(), fd = foreignListener(port: port)
        defer { close(fd); b.stop() }
        let url = try #require(URL(string: "ws://localhost:\(port)/v1/session"))
        func connect() -> BrainProcess.Outcome {
            ensure(b, url: url.absoluteString, spec: "fake:demo", allowAlternate: true, keys: { [:] })
        }
        #expect(connect() == .started)
        let own = try #require(b.ownerConnection(for: url))
        let bound = try #require(own.url.port)
        #expect(bound != port && own.url.host == "127.0.0.1")
        #expect(b.movedNote?.contains(String(bound)) == true)
        #expect(b.logTail().contains("127.0.0.1:\(bound)/"))
        #expect(BrainProcess.listening(host: "127.0.0.1", port: bound))
        #expect(connect() == .started && b.ownerToken(for: url) == own.token)
        b.stop()
        #expect(b.ownerConnection(for: url) == nil && b.movedNote == nil)
        #expect(BrainProcess.listening(host: "127.0.0.1", port: port))
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func neverFollowsOrReadsAReplacedLog() throws {
        let b = repoBrain("linked"), other = scratchLog("other")
        let fm = FileManager.default
        defer { b.stop(); try? fm.removeItem(at: b.logURL); try? fm.removeItem(at: other) }
        try Data("untouched".utf8).write(to: other)
        try fm.createSymbolicLink(at: b.logURL, withDestinationURL: other)
        #expect(b.start(host: "127.0.0.1", port: freePort(), providerSpec: "fake:demo", keys: [:]) == .started)
        #expect(try Data(contentsOf: other) == Data("untouched".utf8))
        let tail = b.logTail()
        #expect(tail.contains("provider=fake:demo"))
        try fm.removeItem(at: b.logURL)
        try fm.createSymbolicLink(at: b.logURL, withDestinationURL: other)
        #expect(b.logTail(bytes: 32) == String(tail.suffix(32)))
        #expect(b.logTail(bytes: 0).isEmpty)
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func startsTheRepoBrainAndStopsIt() {
        let b = repoBrain("live")
        let port = freePort()
        let out = b.start(host: "127.0.0.1", port: port, providerSpec: "fake:demo", keys: ["OPENAI_API_KEY": ""])
        #expect(out == .started, "log: \(b.logTail())")
        #expect(b.running && b.spec == "fake:demo")
        #expect(BrainProcess.listening(host: "127.0.0.1", port: port))
        #expect(b.logTail().contains("provider=fake:demo"))
        b.stop()
        #expect(!b.running)
        Thread.sleep(forTimeInterval: 0.3)
        #expect(!BrainProcess.listening(host: "127.0.0.1", port: port))
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func keychainKeyReachesTheChildOnly() throws {
        let b = repoBrain("key")
        let port = freePort()
        // The injected reader stands in for the Keychain.
        let reader: (String) -> String? = { $0 == "OPENROUTER_API_KEY" ? Self.syntheticKey : nil }
        let accounts = BrainLaunch.brainKeyAccounts(provider: "OpenRouter", liveProvider: LiveProviders.appDefault)
        let out = ensure(b, port: port, spec: "openrouter:google/gemini-3.1-flash-lite",
                         keys: { KeychainStore.keys(for: accounts, read: reader) })
        #expect(out == .started, "log: \(b.logTail())")
        let pid = try #require(b.process?.processIdentifier)
        // The brain found the key in its environment and says so by name.
        let log = b.logTail()
        #expect(log.contains("uses OPENROUTER_API_KEY, from Let it Cook.app (Keychain)"), "log: \(log)")
        // Never in the log, never in ps-visible arguments.
        #expect(!log.contains(Self.syntheticKey))
        let argv = arguments(of: pid)
        #expect(argv.contains("serve") && !argv.joined(separator: " ").contains(Self.syntheticKey), "argv: \(argv)")
        let attrs = try FileManager.default.attributesOfItem(atPath: b.logURL.path)
        #expect((attrs[.posixPermissions] as? Int) == 0o600)
        b.stop()
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func ownerTokenGoesOnlyToTheBrainWeStarted() throws {
        let b = repoBrain("owner")
        let port = freePort()
        #expect(b.start(host: "127.0.0.1", port: port, providerSpec: "fake:demo", keys: [:]) == .started,
                "log: \(b.logTail())")
        let ours = try #require(URL(string: "ws://127.0.0.1:\(port)/v1/session"))
        let token = try #require(b.ownerToken(for: ours))
        #expect(token.count == 64)
        #expect(b.ownerToken(for: try #require(URL(string: "ws://localhost:\(port)/v1/session"))) == token)
        // The session goes to the literal address the brain bound, never a
        // name that could resolve to another listener (such as one on [::1]).
        let named = try #require(URL(string: "ws://localhost:\(port)/v1/session"))
        let own = try #require(b.ownerConnection(for: named))
        #expect(own.url.absoluteString == "ws://127.0.0.1:\(port)/v1/session" && own.token == token)
        let remote = try #require(URL(string: "ws://brain.example.com:\(port)/v1/session"))
        #expect(b.ownerConnection(for: remote) == nil)
        // Never for a remote brain or another port, never in argv or the log.
        #expect(b.ownerToken(for: try #require(URL(string: "ws://brain.example.com:\(port)/v1/session"))) == nil)
        #expect(b.ownerToken(for: try #require(URL(string: "ws://127.0.0.1:\(port + 1)/v1/session"))) == nil)
        let pid = try #require(b.process?.processIdentifier)
        #expect(!arguments(of: pid).joined(separator: " ").contains(token))
        #expect(!b.logTail().contains(token))
        b.stop()
        #expect(b.ownerToken(for: ours) == nil)  // the next brain gets a new one
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func changedKeyRestartsOurBrain() throws {
        let b = repoBrain("restart")
        let port = freePort()
        var key = "sk-or-v1-first-\(UUID().uuidString)"
        #expect(ensure(b, port: port, spec: "fake:demo", keys: { ["OPENROUTER_API_KEY": key] }) == .started)
        let first = try #require(b.process?.processIdentifier)
        #expect(ensure(b, port: port, spec: "fake:demo", keys: { ["OPENROUTER_API_KEY": key] }) == .started)
        #expect(b.process?.processIdentifier == first, "same key, same brain")
        key = "sk-or-v1-second-\(UUID().uuidString)"
        #expect(ensure(b, port: port, spec: "fake:demo", keys: { ["OPENROUTER_API_KEY": key] }) == .started)
        #expect(b.process?.processIdentifier != first, "a new key restarts the brain")
        b.stop()
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func voiceSettingsReachTheBrainAndRestartIt() throws {
        let b = repoBrain("voice")
        let port = freePort()
        let url = "ws://127.0.0.1:\(port)/v1/session"
        func go(_ v: BrainLaunch.Voice) -> BrainProcess.Outcome {
            let lock = NSLock()
            var out: BrainProcess.Outcome?
            b.ensure(brainURL: url, providerSpec: "fake:demo", arguments: v.serveArguments, keys: { [:] }) { o in
                lock.withLock { out = o }
            }
            let deadline = Date().addingTimeInterval(30)
            while lock.withLock({ out }) == nil, Date() < deadline {
                if Thread.isMainThread { RunLoop.main.run(until: Date().addingTimeInterval(0.05)) } else { Thread.sleep(forTimeInterval: 0.02) }
            }
            return lock.withLock { out } ?? .failed("timeout")
        }
        #expect(go(BrainLaunch.Voice(local: true, language: "es")) == .started, "log: \(b.logTail())")
        let first = try #require(b.process?.processIdentifier)
        let argv = arguments(of: first)
        #expect(Array(argv.suffix(4)) == ["--stt", "whisper-local", "--stt-language", "es"], "argv: \(argv)")
        let log = b.logTail()
        #expect(log.contains("audio stays on this Mac") && log.contains("Spanish"), "log: \(log)")
        #expect(go(BrainLaunch.Voice(local: true, language: "es")) == .started)
        #expect(b.process?.processIdentifier == first, "same settings, same brain")
        #expect(go(BrainLaunch.Voice(local: false, language: "es")) == .started)
        #expect(b.process?.processIdentifier != first, "a voice change restarts the brain")
        #expect(b.args == ["--stt-language", "es"])
        b.stop()
    }

    @Test(.enabled(if: BrainProcessTests.hasVenv)) func brainExitsWhenTheAppGoesAway() throws {
        let b = repoBrain("orphan")
        let port = freePort()
        #expect(b.start(host: "127.0.0.1", port: port, providerSpec: "fake:demo", keys: [:]) == .started)
        let p = try #require(b.process)
        b.simulateAppExit()  // what a crash or force quit does to the pipe
        let deadline = Date().addingTimeInterval(5)
        while p.isRunning, Date() < deadline { Thread.sleep(forTimeInterval: 0.05) }
        #expect(!p.isRunning, "an orphaned brain would keep stale keys and block the port")
        b.stop()
    }
}

/// Real Keychain round trip on a throwaway service. Opt in with
/// LET_IT_COOK_KEYCHAIN_TESTS=1 (it writes to the login Keychain, then deletes).
@Suite(.serialized) struct KeychainStoreTests {
    static var enabled: Bool { ProcessInfo.processInfo.environment["LET_IT_COOK_KEYCHAIN_TESTS"] == "1" }

    @Test(.enabled(if: KeychainStoreTests.enabled)) func roundTripOnATestService() {
        let saved = KeychainStore.service
        KeychainStore.service = "ai.letitcook.test.\(UUID().uuidString)"
        defer { KeychainStore.service = saved }
        let account = "OPENROUTER_API_KEY"
        #expect(!KeychainStore.has(account: account))
        #expect(KeychainStore.save("sk-or-v1-synthetic-roundtrip", account: account))
        #expect(KeychainStore.has(account: account))
        #expect(KeychainStore.keys(for: [account, "OPENAI_API_KEY"]) == [account: "sk-or-v1-synthetic-roundtrip"])
        #expect(KeychainStore.delete(account: account))
        #expect(!KeychainStore.has(account: account))
    }

    @Test func keysSkipsMissingAndEmpty() {
        let read: (String) -> String? = { ["A": "x", "B": ""][$0] }
        #expect(KeychainStore.keys(for: ["A", "B", "C"], read: read) == ["A": "x"])
    }
}
