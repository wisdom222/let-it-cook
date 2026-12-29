import CoreGraphics
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

/// Instant commands and pointer tolerance on the client. Offline: nothing is
/// opened, posted or captured (`performOpen` is replaced).
@Suite struct InstantClientTests {
    final class Opens { var calls: [(OpenTarget, Bool)] = [] }

    func executor(_ mode: InputMode, target: String? = nil, opens: Opens) -> Executor {
        let e = Executor(mode: mode, targetApp: target, poster: RecordingPoster())
        e.frontmostPID = { 3131 }
        e.preferAX = false
        e.resolveOpen = { name in
            switch name.lowercased() {
            case "safari": return .app(path: "/Applications/Safari.app")
            case "fixtureapp": return .app(path: "/tmp/FixtureApp.app")
            case "downloads": return .folder(path: "/Homes/me/Downloads")
            default: return nil
            }
        }
        e.performOpen = { t, activate in
            opens.calls.append((t, activate))
            return nil
        }
        return e
    }

    @MainActor @Test func activatingAnAppRequiresUnrestrictedDriveWithConsentAndAnOwner() {
        var cfg = SessionConfig()
        func enabled() -> Bool { ClientSession(config: cfg).capabilities.contains("open.active") }
        cfg.mode = .drive
        cfg.captureMode = .screen
        #expect(!enabled())
        cfg.driveConsent = true
        #expect(!enabled())
        cfg.ownerToken = ""
        #expect(!enabled())
        cfg.ownerToken = "fixture"
        #expect(enabled())
        cfg.driveConsent = false
        #expect(!enabled())
        cfg.driveConsent = true
        cfg.targetApp = "FixtureApp"
        #expect(!enabled())
        cfg.targetApp = nil
        cfg.captureMode = .app
        #expect(!enabled())
        cfg.captureMode = .screen
        for mode in InputMode.allCases where mode != .drive {
            cfg.mode = mode
            #expect(!enabled())
        }
    }

    @MainActor @Test func aSiteSearchRequiresAnOwnerAndAnUnsharedConfirmationPill() {
        let overlay = OverlayController()
        var cfg = SessionConfig()
        cfg.mode = .background
        cfg.captureMode = .screen
        cfg.autoConfirm = true
        func enabled() -> Bool { ClientSession(config: cfg, overlay: overlay).capabilities.contains("search.site") }
        #expect(!enabled())
        cfg.ownerToken = "fixture"
        #expect(enabled())
        #expect(!ClientSession(config: cfg).capabilities.contains("search.site"))
        cfg.capture.includeOwnWindows = true
        #expect(!enabled())
        cfg.capture.includeOwnWindows = false
        cfg.targetApp = "Safari"
        #expect(!enabled())
        cfg.targetApp = nil
        cfg.mode = .guide
        #expect(!enabled())
        cfg.mode = .drive
        #expect(!enabled())
        cfg.driveConsent = true
        #expect(enabled())
    }

    @Test func workspaceReplyMustMatchTheBundleAndReachTheFront() {
        let e = executor(.drive, opens: Opens())
        let path = "/Applications/Fixture.app"
        let url = URL(fileURLWithPath: path)
        e.launchWait = 0
        for pid in [0, -1, e.ownPID, 4242] {
            #expect(!e.confirmLaunch(path: path, bundle: url, pid: pid, activate: true))
        }
        #expect(!e.confirmLaunch(path: path, bundle: nil, pid: 3131, activate: true))
        #expect(!e.confirmLaunch(path: "/Applications/Other.app", bundle: url, pid: 3131, activate: true))
        var checks = 0
        e.frontmostPID = { checks += 1; return checks == 1 ? 3131 : 4242 }
        e.launchWait = 1
        #expect(e.confirmLaunch(path: path, bundle: url, pid: 4242, activate: true))
        #expect(checks == 2)
        checks = 0
        e.interruption = { checks == 1 ? .stopping : nil }
        #expect(!e.confirmLaunch(path: path, bundle: url, pid: 4242, activate: true))
        #expect(checks == 1 && e.postedCount == 0)
    }

    @Test func backgroundLaunchVerifiesBindingWithoutTakingFocus() {
        let e = executor(.background, opens: Opens())
        let path = "/Applications/Fixture.app"
        e.frontmostPID = { Issue.record("Background should never wait for the foreground"); return nil }
        func verified() -> Bool {
            e.confirmLaunch(path: path, bundle: URL(fileURLWithPath: path), pid: 4242, activate: false)
        }
        #expect(verified())
        e.boundTarget = { nil }
        #expect(!verified())
        e.targetAlive = { _ in true }
        e.boundTarget = { ProcessIdentity(pid: 4343, startSec: 1, startUsec: 0) }
        #expect(!verified())
        e.boundTarget = { ProcessIdentity(pid: 4242, startSec: 1, startUsec: 0) }
        #expect(verified())
        e.targetAlive = { _ in false }
        #expect(!verified())
    }

    @Test func webAndDraftUseOnlyTheWorkspace() throws {
        let opens = Opens()
        for (address, kind) in [("https://example.com", "url"), ("http://example.com/a", "url"),
                                ("mailto:a@example.com?subject=Hi%20there", "draft")] {
            let url = try #require(URL(string: address))
            let count = opens.calls.count
            let dry = executor(.dryRun, opens: opens).execute(.open(target: address), mapping: nil)
            #expect(dry.ok && dry.observed["open"] == kind && opens.calls.count == count)
            let guide = executor(.guide, opens: opens).execute(.open(target: address), mapping: nil)
            #expect(!guide.ok && opens.calls.count == count)
            let drive = executor(.drive, opens: opens)
            let result = drive.execute(.open(target: address), mapping: nil)
            #expect(result.ok && opens.calls.count == count + 1 && drive.postedCount == 0)
            #expect(result.observed["destination"] == nil)  // Workspace delivery alone cannot prove navigation.
            #expect(!String(describing: result.observed).contains(address))
            #expect(dry.observed["destination"] == nil)
            #expect(opens.calls.last?.0 == .link(url: url, browser: nil))
            #expect(opens.calls.last?.1 == true)
        }
    }

    @Test func settingsOnlyOpenFixedPagesAndRequireTheirExactTitle() throws {
        let opens = Opens()
        let dry = executor(.dryRun, opens: opens)
        let drive = executor(.drive, opens: opens)
        let titles = ["Accessibility": "辅助功能", "Appearance": "外觀", "Bluetooth": "藍牙", "Displays": "显示器",
                      "Keyboard": "鍵盤", "Mouse": "鼠标", "Notifications": "通知", "Privacy & Security": "隱私權與安全性",
                      "Sound": "声音", "Trackpad": "觸控式軌跡板", "Wallpaper": "背景圖片", "Wi-Fi": "Wi‑Fi"]
        var addresses = Set<URL>()
        for (name, title) in titles {
            let request = name + " Settings"
            let pane = try #require(SettingsPane(request))
            #expect(pane.matches(name) && pane.matches(title))
            #expect(!pane.matches("System Settings") && !pane.matches(title + " — other"))
            #expect(pane.url.scheme == "x-apple.systempreferences" && pane.url.query == nil && pane.url.fragment == nil)
            addresses.insert(pane.url)
            #expect(dry.open(request, settings: true).observed == ["open": "settings"])
            #expect(drive.open(pane.url.absoluteString).error == "open_scheme_refused")
        }
        #expect(addresses.count == 12)
        for other in ["Bluetooth", "Bluetooth Settings?toggle", "Passwords Settings", "Safari", "Downloads", "https://example.org",
                      "x-apple.systempreferences:com.apple.BluetoothSettings"] {
            #expect(!drive.open(other, settings: true).ok)
        }
        #expect(!executor(.guide, opens: opens).open("Sound Settings", settings: true).ok)
        #expect(!executor(.background, target: "Notes", opens: opens).open("Sound Settings", settings: true).ok)
        #expect(opens.calls.isEmpty)
    }

    @Test func destinationComparesTheWholeAddressAndOnlyUsesNativeWindowMetadata() throws {
        let target = try #require(WebDestination("https://example.org/docs%2Ffaq?q=a+b#top"))
        let equivalent = "HTTPS://EXAMPLE.ORG:443/docs%2Ffaq?q=a+b#top"
        #expect(WebDestination(equivalent) == target)
        #expect(WebDestination("http://Example.org:80") == WebDestination("http://example.org/"))
        #expect(WebDestination("https://example.org") == WebDestination("https://example.org/"))
        let loopback = try #require(WebDestination("https://[::1]/docs:3?q=a:b"))
        #expect(WebDestination("https://[::1]:443/docs:3?q=a:b") == loopback)
        for invalid in ["", "file:///tmp/x", "mailto:a@example.org", "no host", "https://", "https://x@example.org",
                        "https://example.org:0/", "https://example.org/%00", "https://example.org/%zz"] {
            #expect(WebDestination(invalid) == nil)
        }
        var fields: AXNode.Attributes = ["AXRole": "AXWindow" as NSString, "AXSubrole": "AXStandardWindow" as NSString,
                                         "AXModal": false as NSNumber, "AXMinimized": false as NSNumber,
                                         "AXTitle": equivalent as NSString, "AXValue": equivalent as NSString]
        #expect(!target.matches(fields))
        fields["AXDocument"] = equivalent as NSString
        #expect(target.matches(fields))
        fields["AXURL"] = URL(string: equivalent)! as NSURL
        #expect(target.matches(fields))
        for changed in ["http://example.org/docs%2Ffaq?q=a+b#top", "https://example.org:8443/docs%2Ffaq?q=a+b#top",
                        "https://example.org.evil.test/docs%2Ffaq?q=a+b#top", "https://example.org/docs/faq?q=a+b#top",
                        "https://example.org/docs%2Ffaq?q=a%20b#top", "https://example.org/docs%2Ffaq?q=a+b#TOP",
                        "https://example.org/DOCS%2Ffaq?q=a+b#top", "https://example.org/docs%2Ffaq?q=a+b"] {
            #expect(WebDestination(changed) != target)
            #expect(!target.matches(fields.merging(["AXDocument": changed as NSString]) { $1 }))
        }
        for (key, bad) in [("AXModal", true), ("AXMinimized", true), ("AXHidden", true), ("AXProtectedContent", true),
                           ("AXRole", "AXWebArea"), ("AXSubrole", "AXDialog"), ("AXDocument", 77)] as [(String, Any)] {
            #expect(!target.matches(fields.merging([key: bad as AnyObject]) { $1 }))
        }
        fields.removeValue(forKey: "AXDocument")
        #expect(target.matches(fields))
    }

    @Test func pageNeedsALoadedVisibleWebAreaAndANativeURL() throws {
        let url = try #require(URL(string: "https://example.org/path"))
        let target = try #require(WebDestination(url.absoluteString))
        let page: AXNode.Attributes = ["AXRole": "AXWebArea" as NSString, "AXLoaded": true as NSNumber, "AXURL": url as NSURL]
        #expect(target.matchesPage(page))
        #expect(!target.matchesPage(page.filter { $0.key != "AXLoaded" }))
        for (key, bad) in [("AXElementBusy", true), ("AXHidden", true), ("AXProtectedContent", true), ("AXLoaded", false),
                           ("AXLoaded", 1), ("AXRole", "AXLink"), ("AXURL", url.absoluteString), ("AXURL", url.appendingPathComponent("q"))]
            as [(String, Any)] {
            #expect(!target.matchesPage(page.merging([key: bad as AnyObject]) { $1 }))
        }
    }

    @Test func backgroundLinksRouteToTheHandlerWithoutActivatingIt() {
        let opens = Opens()
        let e = executor(.background, opens: opens)
        e.defaultHandler = { _ in URL(fileURLWithPath: "/Applications/Browser.app") }
        e.runningPID = { $0 == "/Applications/Browser.app" ? 4242 : nil }
        #expect(e.execute(.open(target: "https://example.com"), mapping: nil).ok)
        #expect(e.lastPID == 4242 && opens.calls.first?.1 == false)
    }

    @Test func privateLinksRequireTheBoundBrowser() throws {
        let opens = Opens()
        let e = executor(.drive, target: "Test Browser", opens: opens)
        let url = try #require(URL(string: "https://example.com"))
        let command = Command.open(target: url.absoluteString)
        let browser = URL(fileURLWithPath: "/Applications/Test Browser.app")
        e.boundTarget = { nil }
        e.browserURL = { pid in pid == 4242 ? browser : nil }
        #expect(e.execute(command, mapping: nil).error == "off_target_app")
        e.boundTarget = { ProcessIdentity(pid: 4242, startSec: 1, startUsec: 1) }
        e.targetAlive = { _ in false }
        #expect(e.execute(command, mapping: nil).error == "off_target_app")
        e.targetAlive = { _ in true }
        #expect(e.execute(.open(target: "mailto:a@example.com"), mapping: nil).error == "off_target_app")
        #expect(opens.calls.isEmpty)
        #expect(e.execute(command, mapping: nil).ok)
        #expect(opens.calls.first?.0 == .link(url: url, browser: browser))
    }

    @Test func webRegistrationMatchesSystemAliasesAndRequiresBothSchemes() throws {
        let fm = FileManager.default
        let dir = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let app = dir.appendingPathComponent("System/Browser.app")
        let alias = dir.appendingPathComponent("Browser.app")
        let copy = dir.appendingPathComponent("Other/Browser.app")
        defer { try? fm.removeItem(at: dir) }
        try fm.createDirectory(at: app, withIntermediateDirectories: true)
        try fm.createDirectory(at: copy, withIntermediateDirectories: true)
        try fm.createSymbolicLink(at: alias, withDestinationURL: app)
        let e = executor(.drive, opens: Opens())
        #expect(e.confirmLaunch(path: alias.path, bundle: app, pid: 3131, activate: true))
        #expect(!e.confirmLaunch(path: alias.path, bundle: copy, pid: 3131, activate: true))
        #expect(Executor.registeredBrowser(alias) { _ in [app] }?.path == app.resolvingSymlinksInPath().path)
        #expect(Executor.registeredBrowser(app) { _ in [alias] } != nil)
        #expect(Executor.registeredBrowser(app) { _ in [copy] } == nil)
        for scheme in ["http", "https"] {
            #expect(Executor.registeredBrowser(app) { $0.scheme == scheme ? [app] : [copy] } == nil)
        }
    }

    @Test func invalidLinksNeverReachTheWorkspace() {
        let opens = Opens()
        let e = executor(.drive, opens: opens)
        for address in ["file:///tmp/test", "custom:hello", "ftp://example.com"] {
            #expect(e.execute(.open(target: address), mapping: nil).error == "open_scheme_refused")
        }
        for address in ["https:///missing", "http://user@example.com", "mailto:a@example.com?attach=example",
                        "https://example.org:/account", "https://example.org:999999999999999999999999/", "https://[::1]:/",
                        "mailto:a@example.com?subject=x%0Aheader", "https://example.com/%00"] {
            #expect(e.execute(.open(target: address), mapping: nil).error == "open_invalid_url", "\(address)")
        }
        #expect(opens.calls.isEmpty)
    }

    /// Release-lead check (#134): only http, https and mailto reach the
    /// workspace. Anything that names another handler, a file or a script is
    /// refused here too, whatever the brain sent, in every acting mode.
    @Test func mustDenySchemesNeverReachTheWorkspace() {
        let opens = Opens()
        let refused = [
            "file:///Applications/Calculator.app", "FILE:///etc/passwd", "javascript:alert(1)",
            "JavaScript:alert(document.cookie)", "data:text/html,hello", "vbscript:msgbox(1)",
            "ssh://user@example.org", "smb://server/share", "afp://server/share", "vnc://example.org",
            "tel:+15555550100", "facetime:someone@example.org",
            "x-apple.systempreferences:com.apple.preference.security", "itms-apps://apps.apple.com/app/id1",
            "vscode://file/tmp/run.sh", "shortcuts://run-shortcut?name=Anything", "terminal:ls",
        ]
        for mode in [InputMode.drive, .background] {
            let e = executor(mode, opens: opens)
            for address in refused {
                #expect(e.execute(.open(target: address), mapping: nil).error == "open_scheme_refused", "\(address)")
            }
            for address in ["mailto:a@example.org?cc=b@example.org", "mailto:a@example.org,b@example.org",
                            "https://example.org/%E2%80%AEfdp.exe", "https://user:secret@example.org"] {
                #expect(e.execute(.open(target: address), mapping: nil).error == "open_invalid_url", "\(address)")
            }
        }
        #expect(opens.calls.isEmpty)
    }

    @Test func openFollowsTheMode() {
        let opens = Opens()
        // Dry-run resolves and reports, opens nothing.
        var out = executor(.dryRun, opens: opens).execute(.open(target: "Safari"), mapping: nil)
        #expect(out.ok && out.via == "dry-run" && out.observed["open"] == "app" && out.planned.isEmpty)
        #expect(opens.calls.isEmpty)
        // Background opens without bringing it forward; drive brings it forward.
        out = executor(.background, opens: opens).execute(.open(target: "Safari"), mapping: nil)
        #expect(out.ok && out.via == "workspace")
        out = executor(.drive, opens: opens).execute(.open(target: "downloads"), mapping: nil)
        #expect(out.ok && out.observed["open"] == "folder")
        #expect(opens.calls.map(\.1) == [false, true])
        // Not found, in every mode, and no event is ever posted (Guide refuses
        // before it even looks the name up).
        for mode in InputMode.allCases {
            let e = executor(mode, opens: opens)
            let miss = e.execute(.open(target: "Nonexistent"), mapping: nil)
            #expect(!miss.ok && miss.error == (mode == .guide ? Executor.guideRefusal : "open_not_found") && e.postedCount == 0)
        }
        #expect(opens.calls.count == 2)
    }

    /// Background mode stopped on step 1 with `no_target_app`: `open "Safari"`
    /// opened it without bringing it forward, and the next key had nowhere to
    /// go. The app just opened now receives keys and typing.
    @Test func afterABackgroundOpenKeysGoToThatApp() {
        let opens = Opens()
        let e = executor(.background, opens: opens)
        e.runningPID = { $0 == "/Applications/Safari.app" ? 4242 : nil }
        #expect(e.lastPID == nil)
        #expect(e.execute(.open(target: "Safari"), mapping: nil).ok)
        #expect(e.lastPID == 4242 && e.targetPID(at: nil) == 4242)
        // A folder opens in Finder and names no app to type into.
        #expect(e.execute(.open(target: "downloads"), mapping: nil).ok)
        #expect(e.lastPID == 4242)
        // A cold launch must not inherit the old recipient.
        var checks = 0
        e.runningPID = { path in
            checks += 1
            return path.hasSuffix("/FixtureApp.app") && checks >= 3 ? 7878 : nil
        }
        #expect(e.execute(.open(target: "FixtureApp"), mapping: nil).ok && e.lastPID == nil)
        // Publishing client state on the main thread must never wait for a launch.
        #expect(e.targetPID(at: nil) == nil && checks == 1)
        #expect(e.execute(.press(keys: ["cmd", "l"]), mapping: nil).ok)
        #expect(e.lastPID == 7878 && e.postedCount > 0)
        #expect((e.poster as? RecordingPoster)?.log.allSatisfy { $0.1 == .process(7878) } == true)
        e.runningPID = { _ in 7879 }
        #expect(e.targetPID(at: nil) == nil)  // a new process is not the one we opened
        // Dry-run and drive never retarget this way.
        for mode in [InputMode.dryRun, .drive] {
            let other = executor(mode, opens: opens)
            other.runningPID = { _ in 4242 }
            #expect(other.execute(.open(target: "Safari"), mapping: nil).ok && other.lastPID == nil)
        }
    }

    @Test func interruptedLaunchNeverFallsBackToThePreviousAppOrFrontWindow() {
        let e = executor(.background, opens: Opens())
        e.runningPID = { _ in 4242 }
        #expect(e.execute(.open(target: "Safari"), mapping: nil).ok)
        var attempts = 0
        e.runningPID = { _ in attempts += 1; return nil }
        #expect(e.execute(.open(target: "FixtureApp"), mapping: nil).ok)
        e.interruption = { attempts > 1 ? .stopping : nil }
        #expect(!e.execute(.type(text: "draft"), mapping: nil).ok && attempts == 2)
        #expect(e.lastPID == nil && e.postedCount == 0)
        e.interruption = { nil }
        e.runningPID = { _ in 7878 }
        #expect(e.execute(.press(keys: ["tab"]), mapping: nil).ok && e.lastPID == 7878)
    }

    @Test func unresolvedOpenNeverTypesIntoTheForeground() {
        let e = executor(.background, opens: Opens())
        e.launchWait = 0
        #expect(e.targetPID(at: nil) == 3131)
        for invalid in [nil, 0, -1, e.ownPID] {
            e.runningPID = { _ in invalid }
            #expect(e.execute(.open(target: "FixtureApp"), mapping: nil).ok)
            #expect(e.execute(.type(text: "draft"), mapping: nil).error == "no_target_app")
            #expect(e.targetPID(at: nil) == nil && e.lastPID == nil && e.postedCount == 0)
        }
        e.runningPID = { _ in 4242 }
        e.performOpen = { _, _ in "open_timeout" }
        #expect(!e.execute(.open(target: "FixtureApp"), mapping: nil).ok)
        #expect(!e.execute(.press(keys: ["tab"]), mapping: nil).ok && e.postedCount == 0)
    }

    @Test func aLaunchCannotMoveHeldKeysOrSplitAChordAcrossApps() {
        let opens = Opens()
        let e = executor(.background, opens: opens)
        e.runningPID = { _ in 4242 }
        #expect(e.execute(.open(target: "FixtureApp"), mapping: nil).ok)
        #expect(e.execute(.hold(key: "shift"), mapping: nil).ok)
        #expect(e.execute(.open(target: "Safari"), mapping: nil).error == "target_changed")
        #expect(e.held.isEmpty && e.lastPID == 4242 && opens.calls.count == 1)
        var checks = 0
        e.runningPID = { _ in checks += 1; return checks <= 2 ? 4242 : 7878 }
        #expect(e.execute(.press(keys: ["cmd", "l"]), mapping: nil).error == "target_changed")
        let log = (e.poster as? RecordingPoster)?.log ?? []
        #expect(e.held.isEmpty && log.compactMap { $0.0.key } == ["shift", "shift", "cmd", "cmd"])
        #expect(log.allSatisfy { $0.1 == .process(4242) })
    }

    @Test func missingLinkHandlerCannotUseAnUnrelatedTarget() {
        let e = executor(.background, opens: Opens())
        e.runningPID = { _ in 4242 }
        #expect(e.execute(.open(target: "Safari"), mapping: nil).ok)
        e.defaultHandler = { _ in nil }
        #expect(e.execute(.open(target: "https://example.com"), mapping: nil).ok)
        #expect(e.targetPID(at: nil) == nil)
        #expect(e.lastPID == nil && e.postedCount == 0)
    }

    /// Demo parity: "take a screenshot of just the board, now paste that under
    /// the poem". `copy X Y W H` puts the picture the brain cut from the frame
    /// on the clipboard; nothing else is posted.
    @Test func copyPutsThePictureOnTheClipboardOnlyWhenActing() {
        let png = Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3])
        #expect(CommandParser.parse("copy 10 20 300 200", width: 1280, height: 800)?.command == .copyRegion(x: 10, y: 20, w: 300, h: 200))
        for bad in ["copy 10 20 4 200", "copy 10 20", "copy 5000 20 300 200"] {
            #expect(CommandParser.parse(bad, width: 1280, height: 800)?.command == nil, "\(bad)")
        }
        let cmd = Command.copyRegion(x: 10, y: 20, w: 300, h: 200)
        #expect(cmd.isMutating && !cmd.isGuideSafe && !cmd.isShow && cmd.point == nil)
        for mode in InputMode.allCases {
            let e = Executor(mode: mode, targetApp: nil)
            var written: [Data] = []
            e.writeClipboard = { written.append($0); return true }
            let out = e.copyPicture(png)
            switch mode {
            case .guide:
                #expect(!out.ok && out.error == Executor.guideRefusal && written.isEmpty)
            case .dryRun:
                #expect(out.ok && out.via == "dry-run" && written.isEmpty)
            case .background, .drive:
                #expect(out.ok && out.via == "clipboard" && written == [png])
            }
            #expect(e.postedCount == 0)
            // No picture, or something that is not a PNG, never touches the clipboard.
            if mode != .guide {
                #expect(e.copyPicture(nil).error == "bad_command: copy came without a picture")
                #expect(e.copyPicture(Data("<html>".utf8)).error == "bad_command: copy came without a picture")
                #expect(e.execute(cmd, mapping: nil).ok == false)
            }
            #expect(written.count <= 1)
        }
        let failing = Executor(mode: .background, targetApp: nil)
        failing.writeClipboard = { _ in false }
        #expect(failing.copyPicture(png).error == "copy_failed")
        // The wire command carries the picture.
        let wire = try? JSONDecoder().decode(WireCommand.self, from: Data(#"{"cmd_id":"c_1","line":"copy 1 2 30 40","image":{"png":"iVBORw0KGgo=","width":30,"height":40}}"#.utf8))
        #expect(wire?.image?.png == "iVBORw0KGgo=" && wire?.image?.width == 30)
    }

    @Test func aTargetAppSessionOpensOnlyItsTarget() {
        let opens = Opens()
        let e = executor(.drive, target: "FixtureApp", opens: opens)
        #expect(e.execute(.open(target: "Safari"), mapping: nil).error == "off_target_app")
        #expect(e.execute(.open(target: "downloads"), mapping: nil).error == "off_target_app")
        #expect(e.execute(.open(target: "FixtureApp"), mapping: nil).ok)
        #expect(opens.calls.count == 1)
    }

    @Test(arguments: [true, false])
    func scrollingAnotherWindowDoesNotMoveBackgroundKeys(opened: Bool) {
        let e = executor(.background, opens: Opens())
        e.runningPID = { _ in 4242 }
        if opened { #expect(e.execute(.open(target: "Safari"), mapping: nil).ok) }
        let recipient = e.targetPID(at: nil)
        let mapping = Mapping(shotW: 128, shotH: 96, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 64, heightPt: 48, scale: 2))
        // Supply the window under the wheel without reading the real display.
        e.boundTarget = { ProcessIdentity(pid: .max, startSec: 1, startUsec: 0) }
        e.targetAlive = { _ in true }
        let out = e.execute(.scroll(x: 64, y: 48, dx: 0, dy: 360), mapping: mapping)
        #expect(out.ok && out.observed["pid"] == String(pid_t.max))
        #expect(out.observedJSON == .object(["via": .string("pid-events")]))
        e.boundTarget = nil
        #expect(e.targetPID(at: nil) == recipient)
        if opened {
            e.runningPID = { _ in nil }
            #expect(e.targetPID(at: nil) == nil)
        }
    }

    @Test func instantLinesParseOnTheClient() {
        // The lines src/letitcook/instant.py sends.
        for line in ["scroll 64 48 0 360", "press control+tab", "press control+shift+tab", "press cmd+=", "press cmd+-",
                     "press cmd+t", "click 20 20", "click 20 20 right", "double 20 20", "type \"hi\"", "open \"Safari\""] {
            #expect(CommandParser.parse(line, width: 128, height: 96)?.command != nil, "\(line)")
        }
        // Dry-run plans the scroll as OS events without posting any.
        let e = Executor(mode: .dryRun)
        let m = Mapping(shotW: 128, shotH: 96, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 64, heightPt: 48, scale: 2))
        let t0 = Date()
        let out = e.execute(CommandParser.parse("scroll 64 48 0 360")!.command!, mapping: m)
        #expect(out.ok && out.planned.contains { $0.kind == .scroll && $0.dy == -9 })
        #expect(Date().timeIntervalSince(t0) < 0.05)
    }

    @Test func takeoverUsesTheToleranceInDriveAndDryRunOnly() {
        var c = SessionConfig()
        #expect(c.pointerTolerance == .standard && c.takeoverTolerance == .standard)
        c.pointerTolerance = .assistive
        for (mode, want) in [(InputMode.drive, PointerTolerance.assistive), (.dryRun, .assistive), (.background, .standard)] {
            c.mode = mode
            #expect(c.takeoverTolerance == want)
        }
        let tap = UserInputTap(clock: SessionClock())
        tap.agentBusy = { true }
        tap.tolerance = .assistive
        #expect(tap.arbiter.minTravel == 48 && tap.arbiter.moveWindow == 0.5)
        tap.tolerance = .standard
        #expect(tap.arbiter.minTravel == 0 && tap.arbiter.moveWindow == 0.25 && tap.arbiter.moveThreshold == 3)
    }

    @Test func tapReadsThePointerLocation() {
        // A synthetic CGEvent, never posted.
        let ev = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: CGPoint(x: 120, y: 80), mouseButton: .left)!
        let o = UserInputTap.observe(.mouseMoved, ev, time: 1)
        #expect(o?.kind == .mouseMove && o?.x == 120 && o?.y == 80)
        let key = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true)!
        #expect(UserInputTap.observe(.keyDown, key, time: 1)?.x == nil)
    }
}
