import AppKit
import LetItCookClient
import LetItCookCore
import SwiftUI
import Testing
@testable import LetItCookApp

// MARK: - Contrast (WCAG 2.1 AA)

@Test func onboardingTextMeetsAAContrastInLightAndDark() {
    #expect(abs(OB.contrast(0x000000, 0xFFFFFF) - 21) < 0.01)
    for p in OB.textPairs {
        let light = OB.contrast(p.text.light, p.on.light)
        let dark = OB.contrast(p.text.dark, p.on.dark)
        #expect(light >= 4.5, "\(p.name), light: \(light)")
        #expect(dark >= 4.5, "\(p.name), dark: \(dark)")
    }
}

@Test func heroTextAndControlsStandOut() {
    // The welcome's words sit on the sky; every stop of it passes AA.
    for stop in OB.skyLight { #expect(OB.contrast(OB.heroInkHex.light, stop) >= 4.5) }
    for stop in OB.skyDark { #expect(OB.contrast(OB.heroInkHex.dark, stop) >= 4.5) }
    // Buttons and selected borders against the page: 3:1 for non-text (WCAG 1.4.11).
    #expect(OB.contrast(OB.actionHex.light, OB.surfaceHex.light) >= 3)
    #expect(OB.contrast(OB.actionHex.dark, OB.surfaceHex.dark) >= 3)
    #expect(OB.contrast(OB.okHex.light, OB.cardHex.light) >= 3)
    #expect(OB.contrast(OB.okHex.dark, OB.cardHex.dark) >= 3)
}

// MARK: - VoiceOver labels on every screen
//
// SwiftUI builds its AppKit accessibility tree only for a connected
// accessibility client, so a test process sees an empty tree. Instead every
// onboarding control sets its label and hint through `obControl` (and every
// heading or status through `obLabel`), which records what it set while the
// real view body runs. Each screen is rendered once and the record checked.

@MainActor
func onboardingState(mic: any MicrophoneStreaming = MicStreamer()) -> AppState {
    KeychainStore.service = "ai.letitcook.onboarding-tests"  // never the real keys
    let suite = "io.github.wisdom222.let-it-cook.onboarding-tests"
    let store = UserDefaults(suiteName: suite)!  // never the real settings
    store.removePersistentDomain(forName: suite)
    let s = AppState(store: store, mic: mic)
    s.keyIsSaved = { _ in false }
    s.chatgptSignIn = .chatgpt  // no `codex` process in tests
    s.agentAccounts = [.codex: .signedIn, .claude: .missing, .antigravity: .missing]  // no CLI runs in tests
    s.speechModel = ""
    s.provider = "OpenAI"
    s.model = "gpt-6-luna"
    s.captureMode = .screen
    s.voiceOn = true
    s.consent = Disclosure.Consent(accepted: Set(s.recipients(includeLive: false)))
    return s
}

/// Renders one screen and returns what it gave VoiceOver. Yields the main
/// actor first, so tests in other suites waiting on the main queue keep running.
@MainActor
func spoken(_ step: OnboardingStep, _ state: AppState, controlAllowed: Bool = true) async -> [OBAccessibilityLog.Entry] {
    try? await Task.sleep(nanoseconds: 2_000_000)
    _ = NSApplication.shared
    OBAccessibilityLog.entries = []
    OBAccessibilityLog.recording = true
    defer { OBAccessibilityLog.recording = false }
    var install = SpeechInstall()  // no brain is asked in tests
    for m in LocalSpeechModel.all { install.status(line: "\(m.id) missing") }
    let r = ImageRenderer(content: OnboardingView(state: state, flow: .walked(to: step), previewGrants: [controlAllowed, false, false],
                                                  speechPreview: install)
        .environment(\.onboardingStatic, true))
    r.scale = 0.25  // only the view bodies matter here, not the pixels
    let image = r.cgImage
    #expect(image != nil, "\(step.name): did not render")
    return OBAccessibilityLog.entries
}

/// What each screen must give VoiceOver, controls and text.
let expectedLabels: [OnboardingStep: [String]] = [
    .agent: ["Step 1 of 3: Agent", "Pick your agent", "Signed in on this Mac", "Use ChatGPT", "Check again",
             "Configure manually", "Just looking? Use the Demo model", "Skip", "Continue"],
    .share: ["Step 1 of 3: Agent, what is sent", "What is sent, and to whom", "Your whole display and app text",
             "Share: Whole display", "Share: Private mode: one app", "Back", "Allow Whole Display"],
    .permissions: ["Step 2 of 3: Permissions", "Choose what Let it Cook can access", "\(AXPermission.settings.name): ", "Screen Recording: ",
                   "Microphone: ", "Back", "Continue"],
    .voice: ["Step 3 of 3: Voice", "Talk to it", "to talk, in any app", "Speech to text", "Download Parakeet v3",
             "Download SenseVoice Small", "SenseVoice by Alibaba, model license",
             "Cloud speech to text", "Also speak replies", "Reply voice: On this Mac", "Reply voice: OpenAI",
             "Play a test reply", "Skip", "Continue"],
    .practice: ["Practice, optional", "Try it safely", "Show me", "Practice: ", "on your screen", "Mode: Background",
                "Mode: Guide", "Press Escape twice to stop everything", "asks first", "to open Let it Cook from any app",
                "Open Let it Cook at login", "Remember my recent tasks", "Back", "Done"],
]

@MainActor
@Test func aShortcutFollowsLayoutChangesWithoutRewritingItsStoredCode() async throws {
    let state = onboardingState()
    state.companion.talk = Shortcut(keyCode: 6, modifiers: [.cmd])
    state.companion.stop = Shortcut(keyCode: 16, modifiers: [.cmd])
    state.companion.open = Shortcut(keyCode: 0, modifiers: [.cmd])
    let saved = state.companion
    var active: [ShortcutAction: Shortcut] = [:]
    var busy: ShortcutAction?
    func apply(_ layout: ShortcutLayout) {
        state.shortcutLayout = layout
        state.applyShortcuts(systemHolds: { _ in false }) { action, key in
            active[action] = action == busy ? nil : key
            return action != busy
        }
    }
    let other = ShortcutLayout(command: [6: "y", 16: "z", 0: "k"])
    apply(other)
    #expect(active[.talk] == saved.talk && active[.stop] == nil && active[.open] == saved.open)
    #expect(state.talkAvailable && state.talkDisplay == "⌘Y")
    let available = await spoken(.voice, state).map(\.label)
    #expect(available.contains { $0.contains("Hold Command and Y") })
    let practice = await spoken(.practice, state).map(\.label)
    #expect(practice.contains { $0.contains("Press Command and K") })

    apply(.ansi)
    #expect(active[.talk] == nil && active[.stop] == saved.stop && active[.open] == nil)
    #expect(!state.talkAvailable && state.workingOpenShortcut == nil)
    #expect(state.shortcutNote?.contains("Undo") == true)
    #expect(state.openShortcutNote?.contains("Select All") == true)
    let unavailable = await spoken(.voice, state).map(\.label)
    #expect(unavailable.contains { $0.contains("microphone button") })
    #expect(!unavailable.contains { $0.contains("Hold Command") })

    busy = .talk
    apply(other)
    #expect(!state.talkAvailable && state.shortcutNote?.contains("⌘Y") == true)
    busy = nil
    apply(other)
    #expect(state.talkAvailable && active[.talk] == saved.talk)
    #expect(state.companion == saved)
}

@MainActor
@Test func theAppControlButtonAnnouncesTheSettingsDestination() async {
    let entries = await spoken(.permissions, onboardingState(), controlAllowed: false)
    let button = entries.first { $0.control && $0.label == "Open System Settings for \(AXPermission.settings.name)" }
    #expect(button?.hint?.contains("Privacy & Security > \(AXPermission.settings.page)") == true)
}

@MainActor
@Test func everyOnboardingScreenGivesVoiceOverLabelsAndHints() async {
    let state = onboardingState()
    for step in OnboardingStep.allCases {
        let entries = await spoken(step, state)
        let labels = entries.map(\.label)
        #expect(entries.contains { $0.control }, "\(step.name): no controls")
        for want in expectedLabels[step] ?? [] {
            #expect(labels.contains { $0.contains(want) }, "\(step.name): nothing labelled \"\(want)\"")
        }
        for e in entries {
            #expect(!e.label.isEmpty, "\(step.name): an element with no label")
            if e.control { #expect(!(e.hint ?? "").isEmpty, "\(step.name): \"\(e.label)\" has no hint") }
        }
    }
}

@MainActor
@Test func skipIsNeverOfferedOnTheDisclosureOrPermissions() async {
    let state = onboardingState()
    for step in OnboardingStep.allCases {
        let offersSkip = await spoken(step, state).contains { $0.control && $0.label == "Skip" }
        #expect(offersSkip == OnboardingFlow.walked(to: step).canSkip, "\(step.name)")
        if step == .share || step == .permissions { #expect(!offersSkip, "\(step.name) offers Skip") }
    }
}

@MainActor
@Test func theDisclosureShownIsTheDisclosureTextWordForWord() async {
    let state = onboardingState()
    for (scope, action) in [(CaptureMode.screen, "Allow Whole Display"), (.app, "Allow One App")] {
        state.captureMode = scope
        state.privateApp = "Preview"
        let entries = await spoken(.share, state)
        #expect(entries.contains { $0.label == state.sharingReview.text })
        #expect(entries.contains { $0.control && $0.label == action })
        #expect(state.sharingReview.text.contains("Preview") == (scope == .app))
    }
}

@MainActor @Test func newSpeechRecipientsHaveARouteBackToSharing() async {
    let state = onboardingState()
    state.keyIsSaved = { $0 == "OPENAI_API_KEY" }
    state.consent = Disclosure.Consent()
    state.acceptDisclosure(state.sharingReview)
    state.voiceEngine = .openai
    #expect(!state.disclosureAccepted)
    for step in [OnboardingStep.voice, .practice] {
        let controls = await spoken(step, state).filter(\.control)
        #expect(controls.contains { $0.label == "Review Sharing" })
        #expect(!controls.contains { ["Skip", "Done"].contains($0.label) })
    }
    #expect(state.sharingReview.action == "Allow Reply Text")
    state.acceptDisclosure(state.sharingReview)
    #expect(state.disclosureAccepted)
    #expect(await spoken(.voice, state).contains { $0.control && $0.label == "Continue" })
}

@MainActor
@Test func theAgentPageOffersSignedInAccountsBeforeManualSetup() async {
    let state = onboardingState()
    var labels = await spoken(.agent, state).map(\.label)
    #expect(labels.contains("Use ChatGPT") && labels.contains("Configure manually"))
    // Folded while an account is signed in and no key is saved: no key field yet.
    #expect(!labels.contains("OpenAI API key"))
    // Nothing signed in: the manual setup is open, with the checked key field.
    state.agentAccounts = [.codex: .signedOut, .claude: .missing, .antigravity: .timedOut]
    labels = await spoken(.agent, state).map(\.label)
    #expect(!labels.contains("Use ChatGPT"))
    #expect(labels.contains("No signed-in agent found on this Mac. Set one up below."))
    #expect(labels.contains("OpenAI API key") && labels.contains("Check and save key"))
    // A Claude sign-in leads to an Anthropic key, never to the Claude plan.
    state.agentAccounts = [.codex: .missing, .claude: .signedIn, .antigravity: .missing]
    labels = await spoken(.agent, state).map(\.label)
    #expect(labels.contains("Add Anthropic key"))
    #expect(!labels.contains { $0.hasPrefix("Use Claude") })
}

@MainActor @Test func accountChecksMergeRegardlessOfCompletionOrder() {
    let state = onboardingState()
    state.agentAccounts = [:]
    state.checkingAgents = [.codex]
    state.checkedAgents([.codex: .signedOut])
    #expect(state.chatgptSignIn == .signedOut && state.agentAccounts.isEmpty)
    for codexFirst in [false, true] {
        state.agentAccounts = [.codex: .checking, .claude: .checking, .antigravity: .checking]
        state.checkingAgents = Set(AgentCLI.allCases)
        let codex: [AgentCLI: AgentAccount] = [.codex: .signedIn]
        let others: [AgentCLI: AgentAccount] = [.claude: .timedOut, .antigravity: .missing]
        state.checkedAgents(codexFirst ? codex : others)
        #expect(!state.checkingAgents.isEmpty)
        state.checkedAgents(codexFirst ? others : codex)
        #expect(state.checkingAgents.isEmpty)
        #expect(state.agentAccounts == [.codex: .signedIn, .claude: .timedOut, .antigravity: .missing])
        #expect(state.chatgptSignIn == .chatgpt)
    }
}
