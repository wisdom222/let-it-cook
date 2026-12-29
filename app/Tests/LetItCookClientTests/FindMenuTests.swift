import AppKit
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

    @Test(arguments: ["Find…", "查找…", "尋找⋯", "Buscar…", "Save", "保存", "儲存", "Guardar"])
    func requireTheExactEnabledDocumentCommand(title: String) {
        let menu: DocumentMenu = title.hasSuffix("…") || title.hasSuffix("⋯") ? .find : .save
        let fields: AXNode.Attributes = [
            kAXRoleAttribute: kAXMenuItemRole as NSString, kAXTitleAttribute: title as NSString,
            kAXMenuItemCmdModifiersAttribute: NSNumber(value: 0), kAXMenuItemCmdCharAttribute: (menu == .find ? "F" : "S") as NSString,
            kAXEnabledAttribute: NSNumber(value: true),
        ]
        #expect(menu.accepts(fields))
        for key in DocumentMenu.attributes where key != kAXSelectedAttribute {
            var copy = fields
            copy[key] = nil
            #expect(!menu.accepts(copy))
        }
        for (key, value) in [(kAXRoleAttribute, "AXButton" as AnyObject), (kAXTitleAttribute, "Find Next" as AnyObject),
                             (kAXTitleAttribute, "Save As…" as AnyObject), (kAXTitleAttribute, "Save…" as AnyObject),
                             (kAXMenuItemCmdCharAttribute, "G" as AnyObject), (kAXEnabledAttribute, NSNumber(value: false)),
                             (kAXEnabledAttribute, NSNumber(value: 1)), (kAXSelectedAttribute, NSNumber(value: 0)),
                             (kAXSelectedAttribute, NSNumber(value: true)), (kAXMenuItemCmdModifiersAttribute, NSNumber(value: false)),
                             (kAXMenuItemCmdModifiersAttribute, NSNumber(value: 2))] {
            var copy = fields
            copy[key] = value
            #expect(!menu.accepts(copy))
        }
    }

    @Test func documentNamesAreLocalFileURLs() {
        for value in ["", "/tmp/a", "file://server/tmp/a", "file:///tmp/", "file:doc", "file:////server/tmp/a",
                      "https://example.com/a", "file:///tmp/a?b", "file:///tmp/a#b", "file:///tmp/a%00b", "file:///tmp/%2fsecret",
                      "file:///tmp/%2E%2E", "file:///tmp/%ff", "file:///tmp/a%0Ab"] {
            #expect(DocumentWindow.file(value as NSString) == nil, "\(value)")
        }
        #expect(DocumentWindow.file(NSNumber(value: 1)) == nil)
        #expect(DocumentWindow.file(nil) == nil)
    }

    @Test func saveNeedsTheSameButtonToChangeFromModifiedToClean() throws {
        let app = try #require(ProcessIdentity.of(getpid()))
        let button = AXNode.application(pid: app.pid)
        let other = AXNode.application(pid: .max)
        var state: (AXNode, Bool)? = nil
        func proof() -> ShortcutCheck? { DocumentWindow.saveCheck(app: app) { state } }
        #expect(proof() == nil)
        state = (button, false)
        #expect(proof() == nil)
        state = (button, true)
        let check = try #require(proof())
        #expect(check.check() == nil)
        state = (other, false)
        #expect(check.check() == false)
        state = nil
        #expect(check.check() == false)
        state = (button, false)
        #expect(check.check() == nil)  // a clean mark can be transient
        state = (button, true)
        #expect(check.check() == false)
        let settled = try #require(proof())
        state = (button, false)
        #expect(settled.check() == nil)
        #expect(settled.check() == true)
        #expect(!settled.wait { false })
        #expect(settled.wait { true })
    }

    @MainActor @Test func appKitEditMarkBelongsToTheAccessibilityCloseButton() throws {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 300, height: 200),
                              styleMask: [.titled, .closable], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { window.close() }
        let close = try #require(window.accessibilityCloseButton() as? NSAccessibilityProtocol)
        for path in ["/tmp/测试 A.rtf", "/tmp/B.txt"] {
            let url = URL(fileURLWithPath: path)
            window.representedURL = url
            #expect(DocumentWindow.file(window.accessibilityDocument() as NSString?) == url.absoluteString)
            for edited in [false, true, false] {
                window.isDocumentEdited = edited
                var fields: AXNode.Attributes = [
                    kAXRoleAttribute: try #require(close.accessibilityRole()).rawValue as NSString,
                    kAXSubroleAttribute: try #require(close.accessibilitySubrole()).rawValue as NSString,
                    kAXEnabledAttribute: NSNumber(value: close.isAccessibilityEnabled()),
                    kAXEditedAttribute: NSNumber(value: close.isAccessibilityEdited()),
                ]
                #expect(DocumentWindow.edited(fields) == edited)
                for key in [kAXRoleAttribute, kAXSubroleAttribute, kAXEnabledAttribute, kAXEditedAttribute] {
                    var invalid = fields
                    invalid[key] = nil
                    #expect(DocumentWindow.edited(invalid) == nil)
                    invalid[key] = NSNumber(value: 1)
                    #expect(DocumentWindow.edited(invalid) == nil)
                }
                for key in ["AXHidden", "AXProtectedContent"] {
                    fields[key] = kCFBooleanTrue
                    #expect(DocumentWindow.edited(fields) == nil)
                    fields[key] = nil
                }
            }
        }
        #expect(!window.isVisible)
    }

    @MainActor @Test(arguments: [InputMode.background, .drive],
                     ["self", "different", "return", "moved", "lost", "held", "replaced", "mode", "old", "browser",
                      "other", "revision", "missing", "unverified", "mapping", "target", "both", "file", "fileReturn"])
    func documentMenuCannotFallBackToKeys(mode: InputMode, change: String) async throws {
        for menu in [DocumentMenu.find, .save] {
            try await rejectMenu(menu, mode: mode, change: change)
        }
    }

    @MainActor private func rejectMenu(_ menu: DocumentMenu, mode: InputMode, change: String) async throws {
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
        let doc = DocumentWindow(window: original, file: "file:///private/one.txt")
        s.noteDocument(doc)
        s.publishState()
        #expect((s.lastState?.save_menu == true) == (change != "unverified" && change != "target"))
        #expect(try !String(decoding: JSONEncoder().encode(s.lastState), as: UTF8.self).contains("one.txt"))
        #expect((s.lastState?.find_menu == true) == (change != "unverified" && change != "target"))
        var c = WireCommand(cmdID: "menu", line: menu == .find ? "press cmd+f" : "press cmd+s", frameSeq: 1, mode: mode.rawValue)
        c.find_menu = menu == .find || change == "both"
        c.save_menu = menu == .save || change == "both"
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
            s.noteDocument(.init(window: .application(pid: .max), file: doc.file))
            if change == "return" { s.noteDocument(doc) }
        case "file", "fileReturn":
            s.noteDocument(.init(window: original, file: "file:///private/two.txt"))
            if change == "fileReturn" { s.noteDocument(doc) }
        case "moved": s.executor.frontmostPID = { nil }
        case "lost": s.noteDocument(nil)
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
