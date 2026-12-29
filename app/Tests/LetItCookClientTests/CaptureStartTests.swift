import AppKit
import ScreenCaptureKit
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

    private func starting(target: Bool, name: String = "PrivateTestTarget") async -> ClientSession {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureMode = target ? .app : .screen
        cfg.targetApp = target ? name : nil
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

    private func failure(_ code: SCStreamError.Code) -> NSError {
        NSError(domain: SCStreamError.errorDomain, code: code.rawValue,
                userInfo: [NSLocalizedDescriptionKey: "private window name"])
    }

    @Test(arguments: ["start", "denied", "paused", "active"])
    func systemStopEndsEvenAPausedSession(_ phase: String) async throws {
        let s = await starting(target: true)
        defer { s.close() }
        let c = s.newCapturer()
        s.capturer = c
        c.bound = ProcessIdentity.of(getpid())
        var dropped = [String](), logs = [String]()
        s.events.log = { logs.append($0) }
        s.events.disconnected = { dropped.append($0) }
        if phase == "start" {
            s.captureStartFailed(c, error: failure(.userDeclined), permitted: false)
        } else {
            frame(s)
            if phase == "paused" { s.userStop() }
            c.interrupted(failure(phase == "denied" ? .userDeclined : .userStopped))
        }
        await drainCallbacks()
        await drainCallbacks()
        s.resumeInput()
        #expect(s.stopped && !s.brainVerified && c.stopped && s.latest == nil)
        #expect(s.executor.capturedApp == nil && s.connection.task == nil && s.appObservers.isEmpty)
        #expect(dropped == ["Sharing stopped. Reconnect to share."])
        #expect(!logs.joined().contains("private window name"))
    }

    private func retrying(target: Bool) async -> (ClientSession, ScreenCapturer) {
        let s = await starting(target: target, name: String(getpid()))
        let c = s.newCapturer()
        s.capturer = c
        if target { c.bound = ProcessIdentity.of(getpid()) }
        s.canCapture = { true }
        s.workspace = NotificationCenter()
        s.startStream = { _ in }  // never ask macOS for a display
        return (s, c)
    }

    @Test(arguments: [true, false])
    func retryNeedsNewPixelsFromTheOriginalSource(_ target: Bool) async throws {
        let (s, c) = await retrying(target: target)
        defer { s.close() }
        var retries = [(Double, DispatchWorkItem)]()
        s.scheduleCapture = { retries.append(($0, $1)) }
        frame(s)
        s.queue = [WireCommand(cmdID: "wait", line: "wait 200", frameSeq: 1, mode: "drive")]
        s.pump()
        c.interrupted(failure(.failedApplicationConnectionInterrupted))
        #expect(!s.acceptsFrame(1))
        await drainCallbacks()
        #expect(!s.inputUnfinished && s.framesHeld?.why == .captureStopped && s.latest == nil)
        try #require(retries.count == 1)
        retries[0].1.perform()
        let second = try #require(s.capturer)
        #expect(second !== c && second.seq == 1 && !s.acceptsFrame(1))
        #expect(second.options.mode == c.options.mode && second.options.displayID == c.options.displayID)
        #expect(second.requiredTarget == (target ? ProcessIdentity.of(getpid()) : nil))
        // A successful start without a frame must not reset backoff.
        second.interrupted(failure(.failedApplicationConnectionInvalid))
        await drainCallbacks()
        try #require(retries.count == 2)
        retries[1].1.perform()
        let third = try #require(s.capturer)
        c.onFrame(CapturedFrame(jpeg: Data([9]), seq: 9, ts: s.clock.now(), width: 1, height: 1, display: FlightDispatchTests.display))
        await drainCallbacks()
        #expect(s.framesHeld != nil && s.lastFrameSeq == 1)
        third.bound = third.requiredTarget
        frame(s, 2)
        #expect(!s.acceptsFrame(1) && s.acceptsFrame(2) && s.framesHeld == nil)
        third.interrupted(failure(.failedApplicationConnectionInterrupted))
        await drainCallbacks()
        #expect(retries.map(\.0) == [0.5, 1, 0.5])
    }

    @Test func transientFailuresExhaustTheBudgetWithoutASingleFrame() async {
        let (s, c) = await retrying(target: false)
        defer { s.close() }
        let error = failure(.failedApplicationConnectionInterrupted)
        var delays = [Double](), ended = [String]()
        s.events.disconnected = { ended.append($0) }
        s.scheduleCapture = { delay, retry in delays.append(delay); retry.perform() }
        s.startStream = { _ in throw error }
        c.interrupted(error)
        await drainCallbacks()
        #expect(!s.acceptsFrame(nil))
        await FlightDispatchTests().waitUntil { !ended.isEmpty }
        #expect(delays == [0.5, 1, 2, 4, 8])
        #expect(s.stopped && !s.brainVerified && ended == [ClientSession.sharingFailed])
    }

    @Test(arguments: ["permission", "reuse", "closed", "stopped", "replaced", "locked", "socket"])
    func cancelledRetryCannotStartAnotherStream(_ reason: String) async throws {
        let (s, c) = await retrying(target: true)
        defer { s.close() }
        if reason == "reuse" { c.bound?.startSec -= 1 }
        var retry: DispatchWorkItem?
        s.scheduleCapture = { _, work in retry = work }
        c.interrupted(failure(.failedApplicationConnectionInterrupted))
        await drainCallbacks()
        let work = try #require(retry)
        switch reason {
        case "permission": s.canCapture = { false }
        case "closed": s.close()
        case "stopped": s.userStop(); s.resumeInput()
        case "replaced": s.capturer = s.newCapturer()
        case "socket": s.connection.close()
        case "locked":
            let local = NotificationCenter()
            s.desktop = MacDesktop(workspace: local, distributed: local, available: { false }) { [weak s] in s?.close() }
        default: break
        }
        let last = s.capturer
        work.perform()
        await drainCallbacks()
        #expect(s.capturer === last && s.connection.sentFrames == 0 && s.executor.postedCount == 0)
        if !["socket", "replaced"].contains(reason) { #expect(!s.brainVerified) }
    }

    @Test func onlyKnownSystemFailuresAreTemporary() {
        typealias Failure = ScreenCapturer.Failure
        if #available(macOS 15, *) { #expect(Failure(failure(.systemStoppedStream)) == .temporary) }
        #expect(Failure(failure(.failedApplicationConnectionInterrupted)) == .temporary)
        #expect(Failure(failure(.userDeclined)) == .user)
        #expect(Failure(failure(.userStopped)) == .user)
        #expect(Failure(failure(.noCaptureSource)) == .other)
        #expect(Failure(NSError(domain: "other", code: SCStreamError.Code.failedApplicationConnectionInterrupted.rawValue)) == .other)
    }

    @Test func aWorkerSeesTheStopBeforeTheMainQueueDoes() async {
        let poster = RecordingPoster()
        let s = FlightDispatchTests().foregroundSession(poster)
        defer { s.close() }
        let c = s.newCapturer()
        s.capturer = c
        s.capturing = true
        s.work.suspend()
        s.queue = [WireCommand(cmdID: "once", line: "press cmd+r", mode: "drive")]
        s.pump()
        c.interrupted(failure(.userStopped))
        s.work.resume()
        s.work.sync {}
        #expect(poster.log.isEmpty)
        await drainCallbacks()
        await drainCallbacks()
        #expect(!s.inputUnfinished && !s.brainVerified)
    }

    @Test func noLateDataCrossesAUserStop() async {
        let (s, c) = await retrying(target: false)
        defer { s.close() }
        frame(s)
        let frames = s.connection.sentFrames, events = s.connection.sentEvents
        c.interrupted(failure(.userStopped))
        s.sendAudio(Data([0, 0]), seq: 1)
        s.sendText("discard")
        s.publishState(force: true)
        s.handle(Envelope(type: EventType.axQuery, ts: 0, data: ["query_id": "late", "app": "PrivateTestTarget"]))
        frame(s, 2)
        await drainCallbacks()
        await drainCallbacks()
        #expect(s.connection.sentFrames == frames && s.connection.sentEvents == events)
    }

    @Test(arguments: [true, false])
    func spaceChangeCannotRaceTheErrorOrSkipBackoff(_ user: Bool) async {
        let (s, c) = await retrying(target: true)
        defer { s.close() }
        var retries = 0
        s.scheduleCapture = { _, _ in retries += 1 }
        s.watchTargetApp()
        let error = failure(user ? .userStopped : .failedApplicationConnectionInterrupted)
        c.interrupted(error)
        s.workspace.post(name: NSWorkspace.activeSpaceDidChangeNotification, object: nil)
        c.interrupted(error)
        await drainCallbacks()
        s.workspace.post(name: NSWorkspace.didLaunchApplicationNotification, object: nil)
        await drainCallbacks()
        #expect(s.capturer === c && s.brainVerified != user && retries == (user ? 0 : 1))
    }

    @Test(arguments: ["private", "other", "unknown", "invalid", "screen"])
    func secureInputRevokesOnlyExposedControlText(_ scenario: String) async throws {
        let s = await starting(target: scenario != "screen")
        defer { s.close() }
        let hidden = scenario != "other"
        if scenario == "other" { s.executor.frontmostPID = { 999_999 } }
        if scenario == "unknown" { s.executor.frontmostPID = { nil } }
        if scenario == "invalid" { s.executor.frontmostPID = { 0 } }
        var sent = [AXElements]()
        s.connection.sentTap = { if let data = try? $0.payload(AXElements.self) { sent.append(data) } }
        let ref = AXNode.application(pid: 999_998)  // identity only
        let info = AXElementInfo(role: "AXButton", title: "Private label", x: 2, y: 2, w: 12, h: 10, n: 1)
        let snap = ElementSnapshot(role: info.role, name: "Private label", frame: [2, 2, 12, 10], enabled: true, pid: getpid())
        let entry = ElementEntry(info: info, actionable: true, snapshot: snap, ref: ref)
        frame(s)
        let map = try #require(s.latest)
        s.publishState(force: true)
        s.lastFocus = ("AXTextField", "Private label", "Private dialog")
        s.lastFocusAfter = "old"
        s.publishTable(seq: 1, mapping: map, entries: [entry], truncated: false)
        let old = try #require(sent.last?.table)
        s.submittedSearch = ("press", .init(table: old, n: 1))
        s.secureInput = { true }
        s.publishState(force: true)
        #expect((s.lastState?.controls_hidden == true) == hidden)
        #expect((s.lastState?.ax_focus == nil) == hidden)
        #expect((s.lastFocusAfter == nil) == hidden)
        #expect((s.tables.lookup(table: old, n: 1) == nil) == hidden)
        #expect((s.submittedSearch == nil) == hidden)
        frame(s, 2)
        s.publishTable(seq: 2, mapping: map, entries: [entry], truncated: false)
        let received = try #require(sent.last)
        #expect(received.frame_seq == 2)
        #expect((received.elements == [] && received.truncated == true) == hidden)
        let out = ExecOutcome(ok: true, via: "ax-read", observed: ["value": "Private text"])
        let cmd = WireCommand(cmdID: "test", line: "read 2 2", frameSeq: 2, mode: "background")
        #expect((s.commandResult(cmd, out).observed == .object(["via": "ax-read"])) == hidden)
        if hidden {
            let opened = ExecOutcome(ok: true, via: "workspace", observed: ["open": "app", "opened_app": "Private name"])
            #expect(s.commandResult(cmd, opened).observed == .object(["via": "workspace", "open": "app"]))
            let web = ExecOutcome(ok: true, via: "workspace", observed: ["open": "url", "destination": "matched", "title": "private"])
            #expect(s.commandResult(cmd, web).observed == .object(["via": "workspace", "open": "url"]))
        }
        s.secureInput = { false }
        s.publishState(force: true)
        #expect(s.lastState?.controls_hidden == nil)
        if hidden { #expect(s.lastState?.ax_focus == nil && s.tables.lookup(table: old, n: 1) == nil) }
        frame(s, 3)
        s.publishTable(seq: 3, mapping: map, entries: [entry], truncated: false)
        if hidden { #expect(sent.last?.elements == [info] && sent.last?.table != old) }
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

    @Test(arguments: [true, false])
    func pendingControlReadsCannotOutliveSecureInput(_ ended: Bool) async throws {
        let s = await starting(target: true)
        defer { s.close() }
        // This process identity does not exist, so no application is queried.
        s.executor.boundTarget = { ProcessIdentity(pid: 999_999, startSec: 42, startUsec: 0) }
        s.executor.targetAlive = { _ in true }
        s.executor.frontmostPID = { 999_999 }
        s.readingElements = false
        var reply: AXResult?, table: AXElements?
        s.connection.sentTap = {
            if $0.type == EventType.axResult { reply = try? $0.payload(AXResult.self) }
            if $0.type == EventType.axElements { table = try? $0.payload(AXElements.self) }
        }
        s.axWork.suspend()
        frame(s)
        s.handle(Envelope(type: EventType.axQuery, ts: 0, data: ["query_id": "queued"]))
        s.secureInput = { true }
        s.publishState(force: true)
        if ended {
            s.secureInput = { false }
            s.publishState(force: true)
        }
        s.axWork.resume()
        await FlightDispatchTests().waitUntil { reply != nil && table != nil }
        #expect(reply == AXResult(queryID: "queued", app: nil, elements: []))
        #expect(table?.truncated == true && table?.elements == [] && table?.unchanged == nil)
    }

    @Test func anElementQueuedBeforeSecureInputCannotUseItsOldHandle() async throws {
        let (s, _) = FlightDispatchTests().session()
        defer { s.close() }
        s.readingFocus = true
        s.executor.frontmostPID = { getpid() }
        let info = AXElementInfo(role: "AXButton", title: "Test", x: 2, y: 2, w: 12, h: 10, n: 1)
        let snap = ElementSnapshot(role: info.role, name: "Test", frame: [2, 2, 12, 10], enabled: true, pid: 999_999)
        let entry = ElementEntry(info: info, actionable: true, snapshot: snap, ref: AXNode.application(pid: 999_999))
        let ref = WireCommand.ElementRef(table: s.tables.add([entry]), n: 1)
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.work.suspend()
        s.queue = [WireCommand(cmdID: "queued", line: "press #1", frameSeq: 1, mode: "dry-run", element: ref)]
        s.pump()
        let waiting = s.inFlight != nil
        for enabled in [true, false] {
            s.secureInput = { enabled }
            s.publishState(force: true)
        }
        s.work.resume()
        await FlightDispatchTests().waitUntil { result != nil }
        #expect(waiting && result?.error == "stale_target")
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
