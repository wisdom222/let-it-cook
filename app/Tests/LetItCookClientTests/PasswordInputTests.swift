import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

struct PasswordInputTests {
    // Identity tokens only. No reads, event posting or interaction with an app.
    let field = AXNode.application(pid: 999_991)
    let other = AXNode.application(pid: 999_992)

    @MainActor @Test(arguments: ["once", "cancel", "timeout", "changed", "different", "lost", "flag", "command",
                                "text", "held", "missing", "unattended", "stopped", "replaced",
                                "secure", "before", "reply", "approved", "queued", "roundtrip"])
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
            if scenario == "lost" { return .ordinary }
            return .password(field)
        }
        var replies = [Bool](), results = [ExecOutcome]()
        s.connection.sentTap = { if let reply = try? $0.payload(ConfirmReply.self) { replies.append(reply.approved) } }
        s.events.commandDone = { _, out in results.append(out) }
        var secure = scenario == "secure"
        s.secureInput = { secure }
        s.publishState()
        s.lastPassword = scenario == "missing" ? nil : field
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
        if scenario == "changed" { s.lastPassword = other; s.lastPassword = field }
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
        return (backend, log)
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
            backend.inputFocus = { _ in .text }
            #expect(backend.execute(.press(keys: [key]), mapping: nil).ok)
            #expect(log.log.first?.0.key == key)
        }
    }

    @Test(arguments: [InputMode.drive, .background])
    func passwordApprovalIsBoundToTheOriginalField(_ mode: InputMode) {
        for (target, expected): (InputFocus?, Bool) in [(.password(field), true), (.password(other), false),
                                                       (.ordinary, false), (nil, false)] {
            let (backend, log) = fixture(mode)
            backend.approvedPassword = field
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
        backend.inputFocus = { _ in log.log.isEmpty ? .ordinary : .password(field) }
        let out = backend.execute(.type(text: String(repeating: "x", count: 45)), mapping: nil)
        #expect(out.error == "action_unverified")
        #expect(log.log.count == 1)
        #expect(log.log.first?.0.text?.count == EventPlanner.typeChunk)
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
