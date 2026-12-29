import AppKit
import ApplicationServices
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

extension FlightDispatchTests {
    @MainActor @Test(arguments: ["sim", "external", "unpaired", "private", "target", "guide", "noConsent", "secure",
                                 "stale", "mismatch", "browser", "url", "wrong"])
    func settingsRequireAPairedScreenAndOneValidCommand(_ scenario: String) async throws {
        var cfg = SessionConfig()
        cfg.ownerToken = scenario == "external" ? nil : "paired"
        cfg.mode = scenario == "guide" ? .guide : .drive
        cfg.driveConsent = scenario != "noConsent"
        cfg.captureMode = scenario == "private" ? .app : .screen
        if scenario == "target" { cfg.targetApp = "Notes" }
        cfg.captureEnabled = false
        let poster = RecordingPoster(), s = verifiedSession(config: cfg, poster: poster)
        s.readingFocus = true
        s.brainVerified = scenario != "unpaired"
        s.secureInput = { scenario == "secure" }
        s.executor.performOpen = { _, _ in Issue.record("Unexpected workspace launch"); return "open_failed" }
        s.latest = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.history.record(seq: 1, ts: 0, changedRect: nil)
        var cmd = WireCommand(cmdID: "pane", line: "open \"Sound Settings\"", frameSeq: 1, mode: cfg.mode.rawValue)
        cmd.settings_pane = true
        switch scenario {
        case "sim": cmd.mode = "dry-run"
        case "stale": cmd.frame_seq = 2
        case "mismatch": cmd.line = "press cmd+t"
        case "browser": cmd.browser_only = true
        case "url": cmd.line = "open \"https://example.org\""
        case "wrong": cmd.line = "open \"Notes\""
        default: break
        }
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.queue = [cmd]
        s.pump()
        await waitUntil { result != nil }
        let out = try #require(result)
        #expect(out.ok == (scenario == "sim"))
        #expect(out.via == (scenario == "sim" ? "dry-run" : "none"))
        #expect(out.observed["destination"] == nil && poster.log.isEmpty)
    }

    @MainActor @Test(arguments: [InputMode.background, .drive],
                     ["matched", "delayed", "wrong", "missing", "owner", "moved", "layout", "stop", "secure", "unreported"])
    func destinationReceiptIsLocalToOneLaunch(mode: InputMode, scenario: String) async throws {
        for settings in [false, true] {
            try await verifyDestination(mode: mode, scenario: scenario, settings: settings)
        }
    }

    @MainActor @Test(arguments: ["handoff", "detour", "before"])
    func reviewedLinkMayActivateOnlyItsOwnBrowser(_ scenario: String) async throws {
        try await verifyDestination(mode: .drive, scenario: scenario, settings: false)
    }

    @MainActor private func verifyDestination(mode: InputMode, scenario: String, settings: Bool) async throws {
        var cfg = SessionConfig()
        if settings { cfg.ownerToken = "paired" }
        cfg.captureEnabled = false
        cfg.captureMode = .screen
        cfg.mode = mode
        cfg.driveConsent = true
        let poster = RecordingPoster(), s = verifiedSession(config: cfg, poster: poster)
        let app = try #require(ProcessIdentity.of(getppid()))
        let url = settings ? "Bluetooth Settings" : "https://example.org/docs?p=1#start"
        var opens = 0, probes = 0, entered = false
        let handoff = ["handoff", "detour", "before"].contains(scenario)
        var current = true, front = handoff ? getpid() : app.pid
        s.readingFocus = true
        s.executor.injected = InjectedInput()
        s.executor.frontmostPID = { current ? front : nil }
        s.executor.defaultHandler = { _ in URL(fileURLWithPath: "/tmp/Browser.app") }
        s.executor.runningPID = { _ in current ? app.pid : nil }
        s.executor.performOpen = { [weak s] target, active in
            opens += 1
            #expect(active == (mode == .drive))
            if settings { #expect(target == .settings(SettingsPane(url)!)) }
            if scenario != "owner" { s?.executor.destinationApp = app }
            return nil
        }
        s.latest = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.history.record(seq: 1, ts: 0, changedRect: nil)
        s.publishState()
        let resume = DispatchSemaphore(value: 0)
        let blocked = ["stop", "moved", "layout", "secure", "unreported", "handoff", "detour"].contains(scenario)
        s.readDestination = { address, owner in
            #expect(address == url && owner == app)
            if scenario == "missing" { return nil }
            return ShortcutCheck(app: app) {
                probes += 1
                if scenario == "delayed", probes == 1 { return nil }
                if blocked {
                    DispatchQueue.main.async { entered = true }
                    #expect(resume.wait(timeout: .now() + 1) == .success)
                }
                return scenario != "wrong"
            }
        }
        var cmd = WireCommand(cmdID: "link", line: "open \"\(url)\"", frameSeq: 1, mode: mode.rawValue)
        if settings { cmd.settings_pane = true }
        if handoff { cmd.front_revision = try #require(s.lastState?.front_revision) }
        if scenario == "before" { s.noteFront(app.pid) }
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.queue = [cmd]
        s.pump()
        if blocked {
            await waitUntil { entered }
            #expect(entered && result == nil)
            switch scenario {
            case "stop": s.userStop()
            case "layout": s.latest?.display.x += 1
            case "handoff", "detour":
                if scenario == "detour" { s.noteFront(nil) }
                front = app.pid
                s.noteFront(front)
            case "secure", "unreported":
                s.secureInput = { true }
                if scenario == "secure" { s.publishState(force: true) }
            default: current = false
            }
            resume.signal()
        }
        if scenario == "before" {
            await waitUntil { result != nil }
            #expect(result?.error == "stale_target" && opens == 0 && probes == 0 && poster.log.isEmpty)
            return
        } else if scenario == "stop" {
            try await Task.sleep(for: .milliseconds(40))
            #expect(result == nil && !s.busy)
        } else {
            await waitUntil { result != nil }
            let out = try #require(result)
            let ok = ["matched", "delayed", "handoff"].contains(scenario)
            #expect(out.ok == ok)
            #expect(out.observed["destination"] == (ok ? "matched" : nil))
            if ok { #expect(out.observed["open"] == (settings ? "settings" : "url")) }
            #expect(out.error == (ok ? nil : "action_unverified"))
            #expect(!String(describing: s.commandResult(cmd, out)).contains(url))
        }
        #expect(opens == 1 && poster.log.isEmpty)
        #expect(probes == (["owner", "missing"].contains(scenario) ? 0 : scenario == "delayed" ? 2 : 1))
    }

    @MainActor @Test func nativeTabsUseIdentityEvenWithTheSameTitle() throws {
        let group = NSTabView(frame: NSRect(x: 0, y: 0, width: 400, height: 200))
        func read() throws -> TabSelection<NSTabViewItem> {
            let tabs = try #require(group.accessibilityTabs() as? [NSTabViewItem])
            let selected = try #require(group.accessibilityValue() as? NSTabViewItem)
            return try #require(TabSelection(tabs, selected: selected))
        }
        for i in 0..<3 {
            let item = NSTabViewItem(identifier: i)
            item.label = "Same"
            group.addTabViewItem(item)
        }
        group.selectTabViewItem(at: 1)
        let before = try read()
        group.selectTabViewItem(at: 2)
        let after = try read()
        #expect(before.check(.next, after) == true)
        #expect(after.check(.previous, before) == true)
    }

    @Test func findUsesOnlyTheControlsOwnNameAndState() {
        var fields: AXNode.Attributes = [
            kAXRoleAttribute: "AXTextField" as NSString, kAXSubroleAttribute: "AXSearchField" as NSString,
            kAXEnabledAttribute: kCFBooleanTrue, kAXFocusedAttribute: kCFBooleanTrue,
        ]
        for label in ["Find", "查找", "尋找", "Buscar", "Find in page"] {
            fields["AXPlaceholderValue"] = label as NSString
            #expect(FindBar.matches(fields) && FindBar.permits(fields))
        }
        for (key, value) in [(kAXTitleAttribute, "Search" as AnyObject), (kAXDescriptionAttribute, "Address" as AnyObject),
                             (kAXEnabledAttribute, kCFBooleanFalse!), (kAXFocusedAttribute, kCFBooleanFalse!),
                             (kAXEnabledAttribute, NSNumber(value: 1)), (kAXFocusedAttribute, NSNumber(value: 1)),
                             ("AXHidden", NSNumber(value: 0)),
                             (kAXSubroleAttribute, "AXSecureTextField" as AnyObject), (kAXRoleAttribute, "AXButton" as AnyObject),
                             ("AXHidden", kCFBooleanTrue!), ("AXProtectedContent", kCFBooleanTrue!)] {
            var copy = fields
            copy[key] = value
            #expect(!FindBar.matches(copy) || !FindBar.permits(copy))
        }
        fields[kAXSubroleAttribute] = nil
        #expect(FindBar.matches(fields))
        fields["AXPlaceholderValue"] = "Find" as NSString
        #expect(!FindBar.matches(fields))
        for role in ["AXWebArea", "AXSheet", "AXDialog", "AXPopover", "AXMenu", "AXUnknown"] {
            #expect(!FindBar.permits([kAXRoleAttribute: role as NSString]))
        }
    }

    @Test func tabSelectionFollowsTheOriginalOrder() throws {
        let start = try #require(TabSelection([1, 2, 3], selected: 1))
        #expect(TabSelection([1, 1], selected: 1) == nil)
        #expect(TabSelection([1, 2], selected: 3) == nil)
        #expect(start.check(.next, start) == nil)
        let end = try #require(TabSelection([1, 2, 3], selected: 3))
        #expect(start.check(.previous, end) == true)
        #expect(start.check(.next, end) == false)
        #expect(end.check(.next, start) == true)
        let reordered = try #require(TabSelection([1, 3, 2], selected: 3))
        #expect(start.check(.next, reordered) == false)
        for (tabs, selected, result) in [([1, 4, 2, 3], 4, true), ([1, 2, 3, 4], 4, true),
                                         ([1, 3, 2, 4], 4, false), ([1, 4, 3], 4, false), ([1, 2, 3, 4], 2, false)] {
            let current = try #require(TabSelection(tabs, selected: selected))
            #expect(start.check(.new, current) == result)
            #expect(start.check(.next, current) == false)
        }
    }

    @MainActor @Test(arguments: [InputMode.background, .drive],
                     ["found", "delayed", "unchanged", "missing", "wrong", "return", "layout", "stop", "key", "sim",
                      "next", "previous", "new", "mismatch", "manual", "tab-stop", "changed"])
    func shortcutWaitsForThisRequestOnly(mode: InputMode, scenario: String) async throws {
        var cfg = SessionConfig()
        cfg.captureEnabled = false
        cfg.captureMode = .screen
        cfg.mode = mode
        cfg.driveConsent = true
        let poster = RecordingPoster()
        let s = verifiedSession(config: cfg, poster: poster)
        s.readingFocus = true
        s.executor.injected = InjectedInput()
        s.executor.frontmostPID = { getppid() }
        s.executor.browserURL = { _ in URL(fileURLWithPath: "/tmp/Browser.app") }
        s.latest = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.history.record(seq: 1, ts: 0, changedRect: nil)
        s.publishState()
        let owner = try #require(ProcessIdentity.of(getppid()))
        var reads = 0
        var entered = false
        let resume = DispatchSemaphore(value: 0)
        let tab = TabAction(rawValue: scenario) ?? (["tab-stop", "changed"].contains(scenario) ? .next : nil)
        s.readShortcut = { pid, document, action, _ in
            #expect(action == tab)
            #expect(document == nil)
            #expect(pid == owner.pid && poster.log.isEmpty)
            reads += 1
            if scenario == "missing" { return nil }
            var count = 0
            if scenario == "changed" { throw AXNode.OffTarget() }
            return ShortcutCheck(app: owner) {
                count += 1
                if scenario == "unchanged" || scenario == "delayed" && count == 1 { return nil }
                if ["stop", "return", "layout", "tab-stop"].contains(scenario) {
                    DispatchQueue.main.async { entered = true }
                    #expect(resume.wait(timeout: .now() + 1) == .success)
                }
                return scenario != "wrong"
            }
        }
        let keys = ["next": "control+tab", "previous": "control+shift+tab", "new": "cmd+t", "changed": "control+tab",
                    "manual": "control+tab", "tab-stop": "control+tab", "mismatch": "control+shift+tab"][scenario] ?? "cmd+f"
        var cmd = WireCommand(cmdID: "probe", line: "press " + keys, frameSeq: 1, mode: scenario == "sim" ? "dry-run" : mode.rawValue)
        cmd.browser_only = keys.hasPrefix("cmd+") && scenario != "key"
        cmd.tab_action = scenario == "mismatch" ? "next" : tab?.rawValue
        if scenario != "sim" { cmd.front_revision = try #require(s.lastState?.front_revision) }
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.queue = [cmd]
        s.pump()
        if ["stop", "return", "layout", "tab-stop"].contains(scenario) {
            await waitUntil { entered }
            #expect(entered)
            switch scenario {
            case "stop", "tab-stop": s.userStop()
            case "layout": s.latest?.display.x += 1
            default:
                s.executor.frontmostPID = { nil }
                s.publishState(force: true)
                s.executor.frontmostPID = { owner.pid }
                s.publishState(force: true)
            }
            resume.signal()
        }
        let refused = ["mismatch", "changed"].contains(scenario)
        if scenario == "stop" || scenario == "tab-stop" {
            try await Task.sleep(for: .milliseconds(50))
            #expect(result == nil && !s.busy)
        } else {
            await waitUntil { result != nil }
            #expect(result?.ok == !refused)
            #expect(result?.observed["tab"] == (refused ? nil : tab?.rawValue))
            #expect(result?.observed["find"] == (["found", "delayed"].contains(scenario) ? "focused" : nil))
        }
        #expect(reads == (["key", "sim", "manual", "mismatch"].contains(scenario) ? 0 : 1))
        #expect(s.executor.beforeShortcut == nil)
        #expect(poster.log.count == (scenario == "sim" || refused ? 0 : scenario == "previous" ? 6 : 4))
    }
}
