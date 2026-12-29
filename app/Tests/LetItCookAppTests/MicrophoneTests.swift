import Foundation
import Testing
@testable import LetItCookApp
@testable import LetItCookClient
@testable import LetItCookCore

@MainActor @Suite struct MicrophoneTests {
    final class Input: MicrophoneStreaming {
        var onChunk: ((Data) -> Void)?
        var onLevel: ((Double) -> Void)?
        var deviceID: UInt32?
        var fails = false
        var accessError: MicStreamer.AccessError?
        var now = 1.0
        var stops = 0
        var resets = 0
        var events = [String]()
        var tail: Data?
        func start() throws {
            if let accessError { throw accessError }
            if fails { throw CocoaError(.featureUnsupported) }
        }
        func stop() { stops += 1; if let tail { onChunk?(tail) } }
        func discardBufferedAudio() { resets += 1 }
        func emit(_ data: Data = Data(repeating: 0, count: 1920)) { onChunk?(data) }
    }

    let mic = Input()
    let state: AppState
    let session: ClientSession

    init() {
        state = onboardingState(mic: mic)
        state.audioClock = { [mic] in mic.now }
        state.consent = Disclosure.Consent(accepted: Set(state.recipients(includeLive: true)))
        var config = SessionConfig()
        config.captureEnabled = false
        config.inputTap = false
        session = ClientSession(config: config, overlay: state.overlay)
        state.session = session
        state.wire(session)
        session.handle(Envelope(type: EventType.sessionCreated, session: "test", ts: 0, data: ["session": "test", "services": [:], "audio_cancel": true]))
        session.stateTimer?.invalidate()  // no periodic app or cursor reads during this synthetic test
        session.connection.sentTap = { [mic] in mic.events.append($0.type) }
    }

    func tick(_ seconds: Double) {
        mic.now += seconds
        state.checkMicrophoneAudio()
    }

    @Test(arguments: ["STOP!", "cancel", "please stop", "停止", " 停下。 ", "取消当前任务", "取消當前任務", "请停止操作", "请停一下"])
    func typedStopReleasesTheMicWithoutSendingARequest(_ words: String) {
        defer { session.close() }
        state.startListening()
        state.draft = words
        state.ask(words)
        #expect(mic.stops == 1 && state.audioTake == nil && !state.listening)
        #expect(session.stopped && mic.events == [EventType.inputNack])
        #expect(state.draft.isEmpty && state.pendingText.isEmpty)
    }

    @Test func aTalkKeyReleaseOnlyEndsTheTakeItStarted() {
        defer { session.close() }
        let key = Shortcut(keyCode: 6, modifiers: [.cmd])
        state.companion.talk = key
        func apply(_ layout: ShortcutLayout) {
            state.shortcutLayout = layout
            state.applyShortcuts(systemHolds: { _ in false }) { _, _ in true }
        }
        let german = ShortcutLayout(command: [6: "y"])
        apply(german)
        state.startListening(shortcut: key)
        mic.emit()
        apply(german)
        state.releaseTalkKey(.defaultTalk)
        #expect(state.listening && mic.stops == 0)
        apply(.ansi)  // the same position becomes Undo
        #expect(!state.listening && mic.stops == 1 && mic.events == ["input.audio.cancel"])
        #expect(state.audioSeq == 0 && state.overlay.model.state != .listening)
        state.startListening(shortcut: key)
        #expect(!state.listening)
        state.startListening()  // the microphone button
        apply(german)
        state.startListening(shortcut: key)
        state.releaseTalkKey(key)
        #expect(state.listening && mic.stops == 1)
        state.stopListening(cancel: true)
        state.startListening(shortcut: key)
        mic.emit()
        state.releaseTalkKey(key)
        #expect(!state.listening && mic.events == ["input.audio.cancel", "input.audio.cancel", "input.audio.end"])
    }

    @Test func typedStopDuringStartupCancelsTheOldConnectionAndKeepsLiteralRequests() {
        session.close()
        state.session = nil
        state.status = .off
        var done: ((BrainProcess.Outcome) -> Void)?
        state.ensureBrain = { _, reply in done = reply }
        state.ask("stop the timer")
        state.ask("不要停止")
        state.ask("“停止”")
        state.ask("stop", replay: true)
        #expect(state.pendingText.map(\.text) == ["stop the timer", "不要停止", "“停止”", "stop"])
        state.ask("停止当前任务")
        done?(.failed("late response"))
        #expect(state.pendingText.isEmpty && state.status == .off && state.session == nil)
    }

    @Test(arguments: ["talk", "live"])
    func anOpenSelectionIsOnlyForReading(_ mode: String) {
        state.attachSelection = true
        state.quote = SelectedText(text: "click 20 40", source: "Notes",
                                   owner: ProcessIdentity(pid: -1, startSec: 1, startUsec: 1), session: "test")
        state.draft = "press return"
        if mode == "talk" { state.startListening() } else { state.setLive(true) }
        #expect(!state.listening && !state.live && state.audioTake == nil && mic.events.isEmpty)
        state.submitSelection()  // a stale source must never fall back to the normal command path
        #expect(state.quote != nil && state.draft == "press return" && mic.events.isEmpty)
        state.discardQuote()
        #expect(state.draft.isEmpty)
    }

    func drain() async {
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
    }

    @Test(arguments: ["talk", "live", "connecting", "late", "already", "release", "timer"])
    func lockDropsTheTakeAndDoesNotResumeAfterUnlock(_ path: String) async {
        let local = NotificationCenter()
        var active = path != "already"
        state.desktop = MacDesktop(workspace: local, distributed: local, available: { active }) { [weak state] in
            state?.leaveDesktop()
        }
        state.wire(session)
        if path == "connecting" { state.status = .connecting }
        if path == "talk" || path == "release" { state.startListening() } else { state.setLive(true) }
        if path == "live" || path == "late" {
            session.handle(Envelope(type: EventType.liveState, session: "test", ts: 1, data: ["on": true, "audio_kind": 4]))
        }
        if path != "already" {
            #expect(state.audioTake != nil)
            mic.emit()
            mic.tail = Data([0, 0])
            state.pendingText = ["queued"]
            state.showAnswer("reply")
            state.wantsLive = true
            state.overlay.model.requestConfirm(id: "send", summary: "Send", countdown: 10)
            active = false
            switch path {
            case "late": await drain()
            case "release": state.stopListening()
            case "timer": state.checkMicrophoneAudio()
            default: local.post(name: .init("com.apple.screenIsLocked"), object: nil)
            }
        }
        active = true
        local.post(name: .init("com.apple.screenIsUnlocked"), object: nil)
        session.events.connected(SessionCreated(session: "late"))
        state.stopListening()
        await drain()
        #expect(!state.listening && !state.live && !state.wantsLive && state.audioTimer == nil)
        #expect(state.audioTake == nil && mic.stops == (path == "already" ? 0 : 1))
        #expect(state.session == nil && state.status == .off && session.stopped)
        #expect(state.answer == nil && state.overlay.model.confirm == nil && state.pendingText.isEmpty)
        #expect(state.overlay.model.state == .idle)
        #expect(session.connection.sentFrames == 0 && mic.events.allSatisfy { $0 == "live.start" })
    }

    @Test func latePacketsAndAFinalTailAreOrderedBeforeSubmit() async {
        defer { session.close() }
        var sizes = [JSONValue]()
        session.connection.sentTap = { [mic] in
            mic.events.append($0.type)
            if let size = $0.data["audio_bytes"] { sizes.append(size) }
        }
        state.startListening()
        let previous = mic.onChunk
        mic.tail = Data([0, 0])
        mic.emit()
        state.stopListening()
        #expect(mic.events == ["input.audio.end"] && state.audioSeq == 2)
        state.startListening()
        previous?(Data([1, 2]))
        await drain()
        #expect(state.audioSeq == 2)
        mic.emit()
        await drain()
        #expect(state.audioSeq == 3)
        state.stopListening()
        #expect(state.audioSeq == 4 && mic.stops == 2)
        #expect(sizes == [1922, 1922])
    }

    @Test(arguments: [Data(), Data([1])], [false, true])
    func damagedPacketsInvalidateOnlyTheirRecording(_ bad: Data, _ atRelease: Bool) async {
        defer { session.close() }
        state.startListening()
        mic.emit()
        await drain()
        if atRelease { mic.tail = bad } else { mic.emit(bad); mic.emit() }
        state.stopListening()
        #expect(mic.events == ["input.audio.cancel"] && state.audioSeq == 1)
        #expect(state.overlay.model.labelText == AppState.talkMicStopped)
        mic.tail = nil
        state.startListening()
        mic.emit()
        state.stopListening()
        #expect(mic.events == ["input.audio.cancel", "input.audio.end"] && state.audioSeq == 2)
    }

    @Test func silentPCMCountsAndAnInterruptedRecordingIsDiscardedEvenAfterRecovery() async {
        defer { session.close() }
        state.startListening()
        for _ in 0..<4 { tick(1.8); mic.emit(); await drain() }
        #expect(state.overlay.model.state == .listening && state.audioSeq == 4)
        tick(2.1)
        #expect(state.overlay.model.labelText == AppState.noAudioWarning)
        mic.emit()
        await drain()
        #expect(state.overlay.model.state == .listening)
        state.stopListening()
        #expect(mic.events == ["input.audio.cancel"])
        #expect(state.overlay.model.labelText == AppState.talkMicStopped)
    }

    @Test(arguments: [false, true])
    func prolongedStallClosesExactlyOnce(_ live: Bool) {
        defer { session.close() }
        if live { state.setLive(true) } else { state.startListening() }
        tick(1)
        mic.emit(Data())
        mic.emit(Data([0]))
        tick(1)
        #expect(state.overlay.model.labelText == AppState.noAudioWarning)
        state.overlay.model.advance(pointer: .zero, now: BuddyModel.now + 5)
        tick(3)
        #expect(state.overlay.model.labelText == AppState.noAudioWarning)
        tick(7)
        tick(10)
        state.stopListening()
        #expect(!state.live && !state.listening && mic.stops == 1 && state.audioTimer == nil)
        #expect(mic.events == (live ? ["live.start", "live.stop"] : ["input.audio.cancel"]))
        #expect(state.overlay.model.labelText == (live ? AppState.liveMicStopped : AppState.talkMicStopped))
    }

    @Test func microphoneStatusNeverAnswersAConfirmation() async {
        defer { session.close() }
        state.setLive(true)
        var replies = 0
        state.overlay.model.onConfirm = { _, _ in replies += 1 }
        state.overlay.model.requestConfirm(id: "confirm", summary: "Send", countdown: 30)
        tick(2.1)
        mic.emit()
        await drain()
        tick(12.1)
        session.handle(Envelope(type: EventType.liveState, session: "test", ts: 1, data: ["on": false]))
        #expect(state.overlay.model.confirm != nil && replies == 0 && !state.live)
    }

    @Test(arguments: [false, true])
    func liveDropsPacketsFromBeforeTheAcknowledgement(_ tagged: Bool) async {
        defer { session.close() }
        state.setLive(true)
        mic.emit()
        #expect(session.microphoneKind == .pcm16)
        let payload: JSONValue = tagged ? ["on": true, "audio_kind": 4] : ["on": true]
        session.handle(Envelope(type: EventType.liveState, session: "test", ts: 1, data: payload))
        #expect(mic.resets == 1)
        #expect(session.microphoneKind == (tagged ? .livePCM16 : .pcm16))
        await drain()
        #expect(state.audioSeq == 0)
        mic.emit()
        session.handle(Envelope(type: EventType.liveState, session: "test", ts: 2, data: payload))
        await drain()
        #expect(state.audioSeq == 1 && mic.resets == 1)
        state.endLive(notify: true)
        #expect(state.audioTake == nil && session.microphoneKind == .pcm16)
    }

    @Test(arguments: ["stall", "invalid", "overflow"])
    func lostLiveAudioEndsTheStreamBeforeResuming(_ issue: String) async {
        defer { session.close() }
        state.setLive(true)
        session.handle(Envelope(type: EventType.liveState, session: "test", ts: 1, data: ["on": true, "audio_kind": 4]))
        switch issue {
        case "stall": mic.now += MicrophoneTake.warning; mic.emit()
        case "invalid": mic.emit(Data())
        default: for _ in 0..<51 { mic.emit() }
        }
        await drain()
        #expect(!state.live && state.audioTake == nil && state.audioSeq == 0)
        #expect(mic.events == ["live.start", "live.stop"] && mic.stops == 1)
        #expect(state.overlay.model.labelText == AppState.liveMicStopped)
    }

    @Test func onlyTheLatestLiveStartCanOpenOrCloseTheMicrophone() async throws {
        defer { session.close() }
        var starts = [String]()
        session.connection.sentTap = { if $0.type == EventType.liveStart { starts.append($0.id) } }
        func reply(_ id: String, _ on: Bool) {
            session.handle(Envelope(type: EventType.liveState, session: "test", ts: 1, data: [
                "on": .bool(on), "audio_kind": 4, "request_id": .string(id)
            ]))
        }
        state.setLive(true)
        let first = try #require(starts.first)
        state.setLive(false)
        reply(first, true)
        #expect(!state.live && session.live == nil)
        state.setLive(true)
        let second = try #require(starts.last)
        #expect(first != second && starts.count == 2)
        reply(first, true)
        reply(first, false)
        mic.emit()
        await drain()
        #expect(state.live && session.live == nil && state.audioSeq == 0)
        reply(second, true)
        reply(first, false)
        mic.emit()
        await drain()
        #expect(state.live && session.live?.request_id == second && state.audioSeq == 1)
        reply(second, false)
        reply(second, true)
        #expect(!state.live && session.live == nil && mic.stops == 2)
    }

    @Test(arguments: [true, false])
    func changingRecipientsDuringLiveClosesTheMicAndHonorsCancel(_ stop: Bool) {
        defer { session.close() }
        state.setLive(true)
        #expect(state.live && state.audioTake != nil)
        state.consent = Disclosure.Consent()
        var prompts = 0
        state.showDisclosure = { prompts += 1 }
        state.connect()
        #expect(prompts == 1 && state.status == .off && state.wantsLive)
        #expect(!state.live && mic.stops == 1 && state.audioTake == nil && state.audioTimer == nil)
        if stop { state.stop() } else { state.setLive(false) }
        #expect(!state.wantsLive)
    }

    @Test func switchingToLiveDiscardsTheUnfinishedUtterance() {
        defer { session.close() }
        state.startListening()
        mic.emit()
        state.setLive(true)
        #expect(mic.events == ["input.audio.cancel", "live.start"] && state.audioSeq == 0)
        state.endLive(notify: true)
    }

    @Test func noPacketAfterAHardTimeoutCanRestartTheClock() {
        defer { session.close() }
        state.startListening()
        mic.now += MicrophoneTake.timeout
        mic.emit()
        state.checkMicrophoneAudio()
        #expect(!state.listening && mic.events == ["input.audio.cancel"])
    }

    @Test(arguments: [MicStreamer.AccessError.denied, .restricted, .pending])
    func missingAccessDoesNotStartLiveOrSubmitAudio(_ issue: MicStreamer.AccessError) {
        defer { session.close() }
        session.userStop()
        mic.events.removeAll()
        mic.accessError = issue
        state.setLive(true)
        state.startListening()
        state.stopListening()
        #expect(!state.live && !state.listening && state.audioTimer == nil && state.audioTake == nil)
        #expect(session.stopped && mic.events.isEmpty && state.overlay.model.labelText == issue.rawValue)
        if issue != .pending { #expect(state.answerKind == .problem && state.answer?.lowercased().contains("type your request") == true) }
    }

    @Test func failedStartAndEscapeLeaveNoRunningTapOrTranscript() {
        defer { session.close() }
        mic.fails = true
        state.startListening()
        #expect(!state.listening && state.audioTake == nil && state.audioTimer == nil)
        mic.fails = false
        state.startListening()
        mic.emit()
        session.userStop()
        state.stopListening()
        #expect(!state.listening && state.audioTake == nil)
        #expect(mic.events == ["computer.input.nack"] && state.audioSeq == 0)
    }

    @Test func switchingSessionsNeverSubmitsAnOldRecording() async {
        defer { session.close() }
        state.startListening()
        let old = mic.onChunk
        mic.emit()
        state.session = ClientSession(config: SessionConfig())
        old?(Data([1, 2]))
        await drain()
        state.stopListening()
        #expect(!state.listening && mic.stops == 1 && state.audioSeq == 0 && mic.events.isEmpty)
    }
}
