import ApplicationServices
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

extension FlightDispatchTests {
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

    @MainActor @Test(arguments: [InputMode.background, .drive],
                     ["found", "delayed", "unchanged", "missing", "wrong", "return", "layout", "stop", "key", "sim"])
    func findWaitsForThisRequestOnly(mode: InputMode, scenario: String) async throws {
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
        s.readFindBar = { pid, document in
            #expect(document == nil)
            #expect(pid == owner.pid && poster.log.isEmpty)
            reads += 1
            if scenario == "missing" { return nil }
            var count = 0
            return FindBar(app: owner) {
                count += 1
                if scenario == "unchanged" || scenario == "delayed" && count == 1 { return nil }
                if ["stop", "return", "layout"].contains(scenario) {
                    DispatchQueue.main.async { entered = true }
                    #expect(resume.wait(timeout: .now() + 1) == .success)
                }
                return scenario != "wrong"
            }
        }
        var cmd = WireCommand(cmdID: "find", line: "press cmd+f", frameSeq: 1, mode: scenario == "sim" ? "dry-run" : mode.rawValue)
        cmd.browser_only = scenario != "key"
        if scenario != "sim" { cmd.front_revision = try #require(s.lastState?.front_revision) }
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.queue = [cmd]
        s.pump()
        if ["stop", "return", "layout"].contains(scenario) {
            await waitUntil { entered }
            #expect(entered)
            switch scenario {
            case "stop": s.userStop()
            case "layout": s.latest?.display.x += 1
            default:
                s.executor.frontmostPID = { nil }
                s.publishState(force: true)
                s.executor.frontmostPID = { owner.pid }
                s.publishState(force: true)
            }
            resume.signal()
        }
        if scenario == "stop" {
            try await Task.sleep(for: .milliseconds(50))
            #expect(result == nil && !s.busy)
        } else {
            await waitUntil { result != nil }
            #expect(result?.ok == true)
            #expect(result?.observed["find"] == (["found", "delayed"].contains(scenario) ? "focused" : nil))
        }
        #expect(reads == (["key", "sim"].contains(scenario) ? 0 : 1))
        #expect(s.executor.beforeFind == nil)
        #expect(poster.log.count == (scenario == "sim" ? 0 : 4))
    }
}
