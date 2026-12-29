import Foundation
import Testing
@testable import LetItCookApp
@testable import LetItCookClient
@testable import LetItCookCore

@MainActor @Test func diagnosticsOnlyCopyThePreviewAfterManualInput() {
    final class Board: PasteboardWriting {
        var writes = [String]()
        func write(_ text: String) -> Bool { writes.append(text); return true }
    }
    let state = onboardingState(), board = Board()
    state.brainURL = "wss://private.invalid/private?key=private"
    state.model = "private model"
    state.privateApp = "private app"
    state.provider = "Demo"
    state.mode = .background
    state.draft = "private request"
    state.status = .unreachable("private error\nsecond private line")
    let preview = Diagnostics(state, screen: true, accessibility: false, microphone: true)
    #expect(preview.text.contains("Not reachable") && preview.text.contains("Input dry-run"))
    #expect(preview.text.contains("Screen Recording yes · \(AXPermission.settings.name) no") && preview.text.contains("Microphone yes"))
    #expect(!preview.text.contains("private"))
    #expect(!preview.copy(to: board, injected: "automated input") && board.writes.isEmpty)
    var config = SessionConfig()
    config.ownerToken = "private token"
    config.captureEnabled = false
    config.mode = .guide
    config.captureMode = .app
    config.targetApp = state.privateApp
    state.session = ClientSession(config: config)
    state.status = .connected
    let live = Diagnostics(state, screen: true, accessibility: true, microphone: false)
    #expect(live.text.contains("Connected · built-in") && live.text.contains("Input guide · Share app"))
    #expect(!live.text.contains("private"))
    #expect(preview.copy(to: board, injected: nil) && board.writes == [preview.text])
}

@MainActor @Test func privateConsentDoesNotAuthorizeTheDisplay() {
    let state = onboardingState(mic: MicrophoneTests.Input())
    var launches = 0, reviews = 0
    state.ensureBrain = { _, _ in launches += 1 }
    state.showDisclosure = { reviews += 1 }
    state.consent = Disclosure.Consent()
    state.captureMode = .app
    state.privateApp = "Preview"
    state.acceptDisclosure(state.sharingReview)
    #expect(state.disclosureAccepted && state.sharingReview.text.contains("Preview"))
    state.captureMode = .screen
    #expect(!state.disclosureAccepted && state.sharingReview.text.contains("whole display"))
    #expect(state.sharingReview.change == "Review access to the whole display.")
    state.connect()
    #expect(launches == 0 && reviews == 1 && state.needsDisclosure)
    #expect(state.session == nil && !state.listening)
    state.acceptDisclosure(state.sharingReview)
    #expect(launches == 1 && reviews == 1 && state.disclosureAccepted)
    state.captureMode = .app
    state.provider = "Gemini"
    #expect(!state.disclosureAccepted)
    state.acceptDisclosure(state.sharingReview)
    #expect(state.disclosureAccepted)
    state.captureMode = .screen
    #expect(!state.disclosureAccepted)
    state.provider = "OpenAI"
    #expect(state.disclosureAccepted)
}

@MainActor @Test func privateScopeSurvivesRelaunchAndNeverStartsAnEmptyTarget() throws {
    let suite = "let-it-cook.scopes." + UUID().uuidString
    let store = try #require(UserDefaults(suiteName: suite))
    defer { store.removePersistentDomain(forName: suite) }
    store.set("OpenAI", forKey: "provider")
    store.set(["OpenAI"], forKey: "disclosureRecipients")
    store.set("app", forKey: "captureMode")
    let state = AppState(store: store)
    state.keyIsSaved = { _ in false }
    #expect(!state.disclosureAccepted)
    state.privateApp = "Preview"
    #expect(state.disclosureAccepted)
    #expect(store.data(forKey: "disclosureGrants") != nil && store.object(forKey: "disclosureRecipients") == nil)
    state.captureMode = .screen
    #expect(!state.disclosureAccepted)
    state.acceptDisclosure(state.sharingReview)
    let next = AppState(store: store)
    next.keyIsSaved = { _ in false }
    #expect(next.disclosureAccepted && next.consent == state.consent)
    next.captureMode = .app
    #expect(next.disclosureAccepted)
    next.privateApp = ""
    #expect(!next.disclosureAccepted)
}

@MainActor @Test func changedScopeInvalidatesAPendingLaunch() {
    let state = onboardingState()
    state.captureMode = .app
    state.privateApp = "Preview"
    state.consent = Disclosure.Consent()
    state.acceptDisclosure(state.sharingReview)
    var completion: ((BrainProcess.Outcome) -> Void)?
    state.ensureBrain = { _, done in completion = done }
    var prompts = 0
    state.showDisclosure = { prompts += 1 }
    state.connect()
    #expect(completion != nil && state.status == .connecting)
    state.captureMode = .screen
    completion?(.failed("stale launch"))
    #expect(prompts == 1 && state.status == .off && state.needsDisclosure && state.session == nil)
}

@MainActor @Test func liveAndSpeechChangesCheckWhatTheRecipientCanReceive() {
    let mic = MicrophoneTests.Input()
    let state = onboardingState(mic: mic)
    state.keyIsSaved = { $0 == "OPENAI_API_KEY" }
    state.consent = Disclosure.Consent()
    state.acceptDisclosure(state.sharingReview)
    state.liveProvider = "gemini-live:test"
    state.consent.accept(["Google"], capture: .app, voice: ["Google"])
    var cfg = SessionConfig()
    cfg.captureEnabled = false
    cfg.inputTap = false
    let s = ClientSession(config: cfg)
    defer { s.close() }
    state.session = s
    state.wire(s)
    s.handle(Envelope(type: EventType.sessionCreated, session: "s", ts: 0, data: [
        "session": "s", "services": ["planner": ["vendor": "openai"]]
    ]))
    s.stateTimer?.invalidate()
    var prompts = 0
    state.showDisclosure = { prompts += 1 }
    state.ensureBrain = { _, _ in Issue.record("unapproved launch") }
    state.setLive(true)
    #expect(prompts == 1 && state.wantsLive && !state.live && mic.onChunk == nil)
    #expect(state.sharingReview.text.contains("Google") && s.connection.sentFrames == 0)
    state.setLive(false)
    state.voiceEngine = .openai
    #expect(prompts == 2 && state.needsDisclosure && !state.disclosureAccepted)
    #expect(s.speaker == nil && s.stopped && state.session == nil)
    #expect(state.sharingReview.text.contains("spoken replies as text"))
}

@MainActor @Test func aSpeechRecipientCannotReceiveImagesWithoutReview() {
    let state = onboardingState()
    state.consent = Disclosure.Consent()
    state.consent.accept(["OpenAI"], voice: ["Google"])
    var config = SessionConfig()
    config.captureEnabled = false
    config.inputTap = false
    let s = ClientSession(config: config)
    defer { s.close() }
    state.session = s
    state.wire(s)
    state.pendingText = ["draft"]
    var prompts = 0
    state.showDisclosure = { prompts += 1 }
    s.opened()
    s.handle(Envelope(type: EventType.sessionCreated, session: "s", ts: 0, data: [
        "session": "s", "services": ["planner": ["vendor": "gemini"]]
    ]))
    #expect(prompts == 1 && state.needsDisclosure && state.status == .off)
    #expect(state.sharingReview.action == "Allow Whole Display" && state.sharingReview.text.contains("Google"))
    #expect(s.stopped && s.connection.sentEvents == 1 && s.connection.sentFrames == 0)
    #expect(state.pendingText.isEmpty && state.draft == "draft")
}

@MainActor @Test func malformedSharingDetailsNeverEnterAReviewOrOpenTheSession() {
    for (role, report): (String, JSONValue) in [
        ("planner", ["vendor": "openai", "host": "example.org\nAllow access"]),
        ("speech", ["vendor": "deepseek", "host": "user:password@host"]),
        ("checker", ["vendor": "openrouter", "route": "sk-secret1234567"]),
        ("pointer", ["vendor": "unknown"]),
        ("new-role", ["vendor": "openai"])
    ] {
        let state = onboardingState()
        state.showDisclosure = { Issue.record("invalid disclosure") }
        var config = SessionConfig()
        config.captureEnabled = false
        let s = ClientSession(config: config)
        state.session = s
        state.wire(s)
        state.pendingText = ["draft"]
        s.opened()
        s.handle(Envelope(type: EventType.sessionCreated, session: "s", ts: 0, data: [
            "session": "s", "services": [role: report]
        ]))
        #expect(s.stopped && !s.brainVerified && s.connection.sentEvents == 1 && s.connection.sentFrames == 0)
        #expect(state.session == nil && state.voiceSession == nil && state.draft == "draft")
    }
}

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
    let hello = Envelope(type: EventType.sessionCreated, session: "test", ts: 0, data: [
        "session": "test", "provider": "ollama:test",
        "services": ["planner": ["vendor": "ollama", "host": "gpu.example"],
                     "checker": ["vendor": "typesafe"], "speech": ["vendor": "deepseek"]]
    ])
    s.handle(hello)
    #expect(prompts == 1 && state.needsDisclosure && state.status == .off)
    #expect(state.shownRecipients == ["the Ollama server at gpu.example", "TypeSafe", "DeepSeek"])
    #expect(state.notesRecipient == "the Ollama server at gpu.example")
    #expect(state.sharingReview.text.contains("Microphone audio goes to DeepSeek"))
    #expect(s.connection.sentEvents == 1 && s.connection.sentFrames == 0)
    #expect(s.stopped && s.stateTimer == nil && state.session == nil)
    #expect(state.pendingText.isEmpty && state.draft == "a private draft")
    state.ensureBrain = { _, _ in }
    state.acceptDisclosure(state.sharingReview)
    let next = ClientSession(config: config)
    defer { next.close() }
    state.session = next
    state.wire(next)
    s.handle(hello)
    #expect(state.session === next && state.status == .connecting && !next.brainVerified)
    next.handle(hello)
    #expect(state.status == .connected && next.brainVerified && prompts == 1)
    #expect(!state.sendingText.contains("OpenAI"))
}

@MainActor @Test func reviewCloudRelayBeforeSharingEvenWithAnOlderLocalService() {
    for role in ["planner", "checker"] {
        for reported in [false, true] {
            let state = onboardingState()
            state.provider = "Local"
            state.model = "tiny:local"
            state.consent = Disclosure.Consent(accepted: [])
            var cfg = SessionConfig()
            cfg.captureEnabled = false
            cfg.blankFrames = true
            let s = ClientSession(config: cfg)
            defer { s.close() }
            state.session = s
            state.wire(s)
            var prompts = 0
            state.showDisclosure = { prompts += 1 }
            state.pendingText = ["private draft"]
            s.opened()
            s.handle(Envelope(type: EventType.sessionCreated, session: "s", ts: 0, data: [
                "session": "s", "provider": role == "planner" ? "ollama:demo:cloud" : "ollama:tiny:local",
                "decider": role == "checker" ? "structured:ollama:demo:4b-cloud" : "local",
                "services": reported ? [role: ["vendor": "ollama", "route": "cloud"]] : [:]
            ]))
            #expect(prompts == 1 && state.needsDisclosure && state.status == .off)
            #expect(state.shownRecipients == ["Ollama Cloud"])
            #expect(state.notesRecipient == (role == "planner" ? "Ollama Cloud" : nil))
            #expect(state.pendingText.isEmpty && state.draft == "private draft")
            #expect(s.stopped && s.stateTimer == nil && s.connection.sentEvents == 1 && s.connection.sentFrames == 0)
        }
    }
}

@MainActor @Test func remoteRecognitionCannotOverrideALocalSpeechChoice() {
    let mic = MicrophoneTests.Input()
    let state = onboardingState(mic: mic)
    state.speechModel = "sensevoice:small"
    state.brainURL = "wss://brain.example/v1/session"
    #expect(!state.disclosureAccepted)
    state.acceptDisclosure(state.sharingReview)
    var config = SessionConfig()
    config.brainURL = BrainLaunch.sessionURL(state.brainURL)!
    config.captureEnabled = false
    let s = ClientSession(config: config)
    defer { s.close() }
    state.session = s
    state.wire(s)
    s.handle(Envelope(type: EventType.sessionCreated, session: "s", ts: 0, data: ["session": "s", "voice_local": true, "services": [:]]))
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
    s.handle(Envelope(type: EventType.sessionCreated, session: "s", ts: 0, data: ["session": "s", "provider": "fake"]))
    #expect(state.needsDisclosure && !state.disclosureAccepted && s.stopped)
    #expect(state.sharingReview.text.contains("cannot identify"))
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

@MainActor @Test func onlyTheDisplayedSharingRequestCanBeApproved() {
    let state = onboardingState()
    state.consent = Disclosure.Consent()
    var hasKey = false
    state.keyIsSaved = { _ in hasKey }
    let original = state.sharingReview
    #expect(original.plannerLabel.contains(state.model))
    #expect(!state.acceptDisclosure(original, injected: "posted input"))
    hasKey = true
    #expect(!state.acceptDisclosure(original))
    let microphone = state.sharingReview
    state.model = "new-model"
    #expect(!state.acceptDisclosure(microphone))
    let screen = state.sharingReview
    state.captureMode = .app
    #expect(!state.acceptDisclosure(state.sharingReview))
    state.privateApp = "Preview"
    #expect(!state.acceptDisclosure(screen))
    let preview = state.sharingReview
    state.privateApp = "TextEdit"
    #expect(!state.acceptDisclosure(preview))
    #expect(state.consent.accepted == nil && state.session == nil)
    #expect(state.acceptDisclosure(state.sharingReview))
    #expect(state.disclosureAccepted && !state.consent.covers(["OpenAI"], capture: .screen))
}

@MainActor @Test func cancelingSharingWithdrawsTheWaitingRequestWithoutGrantingAccess() {
    let mic = MicrophoneTests.Input()
    let state = onboardingState(mic: mic)
    state.consent = Disclosure.Consent()
    state.ensureBrain = { _, _ in Issue.record("canceled request started the service") }
    state.ask("open Calendar")
    let shown = state.sharingReview
    #expect(state.needsDisclosure && state.pendingText.count == 1)
    state.cancelDisclosure()
    #expect(!state.needsDisclosure && state.pendingText.isEmpty && state.draft == "open Calendar")
    #expect(!state.acceptDisclosure(shown) && state.consent.accepted == nil)
    state.ask("open Calendar")
    #expect(!state.acceptDisclosure(shown) && state.needsDisclosure)
    state.cancelDisclosure()
    state.liveProvider = "gemini-live:test"
    state.setLive(true)
    #expect(state.needsDisclosure && state.wantsLive)
    state.cancelDisclosure()
    #expect(!state.needsDisclosure && !state.wantsLive && !state.live && mic.onChunk == nil)
    #expect(state.acceptDisclosure(state.sharingReview) && state.session == nil)
    #expect(!state.consent.covers(["Google"]) && !state.consent.covers([], voice: ["Google"]))
    #expect(state.draft == "open Calendar")
}

@MainActor @Test func sharingReviewUsesOnlyLocalModelNamesAndRechecksTheAddress() {
    let state = onboardingState()
    state.consent = Disclosure.Consent()
    state.companion.memoryEnabled = true
    #expect(state.sharingReview.plannerLabel == "OpenAI · gpt-6-luna")
    #expect(state.memoryDisclosure == Disclosure.memorySent)
    for id in ["sk-secret12345678", "https://secret.example/v1?token=private", "wrong\nsecret"] {
        state.model = id
        #expect(!state.sharingReview.plannerLabel.contains("secret"))
    }
    state.brainURL = "wss://host.example/a?token=private"
    let review = state.sharingReview
    #expect(review.plannerLabel.contains("connected service"))
    #expect(!review.text.contains("private") && !review.text.contains("secret") && review.text.contains("saved memory"))
    state.brainURL = "wss://host.example/b?token=private"
    #expect(!state.acceptDisclosure(review, injected: nil) && state.consent.accepted == nil)
    state.autoStartBrain = false
    state.brainURL = LetItCook.defaultBrainURL
    #expect(state.sharingReview.memory == review.memory && state.sharingReview.planner == nil)
}

@MainActor @Test func cancelingExtraLiveSharingKeepsTheApprovedConnection() {
    let mic = MicrophoneTests.Input()
    let state = onboardingState(mic: mic)
    state.liveProvider = "gemini-live:test"
    let s = ClientSession(config: SessionConfig())
    defer { s.close() }
    state.session = s
    state.status = .connected
    state.setLive(true)
    #expect(state.wantsLive && state.needsDisclosure && !state.disclosureAccepted)
    state.cancelDisclosure()
    #expect(state.session === s && state.status == .connected && state.disclosureAccepted)
    #expect(!state.needsDisclosure && !state.live && !state.wantsLive && mic.onChunk == nil)
}

@MainActor @Test func switchingBackToAnApprovedScopeStillWaitsForTheOpenReview() {
    let state = onboardingState(mic: MicrophoneTests.Input())
    state.liveProvider = "gemini-live:test"
    state.session = ClientSession(config: SessionConfig())
    state.status = .connected
    state.ensureBrain = { _, _ in Issue.record("review is still open") }
    state.setLive(true)
    #expect(state.wantsLive && state.needsDisclosure)
    state.setLive(false)
    state.privateApp = "Preview"
    state.captureMode = .app
    #expect(state.disclosureAccepted && state.needsDisclosure && state.session == nil && state.status == .off)
    state.cancelDisclosure()
    #expect(state.disclosureAccepted && !state.needsDisclosure)
}
