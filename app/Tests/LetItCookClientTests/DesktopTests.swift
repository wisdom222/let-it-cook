import AppKit
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

@MainActor struct DesktopTests {
    @Test func onlyTheActiveUnlockedLoginCanStart() {
        let active = kCGSessionOnConsoleKey as String, login = kCGSessionLoginDoneKey as String
        let locked = "CGSSessionScreenIsLocked"
        #expect(MacDesktop.available([active: true, login: true]))
        #expect(MacDesktop.available([active: true, login: true, locked: false]))
        #expect(!MacDesktop.available([active: true, login: true, locked: true]))
        #expect(!MacDesktop.available([active: true, login: true, locked: "unknown"]))
        #expect(!MacDesktop.available([active: false, login: true]))
        #expect(!MacDesktop.available([active: true, login: false]))
        #expect(!MacDesktop.available(nil))
    }

    @Test func observesOnlyTheSystemTransitionsUntilReleased() {
        let workspace = NotificationCenter(), distributed = NotificationCenter()
        var hits = 0
        var watch: MacDesktop? = MacDesktop(workspace: workspace, distributed: distributed, available: { true }) { hits += 1 }
        #expect(watch?.check() == true)
        func transitions() {
            workspace.post(name: NSWorkspace.sessionDidResignActiveNotification, object: nil)
            workspace.post(name: NSWorkspace.willSleepNotification, object: nil)
            distributed.post(name: .init("com.apple.screenIsLocked"), object: nil)
            distributed.post(name: .init("com.apple.screensaver.didstart"), object: nil)
        }
        transitions()
        workspace.post(name: NSWorkspace.didWakeNotification, object: nil)
        distributed.post(name: .init("com.apple.screenIsUnlocked"), object: nil)
        #expect(hits == 4)
        let released = { [weak watch] in watch == nil }
        watch = nil
        transitions()
        #expect(released() && hits == 4)
    }

    @Test(arguments: ["notification", "audio", "text", "state", "reply", "queued"])
    func lossCancelsTheSessionEvenBeforeTheNotification(_ path: String) async {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureEnabled = false
        let poster = RecordingPoster(), overlay = OverlayController()
        let s = verifiedSession(config: cfg, overlay: overlay, poster: poster)
        let notifications = NotificationCenter()
        var active = true, leaves = 0
        s.desktop = MacDesktop(workspace: notifications, distributed: notifications, available: { active }) { [weak s] in
            leaves += 1
            s?.close()
        }
        s.latest = Mapping(shotW: 100, shotH: 100, display: FlightDispatchTests.display)
        s.history.record(seq: 1, ts: 0, changedRect: nil)
        s.readingFocus = true
        s.lastFocus = ("AXButton", "Old", "")
        s.lastState = ClientState(held: [], frontmostApp: "Test", pointerX: 0, pointerY: 0)
        s.handle(Envelope(type: EventType.liveState, ts: 0, data: ["on": true]))
        overlay.model.requestConfirm(id: "send", summary: "Send", countdown: 10)
        overlay.model.caption("private")
        #expect(s.executor.execute(.hold(key: "shift"), mapping: nil).ok)
        let commands = Envelope(type: EventType.commands, ts: 0,
                                data: ["cmds": [["cmd_id": "first", "line": "wait 100", "mode": "drive"],
                                                ["cmd_id": "next", "line": "press a", "mode": "drive"]]])
        s.handle(commands)
        #expect(s.busy && s.queue.count == 1)
        active = false
        switch path {
        case "notification": notifications.post(name: .init("com.apple.screenIsLocked"), object: nil)
        case "audio": s.sendAudio(Data([1, 0]), seq: 1)
        case "text": s.sendText("new request")
        case "reply": s.handle(commands)
        case "queued": s.inFlight = nil; s.pump()
        default: s.publishState()
        }
        active = true
        notifications.post(name: .init("com.apple.screenIsUnlocked"), object: nil)
        s.resumeInput()
        s.sendAudio(Data([1, 0]), seq: 2)
        s.sendText("late")
        s.handle(commands)
        await drainCallbacks()
        #expect(leaves == 1 && s.stopped && !s.brainVerified && !s.inputUnfinished)
        #expect(s.connection.sentFrames == 0 && s.connection.sentEvents == 0)
        #expect(s.latest == nil && s.history.latest == nil && s.lastState == nil && s.lastFocus == nil)
        #expect(s.live == nil && overlay.model.confirm == nil && overlay.model.bubble == nil)
        #expect(poster.log.map(\.0.kind) == [.keyDown, .keyUp])
    }

    @Test(arguments: [InputMode.drive, .background])
    func losingTheDesktopInTheMiddleOfAChordReleasesOnlyWhatWasSent(_ mode: InputMode) async {
        final class Log: EventPoster {
            var events = [OSEvent]()
            func post(_ e: OSEvent, to target: PostTarget) { events.append(e) }
        }
        let poster = Log()
        var cfg = SessionConfig()
        cfg.mode = mode
        cfg.captureMode = .screen
        cfg.driveConsent = true
        cfg.captureEnabled = false
        let s = verifiedSession(config: cfg, poster: poster)
        s.executor.preferAX = false
        s.executor.frontmostPID = { .max }
        s.desktop = MacDesktop(workspace: NotificationCenter(), distributed: NotificationCenter(),
                               available: { poster.events.isEmpty }) { [weak s] in s?.close() }
        s.queue = ["press cmd+f", "press a"].map { WireCommand(cmdID: $0, line: $0, mode: mode.rawValue) }
        s.pump()
        await withCheckedContinuation { done in s.work.async { done.resume() } }
        await drainCallbacks()
        #expect(s.stopped && !s.inputUnfinished && s.connection.sentEvents == 0)
        #expect(poster.events.map(\.kind) == [.keyDown, .keyUp])
        #expect(poster.events.compactMap(\.key) == ["cmd", "cmd"])
    }

    @Test func aLocalWaitChecksForInterruptionBeforeAnotherLine() {
        let exec = Executor(mode: .background, poster: RecordingPoster())
        var checks = 0
        _ = MacDesktop.protect(exec) { checks += 1; return checks == 1 }
        #expect(!exec.execute(.wait(ms: 100), mapping: nil).ok)
        #expect(checks == 2)
    }

    @Test func aLocalBatchNeverResumesAfterALostDesktop() {
        let poster = RecordingPoster()
        let exec = Executor(mode: .background, poster: poster)
        exec.preferAX = false
        exec.frontmostPID = { .max }
        var restored = false
        let active = MacDesktop.protect(exec) { restored || poster.log.isEmpty }
        #expect(active())
        #expect(!exec.execute(.press(keys: ["cmd", "f"]), mapping: nil).ok)
        restored = true
        #expect(!active())
        exec.releaseAll()
        #expect(!exec.execute(.press(keys: ["tab"]), mapping: nil).ok)
        #expect(poster.log.map(\.0.kind) == [.keyDown, .keyUp])
        #expect(poster.log.compactMap(\.0.key) == ["cmd", "cmd"])
    }
}
