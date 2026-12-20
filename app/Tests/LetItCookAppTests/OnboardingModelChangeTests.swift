import Foundation
import LetItCookClient
import LetItCookCore
import Testing
@testable import LetItCookApp

@MainActor @Test func savedProvidersUseTheirOwnDefaultsAndKeepCustomModels() throws {
    let suite = "io.github.wisdom222.let-it-cook.models.\(UUID())"
    let store = try #require(UserDefaults(suiteName: suite))
    defer { store.removePersistentDomain(forName: suite) }
    #expect(AppState(store: store).provider == "OpenAI")
    for p in BrainLaunch.providers {
        store.set(p.name.lowercased(), forKey: "provider")
        store.removeObject(forKey: "model")
        let state = AppState(store: store)
        #expect(state.provider == p.name && state.model == p.defaultModel)
        store.set("  ", forKey: "model")
        #expect(AppState(store: store).model == p.defaultModel)
        if !p.scripted {
            store.set("my/custom:1", forKey: "model")
            #expect(AppState(store: store).model == "my/custom:1")
        }
    }
    store.set("retired-service", forKey: "provider")
    store.set("retired-model", forKey: "model")
    let fallback = AppState(store: store)
    #expect(fallback.providerSpec == "fake:demo" && fallback.effectiveMode == .dryRun)
    #expect(store.string(forKey: "provider") == "retired-service")
}

@MainActor @Test func modelChoicesRequireSignInAndApplyExactlyOnce() {
    let state = onboardingState()
    state.model = "my-model"
    var count = 0
    state.applyBrainSettings = { count += 1 }
    state.chooseModel("Unavailable")
    #expect(state.provider == "OpenAI" && count == 0)
    for signIn in [ChatGPTPlan.SignIn.unchecked, .apiKey, .signedOut, .missing, .unknown] {
        state.chatgptSignIn = signIn
        state.chooseModel(ChatGPTPlan.providerName)
        state.setUseChatGPTPlan(true)
        #expect(!state.useChatGPTPlan && state.model == "my-model" && count == 0)
    }
    state.chatgptSignIn = .chatgpt
    state.checkingAgents = [.codex]
    state.setUseChatGPTPlan(true)
    #expect(!state.useChatGPTPlan && count == 0)
    state.checkingAgents = []
    state.chooseModel(ChatGPTPlan.providerName)
    state.setUseChatGPTPlan(true)
    #expect(state.useChatGPTPlan && count == 1)
    state.setUseChatGPTPlan(false)
    #expect(state.provider == "OpenAI" && state.model == "my-model" && count == 2)
    state.chooseModel("Demo")
    state.keySaved(account: "GEMINI_API_KEY")
    #expect(state.provider == "Gemini" && state.model == BrainLaunch.provider(named: "Gemini").defaultModel && count == 4)
    state.keySaved(account: "ANTHROPIC_API_KEY")
    #expect(state.provider == "Gemini" && count == 5)
}

@MainActor @Test func acceptingTheModelOfferStartsOnlyOneConnection() {
    let state = onboardingState()
    state.provider = "Demo"
    state.consent.accept(["OpenAI"])
    var starts = 0
    state.ensureBrain = { _, _ in starts += 1 }
    state.connect()
    #expect(starts == 1)
    #expect(state.acceptModelOffer())
    #expect(state.useChatGPTPlan && state.status == .connecting && starts == 2)
}

@MainActor @Test func brainEditsStayLocalUntilAppliedTogether() {
    let state = onboardingState()
    let address = state.brainURL, model = state.model
    var applies = 0
    state.applyBrainSettings = { applies += 1 }
    var edit = BrainDraft(address: "wss://", model: "custom")
    edit.apply(state, injected: nil)
    #expect(edit.error != nil)
    edit.address = "wss://service.example/v1/session"
    edit.model = "invalid\nname"
    edit.apply(state, injected: nil)
    #expect(edit.error != nil)
    #expect(edit.pending && applies == 0 && state.brainURL == address && state.model == model)
    edit.model = " custom "
    edit.apply(state, injected: "simulated input")
    #expect(edit.pending && applies == 0 && state.model == model)
    edit.apply(state, injected: nil)
    #expect(state.brainURL == "wss://service.example/v1/session" && state.model == "custom")
    #expect(!edit.pending && !state.disclosureAccepted && applies == 1)
    edit.model = state.model
    edit.apply(state, injected: nil)
    #expect(!edit.pending && applies == 1)
    edit.model = ""
    edit.apply(state, injected: nil)
    #expect(state.model == BrainLaunch.provider(named: state.provider).defaultModel && applies == 2)
}

@MainActor @Test func applyingANewRecipientClosesTheOldSessionBeforeReview() {
    let state = onboardingState()
    var cfg = SessionConfig()
    cfg.captureEnabled = false
    cfg.inputTap = false
    let old = ClientSession(config: cfg)
    state.session = old
    state.status = .connected
    var prompts = 0
    state.showDisclosure = { prompts += 1 }
    var edit = BrainDraft(address: "wss://service.example/v1/session")
    edit.apply(state, injected: nil)
    #expect(state.session == nil && state.status == .off)
    #expect(prompts == 1 && state.needsDisclosure && state.shownRecipients.contains("the service at service.example"))
}

@MainActor @Test func changingTheTargetNeverTurnsAQueuedDemoIntoRealInput() {
    let state = onboardingState()
    state.provider = "Demo"
    state.ensureBrain = { _, _ in }
    state.connect()
    state.pendingText = ["queued while testing"]
    state.chooseModel("OpenAI")
    #expect(state.pendingText.isEmpty && state.draft == "queued while testing")
    state.pendingText = ["older message"]
    state.captureMode = .app
    #expect(state.pendingText.isEmpty && state.draft == "queued while testing")
    state.draft = ""
    state.pendingText = [PendingText(text: "replay", replay: true)]
    state.privateApp = "Fixture"
    #expect(state.pendingText.isEmpty && state.draft.isEmpty)
    state.pendingText = ["only a guide request"]
    state.mode = .guide
    #expect(state.pendingText.isEmpty && state.draft == "only a guide request")
}

@MainActor @Test func switchingToAnExternalServiceCancelsTheOldLaunch() throws {
    let state = onboardingState()
    var reply: ((BrainProcess.Outcome) -> Void)?
    state.ensureBrain = { _, done in reply = done }
    state.connect()
    let finish = try #require(reply)
    state.pendingText = ["private task"]
    state.autoStartBrain = false
    finish(.failed("outdated failure"))
    #expect(state.status == .off && state.brainNote == nil && state.session == nil)
    #expect(state.pendingText.isEmpty && state.draft == "private task")
}

/// Regression: during Run onboarding again, picking Fully local or Demo
/// changed the setting but not the running brain, so frames kept going to the
/// old cloud company while the menu bar said they stayed on this Mac.

@MainActor
@Test func aProviderChangeWhileStartingDiscardsTheOldCompletion() {
    let state = onboardingState()
    state.autoStartBrain = true
    var starts = [(BrainProcess.Outcome) -> Void]()
    state.ensureBrain = { _, done in starts.append(done) }
    state.connect()
    state.model = "another-model"
    state.brainSettingsChanged()
    guard starts.count == 2 else { Issue.record("missing replacement launch"); return }
    starts[0](.failed("old"))
    #expect(state.session == nil && state.status == .connecting)
    starts[1](.failed("current"))
    #expect(state.status == .unreachable("current") && state.brainNote == "current")
}

@MainActor
@Test func pickingAModelInOnboardingAppliesItToTheRunningBrain() {
    let state = onboardingState()
    var applied = 0
    state.applyBrainSettings = { applied += 1 }

    state.chooseModel("Local")
    #expect(state.provider == "Local")
    #expect(state.model == BrainLaunch.provider(named: "Local").defaultModel)
    #expect(applied == 1)

    state.chooseModel("Demo")
    #expect(state.provider == "Demo")
    #expect(applied == 2)

    state.chooseModel("Anthropic")
    #expect(applied == 3)

    // The same provider again changes nothing and restarts nothing.
    state.chooseModel("Anthropic")
    #expect(applied == 3)
}

@MainActor
@Test func onFirstRunAModelChangeConnectsNothing() {
    let state = onboardingState()
    state.consent = Disclosure.Consent()  // first run: nothing accepted yet
    #expect(state.session == nil && !state.brain.running)

    state.chooseModel("Local")
    state.chooseModel("Demo")

    // Had it connected, the disclosure would have been asked for.
    #expect(state.session == nil)
    #expect(!state.needsDisclosure)
    #expect(state.status == .off)
    #expect(!state.brain.running)
}

@MainActor
@Test func spokenRepliesStayOffForUpgradingUsersAndKeepAnExplicitChoice() {
    let suite = "io.github.wisdom222.let-it-cook.voice-default-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    store.set("OpenAI", forKey: "provider")  // an install from before, never touched voice
    #expect(!AppState(store: store).voiceOn)
    store.set(true, forKey: "voiceOn")  // someone who turned it on keeps it
    #expect(AppState(store: store).voiceOn)
}

/// The Live model's voice follows Speak replies: off by default, on only for
/// someone who turned spoken replies on, and never in a quiet session.
@MainActor
@Test func liveVoiceIsOptInLikeSpokenReplies() {
    let suite = "io.github.wisdom222.let-it-cook.live-voice-default-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    #expect(!AppState(store: store).liveVoice)
    store.set(true, forKey: "voiceOn")
    let on = AppState(store: store)
    #expect(on.liveVoice)
    on.quietSessions = true
    #expect(!on.liveVoice)
}

/// Tests run in parallel: each passes its own store, and the global
/// `AppState.store` is neither read nor written by that state.
@MainActor
@Test func anInjectedStoreIsTheOnlyOneTheStateReadsAndWrites() {
    let suite = "io.github.wisdom222.let-it-cook.injected-store-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let marker = "injected-\(UUID().uuidString)"
    store.set(marker, forKey: "brainURL")
    let state = AppState(store: store)
    #expect(state.brainURL == marker)
    state.model = marker
    #expect(store.string(forKey: "model") == marker)
    #expect(AppState.store.string(forKey: "model") != marker)
}

@Test func demoLineDoesNotPromiseNothingLeavesTheMac() {
    #expect(OnboardingView.demoLine.hasPrefix("Demo runs on this Mac and never acts."))
    #expect(!OnboardingView.demoLine.contains("Nothing leaves"))
}
