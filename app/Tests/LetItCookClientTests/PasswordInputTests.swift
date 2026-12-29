import ApplicationServices
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

private extension InputFocus {
    static let ordinary = InputFocus(field: .application(pid: 999_990), window: .application(pid: 999_989), kind: .ordinary)
    static func text(_ field: AXNode, window: AXNode? = nil) -> Self { Self(field: field, window: window ?? field, kind: .text) }
    static func password(_ field: AXNode, window: AXNode? = nil) -> Self { Self(field: field, window: window ?? field, kind: .password) }
}

struct PasswordInputTests {
    // Identity tokens only. No reads, event posting or interaction with an app.
    let field = AXNode.application(pid: 999_991)
    let other = AXNode.application(pid: 999_992)

    @MainActor @Test(arguments: ["once", "cancel", "timeout", "changed", "different", "lost", "flag", "command",
                                "text", "held", "missing", "unattended", "stopped", "replaced",
                                "secure", "before", "reply", "approved", "queued", "roundtrip", "window", "movedBack"])
    func approvalNeedsThePillCommandAndField(_ scenario: String) async {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureMode = .screen
        cfg.captureEnabled = false
        cfg.autoConfirm = true
        let log = RecordingPoster(), overlay = OverlayController()
        let s = verifiedSession(config: cfg, overlay: scenario == "unattended" ? nil : overlay, poster: log)
        s.readingFocus = true
        s.executor.frontmostPID = { getpid() }
        s.executor.inputFocus = { _ in
            if scenario == "different" { return .password(other) }
            if scenario == "window" { return .password(field, window: other) }
            if scenario == "lost" { return .ordinary }
            return .password(field)
        }
        var replies = [Bool](), results = [ExecOutcome]()
        s.connection.sentTap = { if let reply = try? $0.payload(ConfirmReply.self) { replies.append(reply.approved) } }
        s.events.commandDone = { _, out in results.append(out) }
        var secure = scenario == "secure"
        s.secureInput = { secure }
        s.publishState()
        s.lastPassword = scenario == "missing" ? nil : .password(field)
        let model = overlay.model
        var now = 1.0
        model.clock = { now }
        model.injectedReason = { nil }
        var request = ConfirmRequest(confirmID: "approval", cmdID: "one", summary: "Do something else", countdown: 10)
        let line = #"type "café""#
        request.password_line = line
        if scenario == "before" { secure = true }
        s.confirm(request)
        if let prompt = model.confirm?.summary { #expect(prompt == "Type 4 characters into this password field") }
        if scenario == "changed" { s.lastPassword = .password(other); s.lastPassword = .password(field) }
        if scenario == "movedBack" { s.lastPassword = .password(field, window: other); s.lastPassword = .password(field) }
        if scenario == "replaced" { s.confirm(.init(confirmID: "new", cmdID: "two", summary: "Send", countdown: 10)) }
        now += scenario == "timeout" ? 15 : 1
        if scenario == "reply" { secure = true }
        model.answerConfirm(scenario != "cancel", source: .click)
        if scenario == "approved" { secure = true }
        if scenario == "stopped" { s.halt(nack: nil) }
        if scenario == "held" { _ = s.executor.execute(.hold(key: "shift"), mapping: nil) }
        let allowed = scenario == "once" || scenario == "secure"
        if allowed { #expect(replies == [true]) }
        if ["missing", "cancel", "timeout", "unattended", "changed", "before", "reply"].contains(scenario) { #expect(replies == [false]) }
        var cmd = WireCommand(cmdID: scenario == "command" ? "two" : "one", line: line, mode: "drive")
        if scenario == "text" { cmd.line = line.decomposedStringWithCanonicalMapping }
        if scenario != "flag" { cmd.password_field = true }
        s.queue = [cmd, cmd]
        s.work.suspend()
        s.pump()
        if scenario == "queued" || scenario == "roundtrip" {
            secure = true
            if scenario == "roundtrip" {
                s.publishState(force: true)
                secure = false
                s.publishState(force: true)
            }
        }
        s.work.resume()
        let end = Date().addingTimeInterval(1)
        while results.count < 2 && Date() < end { try? await Task.sleep(nanoseconds: 1_000_000) }
        #expect(results.map(\.ok) == [allowed, false])
        #expect(log.log.filter { $0.0.kind == .unicode }.count == (allowed ? 1 : 0))
        if allowed { #expect(log.log.first?.1 == .process(getpid())) }
        #expect(s.executor.approvedPassword == nil)
        s.close()
    }

    @Test func onlyASingleInputFitsOnePasswordReview() {
        for line in [#"type "a\tb""#, #"type "a\nb""#, "press tab", "hold s", "open Mail", "press cmd+f"] {
            #expect(ClientSession.passwordPrompt(line) == nil)
        }
        #expect(ClientSession.passwordPrompt("press return")?.contains("submit") == true)
        #expect(ClientSession.passwordPrompt("press cmd+v")?.contains("Paste") == true)
        #expect(ClientSession.passwordPrompt("press 7")?.contains("7") == false)
    }

    func fixture(_ mode: InputMode = .drive) -> (Executor, RecordingPoster) {
        let log = RecordingPoster(), backend = Executor(mode: mode, poster: log)
        backend.frontmostPID = { 999_991 }
        backend.pointPID = 999_991
        backend.preferAX = false
        backend.inputHit = { _, _ in true }
        return (backend, log)
    }

    let screen = Mapping(shotW: 800, shotH: 600, display: DisplayGeometry(id: 1, x: -500, y: 20, widthPt: 400, heightPt: 300, scale: 2))
    let click = Command.click(x: 200, y: 280, button: .left, count: 1)

    @Test(arguments: [InputMode.drive, .background])
    func missedClickCannotTypeInTheOldField(_ mode: InputMode) {
        let (backend, log) = fixture(mode)
        backend.inputWindow = { _, _ in self.document }
        backend.inputFocus = { _ in .text(field) }
        backend.inputBounds = { _ in CGRect(x: -490, y: 30, width: 380, height: 30) }
        backend.axTypeSleep = { _ in }
        #expect(backend.execute(click, mapping: screen).ok)
        let posted = log.log.count
        let out = backend.execute(.type(text: "draft"), mapping: nil)
        #expect(!out.ok && out.error == "input_focus_changed")
        #expect(log.log.count == posted && backend.held.isEmpty)
    }

    let document = AppWindow(id: 77, pid: 999_991, frame: CGRect(x: -500, y: 20, width: 400, height: 300))
    let box = CGRect(x: -415, y: 148, width: 72, height: 20)

    @Test(arguments: [InputMode.drive, .background])
    func firstKeyStaysWithTheClickedDocument(_ mode: InputMode) {
        for state in ["ready", "delayed", "missing", "adjacent", "covered", "window", "app", "moved", "gone", "lost", "stopped", "password"] {
            let (backend, log) = fixture(mode)
            var window: AppWindow? = document
            var waits = 0, reads = 0
            backend.inputWindow = { point, owner in
                #expect(self.box.contains(point) && owner == (mode == .background ? self.field.pid : nil))
                return window
            }
            backend.axTypeSleep = { _ in waits += 1 }
            backend.inputHit = { _, _ in state != "covered" }
            backend.interruption = { state == "stopped" && waits == 1 ? .moved : nil }
            backend.inputBounds = { node in
                if state == "missing" { return nil }
                return node == field ? self.box : self.box.offsetBy(dx: 0, dy: 21)
            }
            backend.inputFocus = { _ in
                reads += 1
                if state == "lost" && reads > 1 { return .text(other) }
                if state == "password" { return .password(field) }
                if state == "adjacent" || state == "stopped" || state == "delayed" && waits < 2 { return .text(other) }
                return .text(field)
            }
            #expect(backend.execute(click, mapping: screen).ok)
            #expect(backend.execute(.wait(ms: 0), mapping: nil).ok)
            switch state {
            case "window": window = AppWindow(id: 78, pid: field.pid, frame: document.frame)
            case "app": window = AppWindow(id: 77, pid: other.pid, frame: document.frame)
            case "moved": window = AppWindow(id: 77, pid: field.pid, frame: document.frame.offsetBy(dx: 1, dy: 0))
            case "gone": window = nil
            default: break
            }
            let ok = state == "ready" || state == "delayed"
            let out = backend.execute(.type(text: "草稿"), mapping: nil)
            #expect(out.ok == ok)
            #expect(log.log.filter { $0.0.kind == .mouseDown }.count == 1)
            #expect(log.log.compactMap { $0.0.text } == (ok ? ["草稿"] : []))
            #expect(backend.held.isEmpty && waits <= 7)
            if ok { #expect(waits == (state == "ready" ? 0 : 2)) }
        }
    }

    @Test func theClickedControlCanOwnTheTextUnderThePointer() {
        let window = AXNode.application(pid: 999_993), child = AXNode.application(pid: 999_994)
        let target = InputFocus.text(field, window: window)
        #expect(target.contains(field) { _ in nil })
        #expect(target.contains(child) { _ in field })
        #expect(!target.contains(other) { _ in window })
        #expect(!target.contains(nil) { _ in field })
        var reads = 0
        #expect(!target.contains(child) { node in reads += 1; return node })
        #expect(reads <= 4)
        var data: AXNode.Attributes = [kAXParentAttribute: field.element]
        for role in ["AXStaticText", "AXImage", "AXGroup", "AXLink", "AXButton", "AXTextField", "AXUnknown"] {
            data[kAXRoleAttribute] = role as NSString
            let passive = ["AXStaticText", "AXImage", "AXGroup"].contains(role)
            #expect((InputFocus.passiveParent(field, data) == field) == passive)
        }
        data[kAXRoleAttribute] = "AXGroup" as NSString
        #expect(InputFocus.passiveParent(other, data) == nil)
        data["AXProtectedContent"] = kCFBooleanTrue
        #expect(InputFocus.passiveParent(field, data) == nil)
    }

    @Test(arguments: [InputMode.drive, .background])
    func aSelectionKeepsTheClickedControlUntilTheEdit(_ mode: InputMode) {
        let (backend, log) = fixture(mode)
        backend.inputWindow = { _, _ in self.document }
        backend.inputBounds = { _ in self.box }
        backend.inputFocus = { _ in .text(field) }
        #expect(backend.execute(.double(x: 200, y: 280), mapping: screen).ok)
        #expect(backend.execute(.press(keys: ["cmd", "a"]), mapping: nil).ok)
        backend.inputFocus = { _ in .text(other) }
        #expect(backend.execute(.type(text: "draft"), mapping: nil).error == "input_focus_changed")
        #expect(log.log.allSatisfy { $0.0.kind != .unicode } && backend.held.isEmpty)
        #expect(backend.execute(.type(text: "new"), mapping: nil).ok)
    }

    @Test(arguments: [InputMode.drive, .background])
    func pasteAndEditsCannotUseANeighbouringField(_ mode: InputMode) {
        for keys in [["cmd", "v"], ["rightcmd", "v"], ["cmd", "shift", "v"], ["delete"], ["forwarddelete"], ["shift", "x"]] {
            let (backend, log) = fixture(mode)
            backend.inputWindow = { _, _ in self.document }
            backend.inputBounds = { _ in self.box.offsetBy(dx: 0, dy: 21) }
            backend.inputFocus = { _ in .text(field) }
            backend.axTypeSleep = { _ in }
            #expect(backend.execute(click, mapping: screen).ok)
            backend.editOnly = keys[0].hasSuffix("delete")
            let result = backend.execute(.press(keys: keys), mapping: nil)
            #expect(result.error == "input_focus_changed" && backend.held.isEmpty)
            #expect(log.log.allSatisfy { $0.0.key.map(Keys.isModifier) ?? true })
        }
    }

    @Test(arguments: [InputMode.drive, .background])
    func stoppingOrNavigatingDiscardsTheClick(_ mode: InputMode) {
        for reset in ["stop", "tab", "request", "done", "other-click"] {
            let (backend, log) = fixture(mode)
            backend.inputWindow = { _, _ in self.document }
            backend.inputFocus = { _ in .text(field) }
            backend.inputBounds = { _ in Issue.record("old click was reused"); return nil }
            #expect(backend.execute(click, mapping: screen).ok)
            switch reset {
            case "stop": backend.releaseAll()
            case "request": backend.clearTextTarget()
            case "done": _ = backend.execute(.done(text: "done"), mapping: nil)
            case "tab": _ = backend.execute(.press(keys: ["tab"]), mapping: nil)
            default: _ = backend.execute(.click(x: 100, y: 80, button: .right, count: 1), mapping: screen)
            }
            #expect(backend.execute(.type(text: "fresh"), mapping: nil).ok && log.log.last?.0.text == "fresh")
        }
    }

    @Test(arguments: [InputMode.drive, .background])
    func rechecksBeforeInput(_ mode: InputMode) {
        for action in [Command.type(text: "sample"), .press(keys: ["x"]), .press(keys: ["shift", "x"]),
                       .press(keys: ["delete"]), .hold(key: "forwarddelete"),
                       .press(keys: ["cmd", "v"]), .press(keys: ["space"]), .press(keys: ["return"]), .hold(key: "q")] {
            let (backend, log) = fixture(mode)
            backend.inputFocus = { pid in
                #expect(pid == 999_991)
                return .password(field)
            }
            let result = backend.execute(action, mapping: nil)
            #expect(result.error == "input_focus_changed")
            #expect(log.log.allSatisfy { $0.0.key.map(Keys.isModifier) == true })
            #expect(backend.held.isEmpty)
        }
    }

    @MainActor @Test(arguments: ["delete", "forwarddelete"])
    func aPendingTextEditCannotDeleteAListRow(_ key: String) async {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureMode = .screen
        cfg.captureEnabled = false
        let log = RecordingPoster(), s = verifiedSession(config: cfg, poster: log)
        defer { s.close() }
        s.readingFocus = true
        s.executor.frontmostPID = { getpid() }
        s.executor.inputFocus = { _ in .ordinary }
        var results = [ExecOutcome]()
        s.events.commandDone = { _, out in results.append(out) }
        var edit = WireCommand(cmdID: "edit", line: "press \(key)", mode: "drive")
        edit.edit_only = true
        s.queue = [edit, WireCommand(cmdID: "confirmed", line: "press \(key)", mode: "drive")]
        s.pump()
        let end = Date().addingTimeInterval(2)
        while results.count < 2 && Date() < end { try? await Task.sleep(nanoseconds: 1_000_000) }
        #expect(results.map(\.ok) == [false, true])
        #expect(results.first?.error == "input_focus_changed")
        #expect(log.log.filter { $0.0.kind == .keyDown }.map { $0.0.key } == [key])
    }

    @Test(arguments: [InputMode.drive, .background])
    func bothDeleteKeysStayInsideTextFields(_ mode: InputMode) {
        for key in ["delete", "forwarddelete"] {
            let (backend, log) = fixture(mode)
            backend.editOnly = true
            for focus: InputFocus? in [.ordinary, .password(field), nil] {
                backend.inputFocus = { _ in focus }
                #expect(backend.execute(.hold(key: key), mapping: nil).error == "input_focus_changed")
                #expect(log.log.isEmpty && backend.held.isEmpty)
            }
            backend.inputFocus = { _ in .text(field) }
            #expect(backend.execute(.press(keys: [key]), mapping: nil).ok)
            #expect(log.log.first?.0.key == key)
        }
    }

    @Test(arguments: [InputMode.drive, .background])
    func passwordApprovalIsBoundToTheOriginalField(_ mode: InputMode) {
        for (target, expected): (InputFocus?, Bool) in [(.password(field), true), (.password(other), false),
                                                       (.ordinary, false), (nil, false)] {
            let (backend, log) = fixture(mode)
            backend.approvedPassword = .password(field)
            backend.inputFocus = { _ in target }
            let result = backend.execute(.type(text: "example"), mapping: nil)
            #expect(result.ok == expected)
            #expect(log.log.count == (expected ? 1 : 0))
        }
    }

    @Test(arguments: [InputMode.drive, .background])
    func unknownReadStopsAndMidTextChangesAreUncertain(_ mode: InputMode) {
        let (backend, log) = fixture(mode)
        backend.inputFocus = { _ in nil }
        #expect(backend.execute(.press(keys: ["return"]), mapping: nil).error == "input_focus_changed")
        #expect(log.log.isEmpty)
        backend.inputFocus = { _ in log.log.isEmpty ? .text(field) : .password(field) }
        let out = backend.execute(.type(text: String(repeating: "x", count: 45)), mapping: nil)
        #expect(out.error == "action_unverified")
        #expect(log.log.count == 1)
        #expect(log.log.first?.0.text?.count == EventPlanner.typeChunk)
    }

    @Test(arguments: [InputMode.drive, .background])
    func aSingleInsertionCannotSpanTwoFieldsOrWindows(_ mode: InputMode) {
        let first = AXNode.application(pid: 999_993), second = AXNode.application(pid: 999_994)
        let draft = String(repeating: "中文🙂", count: 32)
        for next: InputFocus? in [.text(other, window: first), .text(field, window: second),
                                 .text(field), .ordinary, nil, .text(field, window: first)] {
            let (backend, log) = fixture(mode)
            let initial = InputFocus.text(field, window: first)
            backend.inputFocus = { _ in log.log.isEmpty ? initial : next }
            let result = backend.execute(.type(text: draft), mapping: nil)
            let sent = log.log.compactMap(\.0.text).joined()
            if next == initial {
                #expect(result.ok && sent == draft)
            } else {
                #expect(!result.ok && result.error == "action_unverified")
                #expect(log.log.count == 1 && !sent.isEmpty && sent != draft && draft.hasPrefix(sent))
            }
            #expect(backend.held.isEmpty)
            backend.inputFocus = { _ in .text(other, window: second) }
            #expect(backend.execute(.type(text: "fresh"), mapping: nil).ok)
        }
    }

    @Test(arguments: [InputMode.drive, .background])
    func plainTextCannotLandOnANonTextControl(_ mode: InputMode) {
        let (backend, log) = fixture(mode)
        backend.inputFocus = { _ in .ordinary }
        let out = backend.execute(.type(text: "draft"), mapping: nil)
        #expect(!out.ok && out.error == "input_focus_changed")
        #expect(log.log.isEmpty && backend.held.isEmpty)
        #expect(backend.execute(.press(keys: ["return"]), mapping: nil).ok)
    }

    @Test func backgroundFallbackCannotPickANewFieldAfterAttemptingAccessibility() {
        let (backend, log) = fixture(.background)
        backend.preferAX = true
        var reads = 0
        backend.inputFocus = { _ in
            reads += 1
            return .text(reads == 1 ? field : other)
        }
        let out = backend.execute(.type(text: "draft"), mapping: nil)
        #expect(!out.ok && out.error == "input_focus_changed")
        #expect(log.log.isEmpty && backend.held.isEmpty)
    }

    @Test(arguments: [InputMode.drive, .background])
    func numberedInputKeepsItsTargetThroughTheFirstKey(_ mode: InputMode) {
        for next: InputFocus in [.text(other), .text(field, window: other), .text(field)] {
            let (backend, log) = fixture(mode)
            backend.inputFocus = { _ in next }
            let out = backend.typeIntoElement("草稿", pid: field.pid, mapping: nil, focusSet: true, input: .text(field),
                matchesFocus: { true }, axInsert: { nil }, clickCenter: { Issue.record("unexpected click"); return .staleTarget })
            #expect(out.ok == (next == .text(field)))
            #expect(log.log.count == (out.ok ? 1 : 0))
        }
    }

    @Test func identifyUsesTheWindowAndChecksRolesWithoutReadingValues() {
        let base: AXNode.Attributes = [kAXRoleAttribute: "AXTextField" as NSString, kAXWindowAttribute: field.element]
        func resolve(_ attributes: AXNode.Attributes, window: AXNode? = nil) -> InputFocus? {
            InputFocus.resolve(field, in: window ?? field, read: { _ in attributes }, web: { _ in Issue.record("unexpected web read"); return nil })
        }
        #expect(resolve(base) == .text(field))
        #expect(resolve(base, window: other) == nil)
        #expect(InputFocus.keys.allSatisfy { ![kAXValueAttribute, kAXSelectedTextAttribute, kAXTitleAttribute].contains($0) })
        var attributes = base
        attributes[kAXWindowAttribute] = nil
        #expect(resolve(attributes) == nil)
        attributes[kAXWindowAttribute] = other.element
        #expect(resolve(attributes, window: other) == nil)
        for (key, value): (String, AnyObject) in [
            (kAXEnabledAttribute, kCFBooleanFalse), (kAXEnabledAttribute, NSNumber(value: 1)),
            ("AXHidden", kCFBooleanTrue), ("AXHidden", NSNumber(value: 0)),
            ("AXProtectedContent", kCFBooleanTrue), (kAXRoleAttribute, "AXUnknown" as NSString),
            (kAXWindowAttribute, "unreadable" as NSString)
        ] {
            attributes = base
            attributes[key] = value
            #expect(resolve(attributes) == nil)
        }
        attributes = base
        attributes[kAXEnabledAttribute] = kCFBooleanTrue
        attributes[kAXSubroleAttribute] = "AXSecureTextField" as NSString
        attributes["AXProtectedContent"] = kCFBooleanTrue
        #expect(resolve(attributes) == .password(field))
        attributes = base
        attributes[kAXRoleAttribute] = "AXWebArea" as NSString
        for inner in [nil, field, other] {
            var reads = 0
            let result = InputFocus.resolve(field, in: field, read: { _ in reads += 1; return attributes }, web: { _ in inner })
            #expect(result == nil && reads == 1)
        }
    }

    @Test func draftReadsTheCaretWithTheTextAndNeverRequestsPasswordValues() {
        var range = CFRange(location: 1, length: 2)
        var data: AXNode.Attributes = [kAXRoleAttribute: "AXTextField" as NSString, kAXWindowAttribute: field.element,
                                      kAXValueAttribute: "甲🍎乙" as NSString, kAXSelectedTextRangeAttribute: AXValueCreate(.cfRange, &range)!]
        var reads = 0
        func read(_ keys: [String]) -> AXNode.Attributes? {
            reads += 1
            #expect(Set(keys).isSuperset(of: [kAXWindowAttribute, "AXProtectedContent", kAXValueAttribute, kAXSelectedTextRangeAttribute]))
            return data
        }
        let draft = Executor.AXTextField.draft(.text(field), read)
        #expect(draft?.value == "甲🍎乙" && draft?.range == NSRange(location: 1, length: 2))
        #expect(Executor.AXTextField.draft(.password(field), read) == nil)
        #expect(Executor.AXTextField.draft(.ordinary, read) == nil)
        #expect(reads == 1)
        #expect(Executor.AXTextField.draft(.text(field, window: other), read) == nil)
        data[kAXSubroleAttribute] = "AXSecureTextField" as NSString
        #expect(Executor.AXTextField.draft(.text(field), read) == nil)
    }

    @Test func noFocusProbeForNavigationReleaseOrDryRun() {
        let (backend, _) = fixture()
        backend.inputFocus = { _ in Issue.record("unexpected probe"); return nil }
        for action in [Command.hold(key: "shift"), .release(key: "shift"), .press(keys: ["cmd", "f"]),
                       .press(keys: ["left"]), .press(keys: ["escape"])] {
            #expect(backend.execute(action, mapping: nil).ok)
        }
        backend.mode = .dryRun
        #expect(backend.execute(.type(text: "example"), mapping: nil).ok)
        backend.mode = .guide
        #expect(!backend.execute(.type(text: "example"), mapping: nil).ok)
    }
}
