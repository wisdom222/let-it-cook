import Foundation
import Testing
@testable import LetItCookCore

@Suite struct DisclosureTests {
    @Test func cloudTagsNameTheSameRecipientBeforeAndAfterTheHandshake() {
        for (server, recipient) in [
            ("http://127.0.0.1:11434/v1", "Ollama Cloud"),
            ("https://relay.example/private", "Ollama Cloud via the Ollama server at relay.example")
        ] {
            let host = server.hasPrefix("https") ? "relay.example" : nil
            let service = ServiceDestination(vendor: "ollama", route: "cloud", host: host)
            let report = Disclosure.Sharing(["planner": service, "checker": service], brain: nil, live: nil, cloudReply: false)
            #expect(report.screen == [recipient])
            #expect(report.voice.isEmpty)
            for tag in ["tiny:cloud", " tiny:4b-CLOUD ", "lab/tiny-cloud", "cloud"] {
                let names = Disclosure.recipients(provider: "Local", model: tag, liveProvider: nil,
                                                  openAIKey: false, localBaseURL: server)
                #expect(names == report.recipients)
                #expect(Disclosure.notesRecipient(provider: "Local", model: tag, localBaseURL: server) == recipient)
                #expect(!Disclosure.Consent(accepted: []).covers(names))
            }
        }
        for local in ["cloudwatch", "demo-cloud:local", "cloud-model:latest"] {
            #expect(Disclosure.recipients(provider: "Local", model: local, liveProvider: nil, openAIKey: false).isEmpty)
        }
        let compatible = ServiceDestination(vendor: "openai-compatible", route: "cloud")
        #expect(compatible.name.contains("cloud"))
        #expect(!compatible.name.contains("Ollama"))
    }

    @Test func theLiveProviderAndGrounderOnlyReceiveDataWhileLiveIsOn() throws {
        let session = try JSONDecoder().decode(SessionCreated.self, from: Data(#"""
            {"session":"s","services":{
              "planner":{"vendor":"openrouter","route":"google"},
              "checker":{"vendor":"openai"},
              "speech":{"vendor":"openai"},
              "grounder":{"vendor":"gemini"},
              "live_openai":{"vendor":"openai","host":"voice.example"},
              "live_gemini":{"vendor":"gemini","host":"unused.example"}
            }}
            """#.utf8))
        let services = try #require(session.services)
        let ordinary = Disclosure.Sharing(services, brain: nil, live: nil, cloudReply: true)
        #expect(ordinary.recipients == ["OpenRouter (Google model)", "OpenAI"])
        #expect(ordinary.voice == ["OpenAI"] && ordinary.replies == ["OpenAI"])
        let stream = Disclosure.Sharing(services, brain: nil, live: "openai-realtime:test", cloudReply: false)
        #expect(stream.screen.contains("Google") && !stream.voice.contains("Google"))
        #expect(stream.voice.contains("the OpenAI server at voice.example"))
        #expect(!stream.summary().contains("unused"))
    }

    @Test func onlyTheRemoteHostIsShown() {
        for host in ["localhost.", "127.9.9.9", "[::ffff:127.0.0.2]", "::1"] {
            #expect(Disclosure.isLoopback(host: host))
        }
        for host in ["::127.0.0.1", "localhost.example", "127.0.0.1.example", "::ffff:10.0.0.1"] {
            #expect(!Disclosure.isLoopback(host: host))
        }
        #expect(Disclosure.remoteBrain(URL(string: "wss://brain.example/path?token=private")) == "the service at brain.example")
        #expect(Disclosure.localServer(baseURL: "invalid private url")?.contains("private") == false)
    }

    @Test func firstRunTextNamesTheProviderAndScope() {
        let report = Disclosure.Sharing(provider: "OpenAI", openAIKey: true)
        #expect(report.summary() == "Your whole display and app text go to OpenAI. Microphone audio goes to OpenAI.")
        #expect(report.summary(capture: .app, targetApp: "Safari")
            == "Only the windows and text of Safari go to OpenAI. Microphone audio goes to OpenAI.")
        #expect(!report.summary(targetApp: "Safari").contains("Safari"))
        #expect(report.summary(capture: .app).contains("one app you choose"))
        #expect(Disclosure.Sharing(provider: "Demo").summary()
            == "Your whole display and app text stay on this Mac. Audio stays on this Mac.")
    }

    @Test func voiceThatStaysOnTheMacIsNotListedAsSent() {
        let local = Disclosure.Sharing(provider: "Anthropic", liveProvider: "gemini-live:x", openAIKey: true, voiceLocal: true)
        #expect(local.recipients == ["Anthropic", "OpenAI"] && local.voice.isEmpty)
        #expect(local.summary().hasSuffix("Audio stays on this Mac."))
        #expect(!local.summary().contains("Microphone audio goes"))
        let live = Disclosure.Sharing(provider: "Anthropic", liveProvider: "gemini-live:x", openAIKey: true)
        #expect(live.screen == ["Anthropic", "Google", "OpenAI"])
        #expect(live.voice == ["Google", "OpenAI"])
    }

    @Test func localVoiceWorksWithConsentAndNamedCompanies() {
        // OpenAI stays named with its key saved even with local voice: the safety check uses it.
        #expect(Disclosure.recipients(provider: "Anthropic", liveProvider: nil, openAIKey: true, voiceLocal: true)
            == ["Anthropic", "OpenAI"])
        // The ChatGPT plan and a remote Ollama are still named (#53).
        #expect(Disclosure.recipients(provider: "OpenAI", model: "gpt-6-luna", liveProvider: nil, openAIKey: false, voiceLocal: true)
            == ["OpenAI"])
        #expect(Disclosure.recipients(provider: "Local", liveProvider: "gemini-live:x", openAIKey: false,
                                      localBaseURL: "http://gpu-box.lan:11434/v1", voiceLocal: true)
            == ["the Ollama server at gpu-box.lan"])
        // Consent: what was accepted with local voice covers the same set; once the
        // brain no longer reports local voice and Live is on, its company is new and asked for.
        var consent = Disclosure.Consent()
        let local = Disclosure.recipients(provider: "Anthropic", liveProvider: "gemini-live:x", openAIKey: false, voiceLocal: true)
        consent.accept(local)
        #expect(consent.covers(local))
        let cloud = Disclosure.recipients(provider: "Anthropic", liveProvider: "gemini-live:x", openAIKey: false)
        #expect(!consent.covers(cloud) && consent.unaccepted(cloud) == ["Google"])
    }

    @Test func localVoiceAndMemoryBothShow() {
        let report = Disclosure.Sharing(provider: "Anthropic", liveProvider: "gemini-live:x", voiceLocal: true)
        #expect(report.summary(memory: Disclosure.memorySent)
            == "Your whole display and app text go to Anthropic. Audio stays on this Mac. " + Disclosure.memorySent)
    }

    @Test func firstRunMentionsMemoryOnlyWhenOn() {
        let report = Disclosure.Sharing(provider: "OpenAI")
        let on = report.summary(memory: Disclosure.memorySent)
        #expect(!report.summary().contains("Memory"))
        #expect(on == report.summary() + " " + Disclosure.memorySent)
        #expect(on.contains("recent tasks and stated preferences") && on.contains("~/.letitcook"))
        let local = Disclosure.Sharing(provider: "Demo").summary(memory: Disclosure.memoryLocal)
        #expect(local.hasSuffix(Disclosure.memoryLocal) && local.contains("stay on this Mac"))
    }

    @Test func recipientsAreEveryCompanyThatGetsData() {
        // Planner, Live model and OpenAI (speech-to-text, safety check), once each.
        #expect(Disclosure.recipients(provider: "OpenAI", liveProvider: "openai-realtime:gpt-realtime", openAIKey: true) == ["OpenAI"])
        #expect(Disclosure.recipients(provider: "OpenRouter", liveProvider: "gemini-live:gemini-4-live", openAIKey: true)
            == ["OpenRouter", "Google", "OpenAI"])
        #expect(Disclosure.recipients(provider: "Anthropic", liveProvider: nil, openAIKey: false) == ["Anthropic"])
        #expect(Disclosure.recipients(provider: "DeepSeek", model: "deepseek-flash", liveProvider: nil, openAIKey: false) == ["DeepSeek"])
        // Local and Demo models keep frames on the Mac.
        #expect(Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false).isEmpty)
        #expect(Disclosure.recipients(provider: "Demo", liveProvider: nil, openAIKey: true) == ["OpenAI"])
        #expect(Disclosure.list(["A", "B"]) == "A and B")
    }

    /// The Live model's company is named only while Live is on: the Demo model
    /// with Live off must not say the screen goes to Google.
    @Test func firstRunNamesTheLiveModelOnlyWhileLiveIsOn() {
        let demo = Disclosure.Sharing(provider: "Demo")
        #expect(!demo.summary().contains("Google") && demo.summary().contains("stay on this Mac"))
        let live = Disclosure.Sharing(provider: "Demo", liveProvider: "gemini-live:gemini-4-live")
        #expect(live.screen == ["Google"] && live.voice == ["Google"])
        #expect(Disclosure.Sharing(provider: "Anthropic", liveProvider: "gemini-live:gemini-4-live")
            .summary().contains("to Anthropic and Google."))
    }

    /// The ChatGPT plan sends screenshots to OpenAI through the Codex CLI, with
    /// no OpenAI key saved: it must never read as "stays on this Mac".
    @Test func chatGPTPlanNamesOpenAIWithoutAKey() {
        #expect(Disclosure.company(vendor: "chatgpt") == "OpenAI" && Disclosure.company(vendor: "codex") == "OpenAI")
        #expect(Disclosure.recipients(provider: ChatGPTPlan.providerName, liveProvider: nil, openAIKey: false) == ["OpenAI"])
        let text = Disclosure.Sharing(provider: ChatGPTPlan.providerName).summary()
        #expect(text.hasPrefix("Your whole display and app text go to OpenAI."))
        #expect(Disclosure.menuBarTitle(capture: .screen, targetApp: nil,
                                        recipients: Disclosure.recipients(provider: ChatGPTPlan.providerName, liveProvider: nil,
                                                                          openAIKey: false)) == "Screen → OpenAI")
    }

    /// Picking DeepSeek (planner, and push to talk when no OpenAI key is
    /// saved) adds DeepSeek: nothing goes there until the user agrees to a
    /// disclosure that names it.
    @Test func switchingToDeepSeekAsksAgainAndNamesIt() {
        var consent = Disclosure.Consent()
        consent.accept(Disclosure.recipients(provider: "OpenAI", liveProvider: nil, openAIKey: true))
        let deepseek = Disclosure.recipients(provider: "DeepSeek", model: "deepseek-flash", liveProvider: nil, openAIKey: false)
        #expect(deepseek == ["DeepSeek"])
        #expect(!consent.covers(deepseek) && consent.unaccepted(deepseek) == ["DeepSeek"])
        #expect(Disclosure.newRecipientsLine(consent.unaccepted(deepseek)) == "New since you last agreed: DeepSeek.")
        // With an OpenAI key saved, push to talk and the safety check use OpenAI: both named.
        #expect(Disclosure.recipients(provider: "DeepSeek", model: nil, liveProvider: nil, openAIKey: true) == ["DeepSeek", "OpenAI"])
        // A DeepSeek model routed through OpenRouter names both.
        #expect(Disclosure.recipients(provider: "OpenRouter", model: "deepseek/deepseek-chat", liveProvider: nil, openAIKey: false)
            == ["OpenRouter (DeepSeek model)"])
    }

    /// Turning Live on adds the Live model's company: the accepted set does
    /// not cover it, so the app asks again and names who is new.
    @Test func liveOnAddsGoogleAndAsks() {
        var consent = Disclosure.Consent()
        let liveOff = Disclosure.recipients(provider: "OpenAI", liveProvider: nil, openAIKey: false)
        let liveOn = Disclosure.recipients(provider: "OpenAI", liveProvider: "gemini-live:gemini-4-live", openAIKey: false)
        #expect(!consent.covers(liveOff))  // first run: always asks
        consent.accept(liveOff)
        #expect(consent.covers(liveOff))
        #expect(!consent.covers(liveOn) && consent.unaccepted(liveOn) == ["Google"])
        #expect(Disclosure.newRecipientsLine(consent.unaccepted(liveOn)) == "New since you last agreed: Google.")
        consent.accept(liveOn)
        #expect(consent.covers(liveOn) && consent.covers(liveOff))
        #expect(Disclosure.newRecipientsLine([]) == nil)
        // The Demo model with Live off sends nothing, but the first run still asks once.
        var demo = Disclosure.Consent()
        let demoOff = Disclosure.recipients(provider: "Demo", liveProvider: nil, openAIKey: false)
        #expect(demoOff.isEmpty && !demo.covers(demoOff))
        demo.accept(demoOff)
        #expect(demo.covers(demoOff))
        #expect(!demo.covers(Disclosure.recipients(provider: "Demo", liveProvider: "gemini-live:gemini-4-live", openAIKey: false)))
    }

    /// Switching to a new company asks; switching back to one already
    /// accepted does not.
    @Test func switchingBackToAnAcceptedCompanyDoesNotAsk() {
        var consent = Disclosure.Consent()
        let openAI = Disclosure.recipients(provider: "OpenAI", liveProvider: nil, openAIKey: false)
        let anthropic = Disclosure.recipients(provider: "Anthropic", liveProvider: nil, openAIKey: false)
        consent.accept(openAI)
        #expect(!consent.covers(anthropic) && consent.unaccepted(anthropic) == ["Anthropic"])
        consent.accept(anthropic)
        #expect(consent.covers(openAI))  // back to OpenAI: no new disclosure
        #expect(consent.covers(anthropic))
        #expect(consent.accepted == ["Anthropic", "OpenAI"])
    }

    /// Accepted "on this Mac only" with the Demo model, then switched to
    /// OpenAI: a new company, so the app asks before anything goes there.
    @Test func demoToOpenAIAsks() {
        var consent = Disclosure.Consent()
        consent.accept(Disclosure.recipients(provider: "Demo", liveProvider: nil, openAIKey: false))
        let openAI = Disclosure.recipients(provider: "OpenAI", model: "gpt-6-luna", liveProvider: nil, openAIKey: false)
        #expect(!consent.covers(openAI) && consent.unaccepted(openAI) == ["OpenAI"])
        // Saving an OpenAI key (speech-to-text, safety check) also adds OpenAI.
        #expect(!consent.covers(Disclosure.recipients(provider: "Demo", liveProvider: nil, openAIKey: true)))
    }

    /// The Local model stays "on this Mac" only when Ollama listens on a
    /// loopback address; any other host is named.
    @Test func nonLoopbackOllamaIsNotThisMac() {
        #expect(Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false).isEmpty)
        for url in ["http://localhost:11434/v1", "http://127.0.0.1:11434/v1", "http://[::1]:11434/v1"] {
            #expect(Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false, localBaseURL: url).isEmpty)
        }
        let remote = Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false,
                                           localBaseURL: "https://gpu-box.example.net/v1")
        #expect(remote == ["the Ollama server at gpu-box.example.net"])
        let report = Disclosure.Sharing(provider: "Local", localBaseURL: "https://gpu-box.example.net/v1")
        #expect(report.summary().hasPrefix("Your whole display and app text go to the Ollama server at gpu-box.example.net."))
        #expect(Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false,
                                      localBaseURL: "http://192.168.1.20:11434/v1") == ["the Ollama server at 192.168.1.20"])
        #expect(!Disclosure.isLoopback(host: "127.example.com") && Disclosure.isLoopback(host: "127.0.0.2"))
        // A remote Ollama is a new recipient: accepting "this Mac" does not cover it.
        var consent = Disclosure.Consent()
        consent.accept([])
        #expect(!consent.covers(remote))
        // Where the brain reads it: the variable first, then the config file.
        let toml = "provider = \"ollama:x\"\n[base_urls]\nollama = \"http://gpu-box.example.net:11434/v1\" # remote\n"
        #expect(Disclosure.ollamaBaseURL(env: [:], configText: toml) == "http://gpu-box.example.net:11434/v1")
        #expect(Disclosure.ollamaBaseURL(env: ["LET_IT_COOK_OLLAMA_BASE_URL": "http://10.0.0.5/v1"], configText: toml)
            == "http://10.0.0.5/v1")
        #expect(Disclosure.ollamaBaseURL(env: [:], configText: "base_urls.ollama = 'http://h/v1'\n") == "http://h/v1")
        #expect(Disclosure.ollamaBaseURL(env: [:], configText: "[base_urls]\nopenai = \"x\"\n") == nil)
        #expect(Disclosure.ollamaBaseURL(env: [:], configText: nil) == nil)
    }

    @Test func consentLoadsTheSetOrMigratesTheOldFlag() {
        for old in [Disclosure.Consent.load(stored: ["OpenAI"], legacyAccepted: true, legacyRecipients: { ["X"] }),
                    Disclosure.Consent.load(stored: nil, legacyAccepted: true, legacyRecipients: { ["OpenAI"] })] {
            #expect(old.accepted == ["OpenAI"])
            #expect(old.covers(["OpenAI"], capture: .app))
            #expect(!old.covers(["OpenAI"]) && !old.covers([]))
            #expect(!old.covers(["OpenAI", "Google"], capture: .app))
            #expect(!old.covers([], capture: .app, voice: ["OpenAI"]))
        }
        #expect(Disclosure.Consent.load(stored: nil, legacyAccepted: false, legacyRecipients: { ["OpenAI"] }).accepted == nil)
        #expect(Disclosure.Consent.load(stored: [], legacyAccepted: false, legacyRecipients: { [] }).covers([], capture: .app))
    }

    @Test func consentSurvivesRelaunchWithoutMixingScopesOrRoles() throws {
        var consent = Disclosure.Consent()
        consent.accept([], capture: .app)
        #expect(consent.covers([], capture: .app) && !consent.covers([]))
        consent.accept([], voice: ["DeepSeek"], replies: ["OpenAI"])
        #expect(consent.covers([]) && !consent.covers(["DeepSeek"], capture: .app))
        consent.accept(["Google"])
        consent.accept(["OpenAI"], capture: .app)
        let data = try #require(consent.stored)
        let saved = Disclosure.Consent.load(grants: data, stored: ["X"], legacyAccepted: true, legacyRecipients: { ["Y"] })
        #expect(saved == consent)
        #expect(saved.covers(["Google"], voice: ["DeepSeek"], replies: ["OpenAI"]))
        #expect(saved.covers(["Google", "OpenAI"], capture: .app))
        #expect(!saved.covers(["OpenAI"]) && !saved.covers(["DeepSeek"]))
        #expect(!saved.covers([], voice: ["Google"]) && !saved.covers([], replies: ["DeepSeek"]))
        let broken = Disclosure.Consent.load(grants: Data([1]), stored: ["X"], legacyAccepted: true, legacyRecipients: { ["Y"] })
        #expect(!broken.covers([], capture: .app))
        let invalid = try PropertyListEncoder().encode(["windows": [], "display": ["X"], "audio": [], "speech": []])
        let partial = Disclosure.Consent.load(grants: invalid, stored: nil, legacyAccepted: false, legacyRecipients: { [] })
        #expect(!partial.covers(["X"]))
    }

    /// A router passes the request to another company: name both.
    @Test func routedModelsNameTheModelsCompany() {
        #expect(Disclosure.recipients(provider: "OpenRouter", model: "google/gemini-3.1-flash-lite", liveProvider: nil, openAIKey: false)
            == ["OpenRouter (Google model)"])
        #expect(Disclosure.recipients(provider: "OpenRouter", model: "anthropic/claude-haiku-5.5",
                                      liveProvider: "gemini-live:gemini-4-live", openAIKey: true)
            == ["OpenRouter (Anthropic model)", "Google", "OpenAI"])
        #expect(Disclosure.plannerName(provider: "OpenRouter", model: "someone-new/model") == "OpenRouter")
        #expect(Disclosure.plannerName(provider: "OpenAI", model: "gpt-6-luna") == "OpenAI")
        #expect(Disclosure.plannerName(provider: "Local", model: "qwen/qwen2.5vl") == nil)  // stays on the Mac
        let report = Disclosure.Sharing(provider: "OpenRouter", model: "google/gemini-3.1-flash-lite", openAIKey: true)
        #expect(report.summary().contains("to OpenRouter (Google model) and OpenAI."))
    }

    /// Idle: frames stay with the brain on this Mac until you ask.
    @Test func idleIndicatorSaysSharedWhenYouAsk() {
        #expect(Disclosure.menuBarTitle(capture: .screen, targetApp: nil, recipients: ["OpenAI"], active: false)
            == "Shared with OpenAI when you ask")
        #expect(Disclosure.menuBarTitle(capture: .app, targetApp: "Safari", recipients: ["OpenAI", "Google"], active: false)
            == "Shared with OpenAI and Google when you ask")
        #expect(!Disclosure.Sharing(provider: "OpenAI").summary().contains("Sending"))
        #expect(Disclosure.menuBarTitle(capture: .app, targetApp: nil, recipients: ["OpenAI"]) == "Private: no app picked")
        #expect(Disclosure.menuBarTitle(capture: .screen, targetApp: nil, recipients: []) == "Stays on this Mac")
    }

    @Test func indicatorSaysWhatAndToWhom() {
        let report = Disclosure.Sharing(provider: "OpenAI", liveProvider: "gemini-live:x", cloudReply: true)
        #expect(report.summary(capture: .app, targetApp: "Safari")
            == "Only the windows and text of Safari go to OpenAI and Google. Microphone audio goes to Google. OpenAI receives spoken replies as text.")
        #expect(Disclosure.menuBarTitle(capture: .screen, targetApp: nil, recipients: ["OpenAI", "Google"]) == "Screen → OpenAI, Google")
        #expect(Disclosure.menuBarTitle(capture: .app, targetApp: "Safari", recipients: ["OpenAI"]) == "Safari → OpenAI")
    }

    @Test func sessionCreateCarriesCaptureAndConfirmations() throws {
        let d = DisplayInfo(id: 1, widthPt: 100, heightPt: 100, scale: 2, originX: 0, originY: 0)
        let screen = try JSONSerialization.jsonObject(with: JSONEncoder().encode(
            SessionCreate(displays: [d], mode: .background, inputBackend: "ax+pid"))) as? [String: Any]
        #expect(screen?["capture"] as? String == "screen")
        #expect(screen?["confirmations"] == nil)  // default on: not sent
        let priv = try JSONSerialization.jsonObject(with: JSONEncoder().encode(
            SessionCreate(displays: [d], mode: .background, inputBackend: "ax+pid", targetApp: "FixtureApp",
                          capture: .app, confirmations: false))) as? [String: Any]
        #expect(priv?["capture"] as? String == "app")
        #expect(priv?["confirmations"] as? Bool == false)
    }
}
