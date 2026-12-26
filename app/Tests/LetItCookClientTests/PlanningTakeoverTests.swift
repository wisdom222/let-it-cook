import CoreGraphics
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

@Suite struct PlanningTakeoverTests {
    @MainActor @Test func stopStillReceivesTaskHistoryAndRefusesNewInput() {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        cfg.captureEnabled = false
        let s = verifiedSession(config: cfg)
        defer { s.close() }
        var labels = [String](), tasks = [String](), sent = [Envelope]()
        s.events.label = { labels.append($0.label) }
        s.events.task = { tasks.append($0.runState) }
        s.connection.sentTap = { sent.append($0) }
        s.userStop()
        s.handle(Envelope(type: EventType.labelUpdated, ts: 1, data: ["label": "Paused"]))
        s.handle(Envelope(type: EventType.taskUpdated, ts: 2, data: ["task_id": 1, "state": "stopped"]))
        s.handle(Envelope(type: EventType.confirmRequest, ts: 3,
                          data: ["confirm_id": "old", "summary": "late", "countdown_s": 1]))
        #expect(s.stopped && labels == ["Paused"] && tasks == ["stopped"])
        #expect(sent.last?.type == EventType.confirmReply && sent.last?.data["approved"] == false)
    }

    @MainActor @Test func aFailedRecoveryDisposesThePortAndCannotReenableIt() throws {
        // An ordinary Mach port, never a real input tap.
        let created = CFMachPortCreate(nil, { _, _, _, _ in }, nil, nil)
        let port = try #require(created)
        let source = try #require(CFMachPortCreateRunLoopSource(nil, port, 0))
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
        let t = UserInputTap(clock: SessionClock())
        t.tap = port
        #expect(t.enable { _ in true })
        #expect(!t.enable { _ in false })
        #expect(!CFMachPortIsValid(port) && t.error != nil)
        #expect(!CFRunLoopContainsSource(CFRunLoopGetMain(), source, .commonModes))
        #expect(!t.enable { _ in Issue.record("late reactivation"); return true })
        #expect(UserInputTap.mask & (1 << CGEventType.otherMouseDragged.rawValue) != 0)
    }

    @MainActor @Test func driveLosingTakeoverReleasesInputAndClosesTheWholeSession() async {
        var config = SessionConfig()
        config.mode = .drive
        config.driveConsent = true
        config.captureEnabled = false
        let poster = RecordingPoster()
        let s = verifiedSession(config: config, poster: poster)
        var ended = [String]()
        s.events.stopMicrophone = { ended.append("mic") }
        s.events.disconnected = { ended.append($0) }
        #expect(s.executor.execute(.hold(key: "shift"), mapping: nil).ok)
        s.handle(Envelope(type: EventType.commands, ts: 0,
                          data: ["cmds": [["cmd_id": "in-flight", "line": "wait 500", "mode": "drive"],
                                          ["cmd_id": "pending", "line": "press a", "mode": "drive"]]]))
        #expect(s.inFlight != nil && s.queue.count == 1)
        s.inputUnavailable()
        s.resumeInput()
        #expect(s.stopped && !s.brainVerified && ended.isEmpty)
        s.handle(Envelope(type: EventType.sessionCreated, session: "late", ts: 1, data: ["session": "late"]))
        await drainCallbacks()
        #expect(s.stopped && !s.busy && !s.inputUnfinished && !s.brainVerified)
        #expect(ended == ["mic", ClientSession.inputRequired])
        #expect(poster.log.map(\.0.kind) == [.keyDown, .keyUp])
    }

    @MainActor @Test func optionalTapLossDoesNotDisconnectGuide() async {
        var config = SessionConfig()
        config.mode = .guide
        let s = verifiedSession(config: config, poster: RecordingPoster())
        var messages = [String]()
        s.events.log = { messages.append($0) }
        s.inputUnavailable()
        await drainCallbacks()
        #expect(!s.stopped && s.brainVerified && messages.count == 1)
    }

    @MainActor @Test func stopPendingPlanningBeforeTheFirstCommand() {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureEnabled = false
        let session = verifiedSession(config: cfg)
        session.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": "Thinking"]))
        #expect(session.inFlight == nil && session.queue.isEmpty)
        session.userInput(.interrupt)
        #expect(session.connection.sentEvents == 1)
        session.userInput(.interrupt)
        #expect(session.connection.sentEvents == 1)
        session.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": "Paused"]))
        session.handle(Envelope(type: EventType.labelUpdated, ts: 1, data: ["label": "Thinking"]))
        session.userInput(.interrupt)
        #expect(session.connection.sentEvents == 2)
    }

    @MainActor @Test func takeoverUsesTheExistingInputThresholdAndStopsLateCommands() {
        var config = SessionConfig()
        config.mode = .dryRun
        let s = verifiedSession(config: config)
        let tap = UserInputTap(clock: s.clock)
        tap.agentBusy = { s.acceptsTakeover }
        tap.onDecision = { d, _ in s.userInput(d) }
        s.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": "Thinking"]))
        #expect(s.acceptsTakeover)
        #expect(tap.handle(ObservedInput(kind: .keyDown, userData: LetItCook.eventTag, time: 0)) == .ignore)
        for i in 0..<8 {
            tap.handle(ObservedInput(kind: .mouseMove, time: 0.01 * Double(i), x: 12 * Double(i), y: 0))
        }
        #expect(!s.acceptsTakeover && s.connection.sentEvents == 1)
        s.handle(Envelope(type: EventType.labelUpdated, ts: 1, data: ["label": "Working"]))
        s.handle(Envelope(type: EventType.commands, ts: 1,
                          data: ["cmds": [["cmd_id": "late", "line": "click 10 10", "mode": "dry-run"]]]))
        #expect(!s.acceptsTakeover && !s.busy && s.queue.isEmpty && s.connection.sentEvents == 1)
        s.handle(Envelope(type: EventType.labelUpdated, ts: 2, data: ["label": "Paused"]))
        #expect(!s.acceptsTakeover)
        s.handle(Envelope(type: EventType.labelUpdated, ts: 3, data: ["label": "Working"]))
        #expect(s.acceptsTakeover)
    }

    @MainActor @Test func typingDuringGuideBackgroundOrConfirmationDoesNotCancelTheTask() {
        for mode in InputMode.allCases {
            var config = SessionConfig()
            config.mode = mode
            let s = verifiedSession(config: config)
            #expect(!s.acceptsTakeover)
            s.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": "Thinking"]))
            #expect(s.acceptsTakeover == (mode == .dryRun || mode == .drive))
            s.handle(Envelope(type: EventType.labelUpdated, ts: 1, data: ["label": "Waiting for you"]))
            #expect(!s.acceptsTakeover)
            s.handle(Envelope(type: EventType.labelUpdated, ts: 2, data: ["label": "Listening"]))
            #expect(!s.acceptsTakeover)
        }
    }
}
