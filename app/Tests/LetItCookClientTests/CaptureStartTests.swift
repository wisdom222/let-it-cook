import Foundation
import Testing
@testable import LetItCookClient
import LetItCookCore

/// No screen capture, system permission prompt or real input.
@MainActor
@Suite struct CaptureStartTests {
    private func privateSession() -> ClientSession {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureMode = .app
        cfg.targetApp = "PrivateTestTarget"
        cfg.capture.targetApp = "AnotherTestTarget"
        return verifiedSession(config: cfg, poster: RecordingPoster())
    }

    @Test func privateInputUsesOnlyTheCapturedProcessInstance() throws {
        let s = privateSession()
        let source = s.newCapturer()
        s.capturer = source
        #expect(s.configCapture().targetApp == s.config.targetApp)
        let id = try #require(ProcessIdentity.of(ProcessInfo.processInfo.processIdentifier))
        source.bound = id
        #expect(s.executor.targetPID(at: nil) == id.pid && s.executor.keyTarget() == id)
        var reused = id
        reused.startSec -= 1
        source.bound = reused
        #expect(s.executor.targetPID(at: nil) == nil)
        source.bound = id
        source.stop()
        #expect(s.executor.targetPID(at: nil) == nil && s.executor.keyTarget() == nil)
    }

    @Test(arguments: [false, true]) func unboundCaptureCannotUseAScreenPointOrReturnWindowDetails(stopBeforeDelivery: Bool) async {
        let s = privateSession()
        s.capturer = s.newCapturer()
        let map = Mapping(shotW: 1512, shotH: 982, display: FlightDispatchTests.display)
        s.latest = map
        s.history.record(seq: 1, ts: 0, changedRect: nil)
        if stopBeforeDelivery {
            s.capturer?.bound = ProcessIdentity.of(ProcessInfo.processInfo.processIdentifier)
            s.work.suspend()
        }
        var result: ExecOutcome?, reply: AXResult?
        s.connection.sentTap = { if $0.type == EventType.axResult { reply = try? $0.payload(AXResult.self) } }
        s.events.commandDone = { _, out in result = out }
        s.handle(Envelope(type: EventType.axQuery, ts: 0, data: ["query_id": "private"]))
        s.queue = [WireCommand(cmdID: "move", line: "move 10 10", frameSeq: 1, mode: "drive")]
        s.pump()
        if stopBeforeDelivery {
            s.capturer?.stop()
            s.work.resume()
        }
        #expect(s.inkClip(map)?.isEmpty == true)
        s.lastFocus = ("AXButton", "Old", "Old")
        s.publishState(force: true)
        #expect(s.lastState != nil && s.lastState?.ax_focus == nil && s.lastState?.frontmost_app == nil)
        #expect(s.lastState?.frontmost_bundle == nil && !s.readingFocus)
        await FlightDispatchTests().waitUntil { reply != nil && result != nil }
        #expect(reply == AXResult(queryID: "private", app: nil, elements: []))
        #expect(result?.ok == false && s.executor.postedCount == 0)
    }

    @Test func beforeFirstFrameOnlyTheSelectedAppCanLaunch() async {
        let s = privateSession()
        s.capturer = s.newCapturer()
        s.capturer = s.newCapturer()
        #expect(s.framesHeld == nil)
        s.executor.resolveOpen = { .app(path: "/Applications/\($0).app") }
        var opened: [OpenTarget] = [], results: [Bool] = []
        s.executor.performOpen = { app, _ in opened.append(app); return nil }
        s.events.commandDone = { _, out in results.append(out.ok) }
        s.queue = ["OtherTestTarget", "PrivateTestTarget"].map {
            WireCommand(cmdID: $0, line: "open \"\($0)\"", mode: "drive")
        }
        s.pump()
        await FlightDispatchTests().waitUntil { results.count == 2 }
        #expect(results == [false, true])
        #expect(opened == [.app(path: "/Applications/PrivateTestTarget.app")])
    }

    @Test(arguments: [true, false]) func losingPrivateCaptureDiscardsTheOldFramesAndPendingActions(replace: Bool) async throws {
        let s = privateSession()
        let source = s.newCapturer()
        let id = try #require(ProcessIdentity.of(ProcessInfo.processInfo.processIdentifier))
        source.bound = id
        s.capturer = source
        s.capturing = true
        let map = Mapping(shotW: 1512, shotH: 982, display: FlightDispatchTests.display)
        s.latest = map
        s.lastFrameSeq = 7
        s.history.record(seq: 7, ts: 0, changedRect: nil)
        _ = s.tables.add([])
        s.pendingElements = (7, map)
        s.queue = [WireCommand(cmdID: "pause", line: "wait 200", frameSeq: 7, mode: "drive"),
                   WireCommand(cmdID: "move", line: "move 10 10", frameSeq: 7, mode: "drive")]
        s.pump()
        #expect(s.inputUnfinished)
        var reported = [ClientState]()
        s.connection.sentTap = { event in
            if event.type == EventType.clientState, let state = try? event.payload(ClientState.self) { reported.append(state) }
        }
        if replace {
            s.capturer = s.newCapturer()
        } else {
            source.stop()
            source.onError?("capture stopped: the target app exited")
            await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
            s.capturer = s.newCapturer()  // a retry should not publish the same hold twice
        }
        #expect(reported.count == 1 && reported.first?.frames_held == SecureFieldMask.Hold.captureStopped.rawValue)
        #expect(reported.first?.frontmost_app == nil && reported.first?.ax_focus == nil)
        #expect(reported.first?.pointer == .init(x: 0, y: 0))
        #expect(!s.inputUnfinished && !s.acceptsFrame(7) && s.latest == nil)
        #expect(s.pendingElements == nil && s.tables.latest == nil && !s.history.contains(7))
        #expect(s.executor.postedCount == 0)
        s.close()
    }

    @Test(arguments: [false, true])
    func onlyFreshRealFramesCountAsCaptureEvidence(_ blank: Bool) {
        var cfg = SessionConfig()
        cfg.captureMode = .screen
        cfg.blankFrames = blank
        let s = verifiedSession(config: cfg)
        defer { s.close() }
        let source = s.newCapturer()
        s.capturer = source
        s.capturing = true
        s.latest = Mapping(shotW: 1512, shotH: 982, display: FlightDispatchTests.display)
        for offset in [-7.0, 2, -1] {
            s.lastFrameSeq += 1
            s.history.record(seq: s.lastFrameSeq, ts: s.clock.now() + offset, changedRect: nil)
            #expect(s.hasRecentScreenFrame == (!blank && offset == -1))
        }
        s.capturer = s.newCapturer()
        #expect(!s.hasRecentScreenFrame && s.history.latest == nil)
    }

    @Test func reportsOneActionableErrorPerFailureAndAllowsRetry() {
        var config = SessionConfig()
        config.captureMode = .app
        config.targetApp = "PrivateTestTarget"
        let session = ClientSession(config: config)
        let source = ScreenCapturer(options: session.configCapture(), clock: session.clock) { _ in }
        session.capturer = source
        session.capturing = true
        var errors: [ErrorEvent] = []
        var logs: [String] = []
        session.events.error = { errors.append($0) }
        session.events.log = { logs.append($0) }
        let refused = NSError(domain: "Let it Cook", code: 2, userInfo: [NSLocalizedDescriptionKey: "PrivateTestTarget"])
        session.captureStartFailed(source, error: refused, permitted: false)
        session.captureStartFailed(source, error: refused, permitted: false)
        #expect(!session.capturing)
        #expect(errors == [ErrorEvent(code: "capture_start", message: "Check Screen Recording permission")])
        session.captureStartFailed(source, error: refused, permitted: true)
        #expect(errors.last?.message == "Show the shared app's window")
        #expect(!logs.joined().contains("PrivateTestTarget"))
        #expect(session.configCapture().mode == .app)
        #expect(session.configCapture().targetApp == config.targetApp)
    }

    @Test func distinguishesMissingSelectionFromOtherCaptureFailures() {
        var config = SessionConfig()
        config.captureMode = .app
        let session = ClientSession(config: config)
        let source = ScreenCapturer(options: session.configCapture(), clock: session.clock) { _ in }
        session.capturer = source
        var errors: [String] = []
        session.events.error = { errors.append($0.message) }
        session.captureStartFailed(source, error: NSError(domain: "Let it Cook", code: 2), permitted: true)
        session.captureStartFailed(source, error: NSError(domain: "Different", code: 2), permitted: true)
        #expect(errors == ["Choose an app to share", "Screen capture failed. Try reconnecting."])
        #expect(session.configCapture().mode == .app && session.configCapture().targetApp == nil)
    }

    @Test func replacedCaptureCannotResumeOrStopItsSuccessor() async {
        let session = privateSession()
        defer { session.close() }
        let old = session.newCapturer(), next = session.newCapturer()
        session.capturer = old
        session.capturing = true
        old.onHold?(nil, 0)
        old.onError?("capture stopped: the target app exited")
        session.capturer = next
        session.heldFrames(.noBounds, since: 0)
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
        #expect(session.framesHeld?.why == .noBounds && session.capturing)
        next.onHold?(nil, 0)
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
        #expect(session.framesHeld?.why == .noBounds)  // no new pixels yet
    }

    @Test func stopRejectsLatePixelsAndOnlyANewFrameResumesSharing() async {
        let s = privateSession()
        defer { s.close() }
        let connection = s.connection
        // Run the delegate in isolation. The task is never started.
        let socket = URLSession.shared.webSocketTask(with: connection.url)
        connection.task = socket
        connection.urlSession(.shared, webSocketTask: socket, didOpenWithProtocol: nil)
        await drainCallbacks()
        var events = [String]()
        connection.sentTap = { events.append($0.type) }
        func frame(_ seq: UInt32, captured: Double? = nil) -> CapturedFrame {
            CapturedFrame(jpeg: Data([1]), seq: seq, ts: s.clock.now(), width: 1, height: 1,
                          display: FlightDispatchTests.display, captured: captured)
        }
        s.sendFrame(frame(1))
        s.userInput(.killAll)
        s.sendFrame(frame(2))
        let stale = s.clock.now()
        #expect(s.stopped && s.latest == nil && s.framesHeld?.why == .captureStopped)
        #expect(events == [EventType.mediaFrameMeta, EventType.inputNack, EventType.clientState])
        s.resumeInput()
        s.sendFrame(frame(1))
        s.sendFrame(frame(3, captured: stale))
        #expect(connection.sentFrames == 1 && !s.acceptsFrame(1) && s.framesHeld != nil)
        s.sendFrame(frame(4))
        #expect(events.suffix(2) == [EventType.clientState, EventType.mediaFrameMeta])
        #expect(connection.sentFrames == 2 && s.acceptsFrame(4) && !s.acceptsFrame(1))
        #expect(s.framesHeld == nil && s.history.latest?.seq == 4)
    }

    @Test func ignoresLateFailureAfterReplacementOrClose() {
        let session = ClientSession(config: SessionConfig())
        let old = ScreenCapturer(options: CaptureOptions(), clock: session.clock) { _ in }
        let current = ScreenCapturer(options: CaptureOptions(), clock: session.clock) { _ in }
        session.capturer = current
        session.capturing = true
        var errors: [ErrorEvent] = []
        session.events.error = { errors.append($0) }
        let failure = NSError(domain: "Test", code: 1)
        session.captureStartFailed(old, error: failure, permitted: false)
        #expect(session.capturing && errors.isEmpty)
        session.close()
        session.captureStartFailed(current, error: failure, permitted: true)
        #expect(session.capturing && errors.isEmpty)
    }

    private func starting(target: Bool) async -> ClientSession {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureMode = target ? .app : .screen
        cfg.targetApp = target ? "PrivateTestTarget" : nil
        let s = verifiedSession(config: cfg, poster: RecordingPoster())
        s.executor.frontmostPID = { getpid() }
        s.readingFocus = true
        s.readingElements = true
        s.capturer = ScreenCapturer(options: cfg.capture, clock: s.clock) { _ in }
        if target { s.capturer?.bound = ProcessIdentity.of(getpid()) }
        s.capturing = true
        let c = s.connection
        let socket = URLSession.shared.webSocketTask(with: c.url)
        c.task = socket
        c.urlSession(.shared, webSocketTask: socket, didOpenWithProtocol: nil)
        await drainCallbacks()
        return s
    }

    private func frame(_ s: ClientSession, _ n: UInt32 = 1) {
        s.sendFrame(CapturedFrame(jpeg: Data([1]), seq: n, ts: s.clock.now(), width: 128, height: 96,
                                  display: FlightDispatchTests.display))
    }

    @Test func lostSearchBindingReplacesEvenAnIdenticalTable() async throws {
        let s = await starting(target: true)
        defer { s.close() }
        var tables = [Envelope]()
        s.connection.sentTap = { if $0.type == EventType.axElements { tables.append($0) } }
        frame(s)
        let mapping = try #require(s.latest)
        s.publishTable(seq: 1, mapping: mapping, entries: [], truncated: false)
        s.submittedSearch = ("press", .init(table: "evicted", n: 2))
        frame(s, 2)
        s.publishTable(seq: 2, mapping: mapping, entries: [], truncated: false)
        try #require(tables.count == 2)
        #expect(s.submittedSearch == nil)
        #expect(tables[0].data["table"]?.string != tables[1].data["table"]?.string)
        #expect(tables[1].data["unchanged"] == nil && tables[1].data["after_search"] == nil)
    }

    @Test(arguments: [false, true])
    func firstRequestFollowsItsViewAndOnlyTheLatestTable(target: Bool) async throws {
        let s = await starting(target: target)
        defer { s.close() }
        var sent = [Envelope]()
        s.connection.sentTap = { if $0.type != EventType.clientState { sent.append($0) } }
        s.sendText("Click Search", replay: target)
        s.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": "Listening"]))
        #expect(sent.isEmpty && s.inputUnfinished && s.acceptsTakeover)
        frame(s)
        if target {
            frame(s, 2)
            let mapping = try #require(s.latest)
            s.publishTable(seq: 1, mapping: mapping, entries: [], truncated: false)
            #expect(!sent.contains { $0.type == EventType.inputTextAppend })
            s.publishTable(seq: 2, mapping: mapping, entries: [], truncated: false)
            #expect(sent.dropLast().last?.data["unchanged"]?.bool == true)
        }
        #expect(sent.last?.type == EventType.inputTextAppend)
        #expect(sent.last?.data["replay"]?.bool == (target ? true : nil))
        #expect(!s.inputUnfinished)
        frame(s, 3)
        #expect(sent.filter { $0.type == EventType.inputTextAppend }.count == 1)
    }

    @Test(arguments: ["close", "stop", "interrupt", "audio", "replace", "app", "back", "hold", "new", "paused", "live", "ended"])
    func lateViewCannotReviveInitialText(_ reason: String) async {
        let s = await starting(target: false)
        defer { s.close() }
        var sent = [String]()
        s.connection.sentTap = { if $0.type == EventType.inputTextAppend { sent.append($0.data["text"]?.string ?? "") } }
        s.sendText("Press A")
        switch reason {
        case "close": s.close()
        case "stop": s.userStop(); s.resumeInput()
        case "interrupt": s.userInput(.interrupt)
        case "audio": s.beginAudio()
        case "replace": s.capturer = nil
        case "paused": s.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": "Paused"]))
        case "live": s.startLive()
        case "ended": s.capturer?.stop()
        case "app": s.executor.frontmostPID = { nil }
        case "back":
            s.executor.frontmostPID = { nil }
            s.publishState()
            s.executor.frontmostPID = { getpid() }
        case "hold": s.heldFrames(.noBounds, since: 0)
        default: s.sendText("Press B")
        }
        frame(s)
        #expect(sent == (reason == "new" ? ["Press B"] : []))
        #expect(!s.inputUnfinished && s.executor.postedCount == 0)
    }

    @Test func initialDeadlineDoesNotReplayDeliveredOrWithdrawnText() async throws {
        let pending = await starting(target: true)
        let acted = await starting(target: true)
        let stopped = await starting(target: true)
        defer { pending.close(); acted.close(); stopped.close() }
        var sent = [String]()
        for s in [acted, stopped, pending] {
            s.connection.sentTap = { if $0.type == EventType.inputTextAppend { sent.append($0.data["text"]?.string ?? "") } }
        }
        acted.sendText("Click Search")
        frame(acted)
        acted.publishTable(seq: 1, mapping: try #require(acted.latest), entries: [], truncated: false)
        stopped.sendText("discard")
        stopped.userStop()
        pending.capturer?.bound = nil
        pending.sendText("Open PrivateTestTarget")
        #expect(sent == ["Click Search"] && pending.inputUnfinished)
        await FlightDispatchTests().waitUntil(4) { !pending.inputUnfinished }
        #expect(sent == ["Click Search", "Open PrivateTestTarget"] && stopped.stopped)
    }

    @Test(arguments: ["lost", "moved", "different", "behind", "first"])
    func firstNamedControlStaysWithItsView(_ change: String) async throws {
        let s = await starting(target: true)
        defer { s.close() }
        if change == "first" { s.capturer?.bound = nil }
        if change == "behind" { s.executor.frontmostPID = { nil } }
        s.sendText("Click Search")
        if change == "first" { s.capturer?.bound = ProcessIdentity.of(getpid()) }
        frame(s)
        var sent = 0
        s.connection.sentTap = { if $0.type == EventType.inputTextAppend { sent += 1 } }
        switch change {
        case "lost": s.capturer?.bound = nil
        case "different": s.executor.frontmostPID = { nil }
        case "moved":
            s.latest = Mapping(shotW: 150, shotH: 100, display: FlightDispatchTests.display)
            frame(s, 2)
        default: break
        }
        s.publishTable(seq: s.lastFrameSeq, mapping: try #require(s.latest), entries: [], truncated: false)
        #expect(sent == (["first", "behind"].contains(change) ? 1 : 0))
        #expect(!s.inputUnfinished)
    }
}
