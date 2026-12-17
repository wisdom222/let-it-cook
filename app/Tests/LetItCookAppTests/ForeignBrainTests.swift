import Foundation
import Testing
@testable import LetItCookApp
@testable import LetItCookClient
@testable import LetItCookCore

@MainActor @Test func reviewActualServicesBeforeStartingTheSession() {
    let state = onboardingState()
    var config = SessionConfig()
    config.captureEnabled = false
    config.blankFrames = true
    let s = ClientSession(config: config)
    state.session = s
    state.wire(s)
    var prompts = 0
    state.showDisclosure = { prompts += 1 }
    state.pendingText = ["a private draft"]
    s.opened()
    let hello = Envelope(type: EventType.sessionCreated, ts: 0, data: [
        "session": "test", "provider": "ollama:test",
        "services": ["planner": ["vendor": "ollama", "host": "gpu.example"],
                     "checker": ["vendor": "typesafe"], "speech": ["vendor": "deepseek"]]
    ])
    s.handle(hello)
    #expect(prompts == 1 && state.needsDisclosure && state.status == .off)
    #expect(state.shownRecipients == ["the Ollama server at gpu.example", "TypeSafe", "DeepSeek"])
    #expect(state.notesRecipient == "the Ollama server at gpu.example")
    #expect(state.disclosureText.contains("Microphone audio goes to DeepSeek"))
    #expect(s.connection.sentEvents == 1 && s.connection.sentFrames == 0)
    #expect(s.stopped && s.stateTimer == nil && state.session == nil)
    #expect(state.pendingText.isEmpty && state.draft == "a private draft")
    state.consent.accept(state.shownRecipients)
    let next = ClientSession(config: config)
    defer { next.close() }
    state.session = next
    state.wire(next)
    s.handle(hello)
    #expect(state.session === next && state.status == .off)
    next.handle(hello)
    #expect(state.status == .connected && next.brainVerified && prompts == 1)
    #expect(!state.sendingText.contains("OpenAI"))
}

@MainActor @Test func remoteRecognitionCannotOverrideALocalSpeechChoice() {
    let mic = MicrophoneTests.Input()
    let state = onboardingState(mic: mic)
    state.speechModel = "sensevoice:small"
    state.brainURL = "wss://brain.example/v1/session"
    #expect(!state.disclosureAccepted)
    state.consent.accept(state.shownRecipients)
    var config = SessionConfig()
    config.brainURL = BrainLaunch.sessionURL(state.brainURL)!
    config.captureEnabled = false
    let s = ClientSession(config: config)
    defer { s.close() }
    state.session = s
    state.wire(s)
    s.handle(Envelope(type: EventType.sessionCreated, ts: 0, data: ["session": "s", "voice_local": true, "services": [:]]))
    #expect(state.status == .connected && !state.voiceStaysLocal)
    #expect(state.sendingText.contains("brain.example") && !state.sendingText.contains("stays on this Mac"))
    state.startListening()
    #expect(!state.listening && mic.onChunk == nil)
}

@MainActor @Test func olderServiceWithUnknownDestinationsRequiresReview() {
    let state = onboardingState()
    var cfg = SessionConfig()
    cfg.captureEnabled = false
    let s = ClientSession(config: cfg)
    state.session = s
    state.wire(s)
    s.handle(Envelope(type: EventType.sessionCreated, ts: 0, data: ["session": "s", "provider": "fake"]))
    #expect(state.needsDisclosure && !state.disclosureAccepted && s.stopped)
    #expect(state.disclosureText.contains("cannot identify"))
}

/// With "Start the brain automatically" on, a program the app did not start
/// that holds the brain's port gets no session: it could be another user's
/// process or a sandboxed app.
@MainActor
@Test func aListenerTheAppDidNotStartGetsNoSession() {
    let state = onboardingState()
    state.autoStartBrain = true
    state.brainURL = "ws://127.0.0.1:8785/v1/session"
    state.ensureBrain = { _, done in done(.alreadyRunning) }
    state.connect()
    let why = BrainLaunch.foreignListenerNote(url: "ws://127.0.0.1:8785/v1/session")
    #expect(state.session == nil)
    #expect(state.status == .unreachable(why))
    #expect(state.brainNote == why)
}

/// Auto-start on and a local address, but the brain the app started is not
/// running (it exited, or ensure reported it started and it died): no
/// session without the owner proof.
@MainActor
@Test func noSessionWithoutTheOwnBrainsToken() {
    let state = onboardingState()
    state.autoStartBrain = true
    state.brainURL = "ws://localhost:8785/v1/session"
    state.ensureBrain = { _, done in done(.started) }
    state.connect()
    #expect(state.session == nil)
    #expect(state.status == .unreachable(BrainLaunch.ownBrainMissingNote))
}
