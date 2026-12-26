import AppKit
import Testing
@testable import LetItCookClient
@testable import LetItCookCore
@testable import LetItCookApp

/// After a lost connection the companion recovers by itself: it says so in a
/// few words (40 characters at most), the card has the whole reason, it
/// retries on its own and says when it is back or when it gave up. No socket
/// opens here: sessions are never started and the brain never runs.
@MainActor
struct CompanionRecoveryTests {
    /// An app whose brain "fails to start" on every retry, with retries run
    /// at once instead of after their delay.
    func app() -> (AppState, () -> Int, () -> [Double]) {
        let state = onboardingState()
        state.autoStartBrain = true
        state.brainURL = "ws://127.0.0.1:8785/v1/session"
        var starts = 0
        var delays: [Double] = []
        state.ensureBrain = { _, done in
            starts += 1
            done(.failed("The brain could not start."))
        }
        state.scheduleReconnect = { delay, work in
            delays.append(delay)
            work.perform()
        }
        return (state, { starts }, { delays })
    }

    /// A session that is wired like a real one but never started.
    func session(_ state: AppState) -> ClientSession {
        let s = ClientSession(config: SessionConfig())
        s.brainVerified = true
        state.session = s
        state.wire(s)
        return s
    }

    @Test func aLostConnectionRetriesByItselfThenSaysItGaveUp() {
        let (state, starts, delays) = app()
        let s = session(state)
        state.status = .connected
        state.overlay.model.set(state: .working, text: "Working")

        s.events.disconnected("The network connection was lost.")

        // Every try ran on its own, backing off, and then it stopped.
        #expect(starts() == 5)
        #expect(delays() == [0.5, 1, 2, 4, 8])
        #expect(state.reconnectAttempt == 0)
        // The companion says it plainly and within its limit; the card has the reason.
        #expect(state.overlay.model.state == .error)
        #expect(state.overlay.model.labelText == "Can't reach the brain")
        #expect(state.answerIsProblem)
        #expect(state.answer?.contains("after 5 tries") == true)
        #expect(state.answer?.contains("The brain could not start.") == true)
    }

    @Test func comingBackSaysSo() {
        let (state, _, _) = app()
        state.ensureBrain = { _, _ in }  // the retry is still connecting
        let s = session(state)
        state.status = .connected
        s.events.disconnected("The network connection was lost.")
        #expect(state.reconnectAttempt == 1)
        #expect(state.overlay.model.labelText == "Lost the brain. Reconnecting")
        #expect(state.answer?.contains("The network connection was lost.") == true)

        let back = session(state)  // the retry's session opens
        back.events.connected(SessionCreated(session: "s2"))
        #expect(state.status == .connected && state.reconnectAttempt == 0)
        #expect(state.overlay.model.state == .done && state.overlay.model.labelText == "Back online")
        #expect(state.answerIsProblem && state.answer?.contains("connected to the brain again") == true)
    }

    @Test(arguments: ["launch", "handshake", "escape", "view", "hold", "replay"])
    func stopWhileStartingDoesNotLeaveARequestOrASpinner(_ phase: String) {
        let (state, starts, _) = app()
        state.status = .connecting
        state.pendingText = ["scroll down", PendingText(text: "replay", replay: true)]
        state.demo = .running
        state.forcedMode = .dryRun
        let s = session(state)
        defer { s.close() }
        s.capturing = true
        s.capturer = ScreenCapturer(options: CaptureOptions(), clock: s.clock)
        s.readingFocus = true
        s.executor.frontmostPID = { getpid() }
        var sent = [Envelope]()
        s.connection.sentTap = { if $0.type == EventType.inputTextAppend { sent.append($0) } }
        switch phase {
        case "launch": state.session = nil
        case "handshake", "escape":
            s.brainVerified = false
            s.connection.task = URLSession.shared.webSocketTask(with: s.connection.url)
        default:
            if phase == "replay" { s.capturing = false }
            s.events.connected(SessionCreated(session: "started"))
            if phase == "replay" {
                #expect(sent.count == 2 && sent.first?.data["replay"] == nil && sent.last?.data["replay"]?.bool == true)
                return
            }
            #expect(s.inputUnfinished && state.pendingText.isEmpty)
        }
        switch phase {
        case "hold": s.heldFrames(.noBounds, since: 0)
        case "escape": s.userInput(.killAll)
        default: state.stop()
        }
        if ["launch", "handshake", "escape"].contains(phase) {
            s.events.connected(SessionCreated(session: "late"))
            #expect(state.status == .off && state.session == nil && s.connection.task == nil)
        }
        #expect(state.demo != .running && state.forcedMode == nil)
        #expect(state.pendingText.isEmpty && !s.inputUnfinished && sent.isEmpty && starts() == 0)
    }

    @Test(arguments: [false, true])
    func inputPermissionLossDoesNotRetry(_ connected: Bool) {
        let (state, starts, _) = app()
        let s = session(state)
        state.status = connected ? .connected : .connecting
        s.events.disconnected("Drive requires Input Monitoring")
        #expect(starts() == 0 && state.reconnectAttempt == 0)
        #expect(state.status == .unreachable("Drive requires Input Monitoring"))
        #expect(state.overlay.model.labelText == "Drive requires Input Monitoring")
    }

    @Test func aSessionClosedOnPurposeDoesNotRecover() {
        let (state, starts, _) = app()
        let old = session(state)
        state.status = .connected
        _ = session(state)  // replaced (a reconnect for a mode change)
        old.events.disconnected("closed (1000)")
        #expect(starts() == 0 && state.reconnectAttempt == 0 && state.status == .connected)
    }

    @Test func systemStopEndsTheTaskWithoutStartingAnotherConnection() {
        let (state, starts, delays) = app()
        let s = session(state)
        state.status = .connected
        state.wantsLive = true
        state.brainSession = "s"
        state.taskUpdated(TaskUpdated(taskID: "task", state: "active", title: "example"))
        state.pendingText = ["pending"]
        let why = "Sharing stopped. Reconnect to share."
        s.events.disconnected(why)
        s.events.disconnected("late socket error")
        #expect(starts() == 0 && delays().isEmpty)
        #expect(state.tasks.first?.state == "stopped" && state.pendingText.isEmpty)
        #expect(state.session == nil && !state.wantsLive && state.status == .off)
        #expect(state.overlay.model.labelText == why)
        #expect(state.sharingPaused)
        state.draft = "draft"
        state.ask(state.draft)
        #expect(state.draft == "draft" && state.pendingText.isEmpty)
        state.defaults.removeObject(forKey: "sharingPaused")
    }

    @Test func anExplicitResumeIsNeededEvenAfterRelaunch() throws {
        let suite = "ai.letitcook.sharing-tests." + UUID().uuidString
        let store = try #require(UserDefaults(suiteName: suite))
        defer { store.removePersistentDomain(forName: suite) }
        let old = AppState(store: store)
        old.status = .connected
        session(old).events.disconnected(ClientSession.sharingStopped)
        let state = AppState(store: store)
        state.autoStartBrain = true
        state.brainURL = "ws://127.0.0.1:8785/v1/session"
        state.consent = Disclosure.Consent(accepted: Set(state.recipients(includeLive: false)))
        var starts = 0
        state.ensureBrain = { _, _ in starts += 1 }
        state.connect()
        state.reconnect(injected: "generated event")
        #expect(state.sharingPaused && starts == 0 && !state.listening && !state.live)
        state.reconnect(injected: nil)
        #expect(!state.sharingPaused && starts == 1 && state.status == .connecting)
    }

    @Test(arguments: ["retry", "starting", "locked"])
    func leavingTheDesktopCancelsEvenAnOutstandingConnection(_ path: String) {
        let (state, starts, _) = app()
        let local = NotificationCenter()
        var active = path != "locked"
        state.desktop = MacDesktop(workspace: local, distributed: local, available: { active }) { [weak state] in
            state?.leaveDesktop()
        }
        var delayed: DispatchWorkItem?
        var ready: ((BrainProcess.Outcome) -> Void)?
        state.scheduleReconnect = { _, work in delayed = work }
        if path == "starting" { state.ensureBrain = { _, callback in ready = callback } }
        state.pendingText = ["pending"]
        if path == "retry" {
            let s = session(state)
            state.status = .connected
            s.events.disconnected("Disconnected")
            #expect(state.reconnectAttempt == 1 && delayed != nil)
        } else { state.connect() }
        if path != "locked" {
            state.brainSession = "s"
            for status in ["active", "queued", "done"] {
                state.taskUpdated(TaskUpdated(taskID: status, state: status, title: "example"))
            }
            local.post(name: NSWorkspace.willSleepNotification, object: nil)
            #expect(state.tasks.map(\.state) == ["done", "stopped", "stopped"])
            #expect(state.tasks.allSatisfy { $0.ended != nil })
        }
        active = true
        delayed?.perform()
        ready?(.failed("late"))
        #expect(starts() == 0 && state.reconnectAttempt == 0)
        #expect(state.session == nil && state.status == .off && state.current == nil && state.pendingText.isEmpty)
    }

    @Test func aLongErrorFitsTheCompanionAndTheCardHasItAll() throws {
        let (state, _, _) = app()
        let s = session(state)
        state.showAnswer("The invoice total is 120 EUR.")
        #expect(!state.answerIsProblem)
        let message = "Task failed: ProviderError: HTTP 429 from api.example.com: rate limit reached for requests per minute"
        s.handle(try Envelope(type: EventType.error, ts: 0, data: JSONValue.from(ErrorEvent(code: "task", message: message))))
        #expect(state.answer == message && state.answerIsProblem)
        // A short error is all on the companion: the answer stays.
        state.showAnswer("The invoice total is 120 EUR.")
        s.handle(try Envelope(type: EventType.error, ts: 0, data: JSONValue.from(ErrorEvent(code: "audio_empty", message: "No audio: hold the talk keys"))))
        #expect(state.answer == "The invoice total is 120 EUR." && !state.answerIsProblem)
    }
}
