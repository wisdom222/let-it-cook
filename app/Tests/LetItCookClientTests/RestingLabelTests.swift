import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

/// Public #1242: the brain's resting label is "Listening" whether or not the
/// microphone is open. The companion shows it only while the microphone is
/// capturing. Offline: an overlay that is never shown, no microphone.
@MainActor @Suite struct RestingLabelTests {
    func session() -> ClientSession {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        cfg.inputTap = false
        cfg.captureEnabled = false
        return verifiedSession(config: cfg, overlay: OverlayController())
    }

    func label(_ s: ClientSession, _ label: String, detail: String? = nil) {
        let data: JSONValue = detail.map { ["label": .string(label), "detail": .string($0)] } ?? ["label": .string(label)]
        s.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: data))
    }

    func liveState(_ s: ClientSession, _ on: Bool) {
        s.handle(Envelope(type: EventType.liveState, ts: 0, data: ["on": .bool(on)]))
    }

    @Test func previewsOnlyReplaceTheCurrentBubbleAndNeverFireTheFinalCallbacks() throws {
        var cfg = SessionConfig()
        cfg.ownerToken = "local"
        cfg.captureEnabled = false
        cfg.inputTap = false
        cfg.capture.includeOwnWindows = false
        let s = verifiedSession(config: cfg, overlay: OverlayController())
        let m = try #require(s.overlay?.model)
        var sent = "", spoken = [String](), selections = [String]()
        s.events.say = { spoken.append($0) }
        s.events.selectionAnswer = { selections.append($0) }
        s.connection.sentTap = { sent = $0.id }
        let preview = EventType.answerPreview
        #expect(s.capabilities.contains(preview))
        func display(_ id: String, _ text: String = "一段简短说明👩🏽‍") {
            let data: JSONValue = ["request_id": .string(id), "text": .string(text)]
            s.handle(Envelope(type: preview, ts: 0, data: data))
        }
        for finish in ["stop", "error", "replace", "done", "rest", "takeover"] {
            s.sendText("What do owls eat?")
            let id = sent
            label(s, "Thinking")
            display("wrong")
            display(id, String(repeating: "a", count: 193))
            #expect(m.bubble == nil)
            display(id)
            #expect(m.bubble?.shown(at: BuddyModel.now) == "一段简短说明…")
            display(id, "第一句。" + String(repeating: "潮汐。", count: 60))
            #expect(m.bubble?.shown(at: BuddyModel.now).hasPrefix("第一句。") == true)
            #expect(selections.isEmpty && spoken.isEmpty)
            switch finish {
            case "stop": s.stopSpeaking()
            case "takeover": s.halt(nack: .userInput)
            case "error": s.handle(Envelope(type: EventType.error, ts: 0, data: ["code": "task", "message": "Stopped"]))
            case "replace": s.sendText("What do foxes eat?")
            case "rest": label(s, "Listening")
            default:
                s.handle(Envelope(type: EventType.say, ts: 0, data: ["text": "A complete answer"]))
                display(id)
                #expect(m.bubble?.shown(at: BuddyModel.now) == "A complete answer")
                #expect(spoken == ["A complete answer"] && selections.isEmpty)
                spoken.removeAll()
                m.bubble = nil
            }
            display(id)
            #expect(m.bubble == nil)
        }
        cfg.capture.includeOwnWindows = true
        #expect(!verifiedSession(config: cfg, overlay: OverlayController()).capabilities.contains(preview))
        cfg.capture.includeOwnWindows = false
        #expect(!verifiedSession(config: cfg).capabilities.contains(preview))
        cfg.ownerToken = nil
        #expect(!verifiedSession(config: cfg, overlay: OverlayController()).capabilities.contains(preview))
    }

    @Test func restingLabelWithTheMicrophoneClosedShowsIdleNotListening() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        label(s, "Listening")  // what the brain sends on connect and after each task
        #expect(model.state == .idle && model.labelText.isEmpty)
        label(s, "Working", detail: "Typing in Search")
        #expect(model.state == .working && model.labelText == "Typing in Search")
        label(s, "Listening")
        #expect(model.state == .idle && model.labelText.isEmpty)
    }

    @Test func listProgressKeepsTheStopControlAndNeverReplacesReviewText() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        for state in [BuddyState.thinking, .working] {
            label(s, state.word, detail: "Task 20 of 20")
            let item: JSONValue = ["task_id": "1", "title": "Check draft", "state": "done", "outcome": "completed"]
            s.handle(Envelope(type: EventType.taskUpdated, ts: 0, data: item))
            #expect(model.state == state && model.labelText == "Task 20 of 20")
            label(s, state.word, detail: "  \n  ")
            #expect(model.labelText == state.word)
        }
        model.requestConfirm(id: "second", summary: "Press Send", countdown: 10)
        label(s, "Waiting for you", detail: "Task 2 of 3")
        #expect(model.confirm?.summary == "Press Send" && model.labelText == "Waiting for you")
        model.answerConfirm(false)
        label(s, "Paused", detail: "Task 2 of 3")
        #expect(model.labelText == "Paused")
    }

    @Test func cleanupLeavesTimeToReadTheReasonForStopping() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        label(s, "Thinking", detail: "Task 2 of 3")
        let data: JSONValue = ["code": "checklist", "message": "Check the target app."]
        s.handle(Envelope(type: EventType.error, ts: 0, data: data))
        label(s, "Listening")
        #expect(model.state == .error && model.labelText == "Check the target app.")
        #expect(model.stateReset != nil && !s.inputUnfinished)
        label(s, "Thinking")
        #expect(model.state == .thinking && model.labelText == "Thinking")
        label(s, "Listening", detail: "All items checked")
        #expect(model.state == .done && model.labelText == "All items checked")
    }

    @Test func restingLabelWhilePushToTalkIsHeldKeepsListening() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        var held = true
        s.microphoneOpen = { held }
        model.set(state: .listening)  // the app, when the talk shortcut goes down
        label(s, "Listening")
        #expect(model.state == .listening && model.labelText == "Listening")
        held = false
        label(s, "Thinking")
        label(s, "Listening")  // nothing was heard: back to rest
        #expect(model.state == .idle && model.labelText.isEmpty)
    }

    @Test func aClientWithoutAMicrophoneIgnoresLiveActivity() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        var reported = ""
        s.events.label = { reported = $0.label }
        liveState(s, true)
        #expect(s.live != nil && model.state == .idle)
        label(s, "Listening")
        #expect(model.state == .idle && reported == "Listening")
        s.handle(Envelope(type: EventType.liveActivity, ts: 0, data: ["who": "user", "active": true]))
        #expect(model.state == .idle)
    }

    @Test func restingLabelInLiveModeShowsListening() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        s.microphoneOpen = { true }
        liveState(s, true)
        label(s, "Listening")
        #expect(model.state == .listening && model.labelText == "Listening")
        s.microphoneOpen = { false }
        liveState(s, false)
        #expect(model.state == .idle)
        label(s, "Thinking")
        label(s, "Listening")
        #expect(model.state == .idle && model.labelText.isEmpty)
    }

    /// The app's stall stop closes the mic before the brain says Live is
    /// off: the app's answer wins, so the pill does not claim it still hears.
    @Test func theAppsClosedMicrophoneWinsOverLiveStillOn() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        var open = true
        s.microphoneOpen = { open }
        liveState(s, true)
        label(s, "Listening")
        #expect(model.state == .listening)
        open = false  // Live ended on the app side, brain not told yet
        label(s, "Thinking")
        label(s, "Listening")
        #expect(s.live != nil)
        #expect(model.state == .idle && model.labelText.isEmpty)
    }

    /// The label still ends the task on the client, whatever the companion shows.
    @Test func restingLabelStillEndsPlanningWithTheMicrophoneClosed() {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        let s = verifiedSession(config: cfg, overlay: OverlayController())
        label(s, "Thinking")
        #expect(s.acceptsTakeover)
        label(s, "Listening")
        #expect(!s.acceptsTakeover)
    }
}
