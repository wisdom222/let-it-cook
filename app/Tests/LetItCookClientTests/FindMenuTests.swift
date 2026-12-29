import ApplicationServices
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

extension FlightDispatchTests {
    @Test func findOnlyInAnOrdinaryDocument() {
        let window: AXNode.Attributes = [
            kAXRoleAttribute: kAXWindowRole as NSString, kAXSubroleAttribute: kAXStandardWindowSubrole as NSString,
            kAXModalAttribute: kCFBooleanFalse, kAXMinimizedAttribute: kCFBooleanFalse,
        ]
        #expect(FindBar.standardWindow(window))
        for key in window.keys {
            var changed = window
            changed[key] = nil
            #expect(!FindBar.standardWindow(changed))
            changed[key] = kCFBooleanTrue
            #expect(!FindBar.standardWindow(changed))
        }
    }

    @Test(arguments: ["Find…", "查找…", "尋找⋯", "Buscar…"])
    func findRequiresTheExactEnabledMenuCommand(title: String) {
        let fields: AXNode.Attributes = [
            kAXRoleAttribute: kAXMenuItemRole as NSString, kAXTitleAttribute: title as NSString,
            kAXMenuItemCmdModifiersAttribute: NSNumber(value: 0), kAXMenuItemCmdCharAttribute: "F" as NSString,
            kAXEnabledAttribute: NSNumber(value: true),
        ]
        #expect(FindMenu.accepts(fields))
        for key in FindMenu.attributes where key != kAXSelectedAttribute {
            var copy = fields
            copy[key] = nil
            #expect(!FindMenu.accepts(copy))
        }
        for (key, value) in [(kAXRoleAttribute, "AXButton" as AnyObject), (kAXTitleAttribute, "Find Next" as AnyObject),
                             (kAXMenuItemCmdCharAttribute, "G" as AnyObject), (kAXEnabledAttribute, NSNumber(value: false)),
                             (kAXEnabledAttribute, NSNumber(value: 1)), (kAXSelectedAttribute, NSNumber(value: 0)),
                             (kAXSelectedAttribute, NSNumber(value: true)), (kAXMenuItemCmdModifiersAttribute, NSNumber(value: false)),
                             (kAXMenuItemCmdModifiersAttribute, NSNumber(value: 2))] {
            var copy = fields
            copy[key] = value
            #expect(!FindMenu.accepts(copy))
        }
    }

    @MainActor @Test(arguments: [InputMode.background, .drive],
                     ["self", "different", "return", "moved", "lost", "held", "replaced", "mode", "old", "browser",
                      "other", "revision", "missing", "unverified", "mapping", "target"])
    func findCannotFallBackToKeys(mode: InputMode, change: String) async throws {
        let poster = RecordingPoster()
        var cfg = SessionConfig()
        cfg.captureMode = .screen
        cfg.captureEnabled = false
        cfg.driveConsent = true
        cfg.mode = mode
        if change != "unverified" { cfg.ownerToken = "fixture" }
        if change == "target" { cfg.targetApp = "Fixture" }
        let s = verifiedSession(config: cfg, poster: poster)
        s.executor.injected = InjectedInput()
        s.readingFocus = true
        s.executor.frontmostPID = { getppid() }
        if change == "target" { s.executor.boundTarget = { nil } }
        s.executor.preferAX = false
        s.latest = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.history.record(seq: 1, ts: 0, changedRect: nil)
        s.publishState()
        let original = AXNode.application(pid: getpid())  // never inspect another process
        s.noteFindWindow(original)
        s.publishState()
        #expect((s.lastState?.find_menu == true) == (change != "unverified" && change != "target"))
        var c = WireCommand(cmdID: "find", line: "press cmd+f", frameSeq: 1, mode: mode.rawValue)
        c.find_menu = true
        c.front_revision = s.lastState?.front_revision
        switch change {
        case "mode": c.mode = "dry-run"
        case "old": c.frame_seq = 0
        case "missing": c.frame_seq = nil
        case "revision": c.front_revision = nil
        case "other": c.line = "press cmd+r"
        case "browser": c.browser_only = true
        case "self":
            let f = BackgroundSelectAllTests.Field().field()
            #expect(s.executor.selectAll(field: f, pid: getpid(), planned: []) { _ in true }.ok)
        default: break
        }
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.work.suspend()
        s.queue = [c]
        s.pump()
        switch change {
        case "different", "return":
            s.noteFindWindow(.application(pid: .max))
            if change == "return" { s.noteFindWindow(original) }
        case "moved": s.executor.frontmostPID = { nil }
        case "lost": s.noteFindWindow(nil)
        case "replaced": s.executor.targetAlive = { _ in false }
        case "mapping": s.latest?.display.x += 1
        case "held":
            #expect(s.executor.execute(.hold(key: "shift"), mapping: nil).ok)
            poster.clear()
        default: break
        }
        s.work.resume()
        await waitUntil { result != nil }
        #expect(result?.error == "stale_target" && result?.via == "none")
        #expect(s.executor.selectedAll == nil && poster.log.isEmpty && s.simulation.postedCount == 0)
        _ = s.executor.releaseAll()
    }
}
