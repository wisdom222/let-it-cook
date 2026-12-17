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
        if replace {
            s.capturer = s.newCapturer()
        } else {
            source.stop()
            source.onError?("capture stopped: the target app exited")
            await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
        }
        #expect(!s.inputUnfinished && !s.acceptsFrame(7) && s.latest == nil)
        #expect(s.pendingElements == nil && s.tables.latest == nil && !s.history.contains(7))
        #expect(s.executor.postedCount == 0)
        s.close()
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
        let session = ClientSession(config: SessionConfig())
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
        #expect(session.framesHeld == nil)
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
}
