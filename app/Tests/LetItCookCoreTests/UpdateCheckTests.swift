import Foundation
import Testing
@testable import LetItCookCore

@Suite struct UpdateCheckTests {
    typealias V = UpdateCheck.Version
    static let sha = String(repeating: "a", count: 64)

    static func json(_ status: String, version: String = "0.3.0", tag: String? = nil, path: String? = nil,
                     extra: String = "") -> Data {
        let t = tag ?? "v" + version
        var s = #"{"status":"\#(status)","current":"0.2.0","version":"\#(version)","tag":"\#(t)","#
            + #""notes_url":"https://github.com/o/letitcook/releases/tag/\#(t)","releases_url":"https://github.com/o/letitcook/releases","#
            + #""asset":{"name":"Let-it-Cook-macOS.dmg","size":123,"sha256":"\#(sha)","team_id":null,"publisher":null}"#
        if let path { s += #","path":"\#(path)""# }
        return Data((s + extra + "}").utf8)
    }

    // MARK: versions

    @Test func versionCompare() {
        #expect(V("0.10.0")! > V("0.9.9")!)
        #expect(V("1.0.0")! > V("0.99.99")!)
        #expect(V("0.2.1")! > V("0.2.0")!)
        #expect(V("0.2.0")! == V("0.2.0")!)
        for bad in ["0.2", "v0.2.0", "0.2.0-rc1", "01.2.3", "", "1.2.3.4", "a.b.c", "1..3", "1234567.0.0"] {
            #expect(V(bad) == nil, "\(bad)")
        }
        #expect(UpdateCheck.isNewer("0.3.0", than: "0.2.0"))
        #expect(!UpdateCheck.isNewer("0.2.0", than: "0.2.0"))  // never a reinstall
        #expect(!UpdateCheck.isNewer("0.1.9", than: "0.2.0"))  // never a downgrade
        #expect(!UpdateCheck.isNewer("garbage", than: "0.2.0"))
        #expect(!UpdateCheck.isNewer("0.3.0", than: "garbage"))
    }

    // MARK: decision table

    @Test func optInOffMeansNoAutomaticCheck() {
        let now = Date()
        #expect(!UpdateCheck.shouldCheck(.daily, dailyOptIn: false, lastCheck: nil, now: now))
        #expect(!UpdateCheck.shouldCheck(.daily, dailyOptIn: false, lastCheck: now.addingTimeInterval(-90 * 86400), now: now))
        #expect(UpdateCheck.shouldCheck(.user, dailyOptIn: false, lastCheck: now, now: now))  // a click always checks
    }

    @Test func dailyCheckAtMostOnceADay() {
        let now = Date()
        #expect(UpdateCheck.shouldCheck(.daily, dailyOptIn: true, lastCheck: nil, now: now))
        #expect(!UpdateCheck.shouldCheck(.daily, dailyOptIn: true, lastCheck: now.addingTimeInterval(-3600), now: now))
        #expect(UpdateCheck.shouldCheck(.daily, dailyOptIn: true, lastCheck: now.addingTimeInterval(-86400), now: now))
        #expect(UpdateCheck.shouldCheck(.daily, dailyOptIn: true, lastCheck: now.addingTimeInterval(3600), now: now))  // clock went back
    }

    @Test func dailyCheckNeverDownloadsOnItsOwn() {
        let offer = UpdateCheck.parse(Self.json("available"), current: "0.2.0")
        #expect(UpdateCheck.next(after: offer, trigger: .daily) == .notifyOnly)
        #expect(UpdateCheck.next(after: offer, trigger: .user) == .askToDownload)
        #expect(UpdateCheck.next(after: .upToDate("up"), trigger: .daily) == .stayQuiet)
        #expect(UpdateCheck.next(after: .failed("x", releases: nil), trigger: .daily) == .stayQuiet)
        #expect(UpdateCheck.next(after: .upToDate("up"), trigger: .user) == .tellUser("up"))
        #expect(UpdateCheck.next(after: .failed("no net", releases: nil), trigger: .user) == .tellUser("no net"))
    }

    @Test func sessionActiveMeansInstallWaits() {
        #expect(UpdateCheck.installGate(taskRunning: true) == .waitForTask(UpdateCheck.stopTaskFirst))
        #expect(UpdateCheck.installGate(taskRunning: false) == .ready)
        #expect(UpdateCheck.stopTaskFirst.hasPrefix("Stop the current task first"))
    }

    // MARK: parsing

    @Test func parsesAvailableAndDownloaded() {
        guard case .available(let o) = UpdateCheck.parse(Self.json("available"), current: "0.2.0") else {
            Issue.record("expected available"); return
        }
        #expect(o.version == "0.3.0" && o.tag == "v0.3.0" && o.asset.size == 123 && o.asset.teamID == nil)
        #expect(o.releasesURL?.absoluteString == "https://github.com/o/letitcook/releases")
        let d = UpdateCheck.parse(Self.json("downloaded", path: "/p/Updates/Let-it-Cook-macOS.dmg"), current: "0.2.0")
        guard case .downloaded(let o2) = d else { Issue.record("expected downloaded"); return }
        #expect(o2.path == "/p/Updates/Let-it-Cook-macOS.dmg")
    }

    @Test func parsesOtherStatuses() {
        let up = Data(#"{"status":"up_to_date","message":"Let it Cook is up to date."}"#.utf8)
        #expect(UpdateCheck.parse(up, current: "0.2.0") == .upToDate("Let it Cook is up to date."))
        let err = Data(#"{"status":"error","error":"The update is not signed by Let it Cook's update key, so it was refused."}"#.utf8)
        #expect(UpdateCheck.parse(err, current: "0.2.0")
            == .failed("The update is not signed by Let it Cook's update key, so it was refused.", releases: nil))
        let nokey = Data(#"{"status":"no_key","message":"m","releases_url":"https://github.com/o/letitcook/releases"}"#.utf8)
        #expect(UpdateCheck.parse(nokey, current: "0.2.0") == .noKey("m", releasesURL: URL(string: "https://github.com/o/letitcook/releases")))
        let nobuild = Data(#"{"status":"no_build","message":"none"}"#.utf8)
        #expect(UpdateCheck.parse(nobuild, current: "0.2.0") == .noBuild("none"))
    }

    @Test func parseFailuresArePlain() {
        let bad: [Data] = [
            Data(), Data("not json".utf8), Data("{}".utf8), Data(#"{"status":"surprise"}"#.utf8),
            Data(#"{"status":"available"}"#.utf8),  // no version or asset
            Self.json("available", tag: "v9.9.9"),  // tag does not match version
            Self.json("downloaded"),  // downloaded without a path
            Self.json("downloaded", path: "relative/x.dmg"),
            Data(#"{"status":"available","version":"0.3.0","tag":"v0.3.0","asset":{"name":"x","size":0,"sha256":"ab"}}"#.utf8),
        ]
        for d in bad {
            #expect(UpdateCheck.parse(d, current: "0.2.0") == .failed(UpdateCheck.unreadable, releases: nil) || UpdateCheck.parse(d, current: "0.2.0") == .failed(UpdateCheck.unreadable, releases: URL(string: "https://github.com/o/letitcook/releases")),
                    "\(String(decoding: d, as: UTF8.self))")
        }
    }

    @Test func refusesOfferThatIsNotNewer() {
        for v in ["0.2.0", "0.1.0"] {
            guard case .failed(let why, _) = UpdateCheck.parse(Self.json("available", version: v), current: "0.2.0") else {
                Issue.record("expected refusal for \(v)"); continue
            }
            #expect(why.contains("not be newer"))
        }
    }

    @Test func lastJSONLineWins() {
        var d = Data("note: update feed is the local test feed\n".utf8)
        d.append(Self.json("available"))
        if case .available = UpdateCheck.parse(d, current: "0.2.0") {} else { Issue.record("expected available") }
    }

    @Test func progressLines() {
        let p = UpdateCheck.progress(#"{"progress": 50, "total": 200}"#)
        #expect(p?.done == 50 && p?.total == 200)
        #expect(UpdateCheck.progress("note: x") == nil)
        #expect(UpdateCheck.progress(#"{"progress": 1, "total": 0}"#) == nil)
    }

    // MARK: commands

    @Test func argumentsAndInterpreter() throws {
        #expect(UpdateCheck.checkArguments(current: "0.2.0")
            == ["-m", "letitcook.cli", "update", "check", "--json", "--current", "0.2.0", "--platform", "macos-arm64"])
        #expect(UpdateCheck.downloadArguments(current: "0.2.0", to: "/p/Updates").suffix(2) == ["--to", "/p/Updates"])
        let bundle = "/Applications/Let it Cook.app"
        let bundled = try BrainLaunch.pythonCommand(UpdateCheck.module, install: nil, bundlePath: bundle, uvCandidates: [],
                                                    exists: { $0 == BrainLaunch.bundledPython(bundlePath: bundle) })
        let r = UpdateCheck.Runner(command: bundled, environment: [:])
        #expect(r.prefix == ["-I", "-B", "-u"])
        let venv = try BrainLaunch.pythonCommand(UpdateCheck.module, install: .init(python: "/r/.venv/bin/python", root: "/r"),
                                                 bundlePath: bundle, uvCandidates: [],
                                                 exists: { ["/r/.venv/bin/python", "/r/pyproject.toml"].contains($0) })
        #expect(UpdateCheck.Runner(command: venv, environment: [:]).prefix == ["-I"])
    }

    @Test func runnerReadsJSONAndProgressFromAProcess() throws {
        // /bin/sh stands in for the brain: one progress line on stderr, the answer on stdout.
        let script = #"printf '{"progress": 5, "total": 10}\n' >&2; printf '%s\n' "$1""#
        let r = UpdateCheck.Runner(executable: "/bin/sh", prefix: ["-c", script, "sh"], environment: [:])
        var seen: [Int64] = []
        let lock = NSLock()
        let out = r.run([String(decoding: Self.json("available"), as: UTF8.self)], timeout: 10) { d, _ in
            lock.lock(); seen.append(d); lock.unlock()
        }
        let data = try #require(out)
        if case .available = UpdateCheck.parse(data, current: "0.2.0") {} else { Issue.record("expected available") }
        lock.lock(); defer { lock.unlock() }
        #expect(seen == [5])
    }

    @Test func runnerTimesOut() {
        let r = UpdateCheck.Runner(executable: "/bin/sleep", prefix: [], environment: [:])
        #expect(r.run(["5"], timeout: 0.3) == nil)
    }

    @Test func aChildIgnoringTerminationCannotHoldTheUpdateOpen() {
        let r = UpdateCheck.Runner(executable: "/bin/sh", prefix: ["-c"], environment: [:])
        let start = ContinuousClock.now
        #expect(r.run(["trap '' TERM; exec /bin/sleep 2"], timeout: 0.2) == nil)
        #expect(start.duration(to: .now) < .seconds(1.6))
    }

    @Test func aFailedCommandCannotReportASuccessfulUpdate() {
        let script = #"printf '{"status":"up_to_date"}\n'; exit 1"#
        let r = UpdateCheck.Runner(executable: "/bin/sh", prefix: ["-c", script], environment: [:])
        guard case .failed = r.check(current: "0.2.0") else { Issue.record("Failed command accepted"); return }
    }

    @Test func aNonzeroExitCanStillExplainAnUpdateFailure() {
        let script = #"echo '{"status":"error","error":"Not enough space"}'; exit 1"#
        let r = UpdateCheck.Runner(executable: "/bin/sh", prefix: ["-c", script], environment: [:])
        #expect(r.check(current: "0.2.0") == .failed("Not enough space", releases: nil))
    }

    @Test func progressAndOutputDrainTogetherThroughAnUnterminatedLastLine() {
        let script = #"""
        i=0
        while [ "$i" -lt 1200 ]; do
            printf 'abcdefghijklmnopqrstuvwx\n'
            printf '{"progress":%d,"total":1200}\n' "$i" >&2
            i=$((i+1))
        done
        printf '{"progress":1200,"total":1200}' >&2
        """#
        let r = UpdateCheck.Runner(executable: "/bin/sh", prefix: ["-c", script], environment: [:])
        var seen = [Int64]()
        let out = r.run([], timeout: 5) { n, _ in seen.append(n) }
        #expect(out == Data(String(repeating: "abcdefghijklmnopqrstuvwx\n", count: 1200).utf8))
        #expect(seen == Array(0...Int64(1200)))
    }

    @Test func cancelledToolsCannotProduceAResultEvenIfTheyIgnoreTermination() {
        let p = ToolOutput("/bin/sh", ["-c", "trap '' TERM; echo progress; exec /bin/sleep 2"])
        let before = ContinuousClock.now
        let result = p.run(timeout: 4, linesOnStdout: true) { _ in p.cancel() }
        #expect(result == nil && before.duration(to: .now) < .seconds(1.6))
    }

    @Test func cancellingProgressDiscardsLinesAlreadyInThePipe() {
        let p = ToolOutput("/bin/sh", ["-c", #"printf 'progress\nlate\n'"#])
        var seen = [String]()
        let result = p.run(timeout: 4, linesOnStdout: true) { seen.append($0); p.cancel() }
        #expect(result == nil && seen == ["progress"])
    }

    @Test func cancellationDoesNotWaitForAnInheritedPipe() {
        let p = ToolOutput("/bin/sh", ["-c", "trap '' TERM; /bin/sleep 2 & echo progress; wait"])
        let before = ContinuousClock.now
        let result = p.run(timeout: 4, linesOnStdout: true) { _ in
            // Parallel process probes can occupy the entire global queue.
            // Issue cancellation from an independent thread while poll is waiting.
            Thread.detachNewThread {
                Thread.sleep(forTimeInterval: 0.05)
                p.cancel()
            }
        }
        #expect(result == nil && before.duration(to: .now) < .seconds(1.6))
    }

    @Test func aLargeToolResponseIsRefused() {
        let p = ToolOutput("/usr/bin/head", ["-c", "1048577", "/dev/zero"])
        #expect(p.run(timeout: 4) == nil)
    }
}
