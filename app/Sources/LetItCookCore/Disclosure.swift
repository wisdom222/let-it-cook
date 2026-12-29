import Foundation
import Network

/// What Let it Cook tells people about the data it sends, and to whom. Pure, so
/// the wording is tested and the same in onboarding, the popover and the
/// menu bar.
public enum Disclosure {
    /// The company that receives data for a brain vendor prefix; nil when
    /// nothing leaves the Mac (a local model, the scripted Demo).
    public static func company(vendor: String) -> String? {
        switch vendor.lowercased() {
        case "openrouter": return "OpenRouter"
        case "openai", "openai-realtime", "realtime": return "OpenAI"
        case "chatgpt", "codex": return "OpenAI"  // ChatGPT plan: screenshots go to OpenAI through the Codex CLI
        case "anthropic": return "Anthropic"
        case "gemini", "gemini-live", "gemini-computer-use": return "Google"
        case "deepseek": return "DeepSeek"
        case "vercel": return "Vercel"
        case "typesafe": return "TypeSafe"
        case "groq": return "Groq"
        case "dashscope", "qwen", "qwen-omni": return "Alibaba Cloud"
        default: return nil
        }
    }

    /// The company behind a routed model id (`google/gemini-3.1-flash-lite`
    /// on OpenRouter -> Google); nil when the prefix is unknown.
    public static func modelCompany(_ model: String) -> String? {
        guard let prefix = model.split(separator: "/").first, model.contains("/") else { return nil }
        switch prefix.lowercased() {
        case "google": return "Google"
        case "openai": return "OpenAI"
        case "anthropic": return "Anthropic"
        case "meta-llama", "meta": return "Meta"
        case "mistralai", "mistral": return "Mistral"
        case "qwen": return "Alibaba Cloud"
        case "x-ai", "xai": return "xAI"
        case "deepseek": return "DeepSeek"
        case "moonshotai": return "Moonshot AI"
        case "z-ai": return "Zhipu AI"
        case "amazon": return "Amazon"
        case "microsoft": return "Microsoft"
        case "cohere": return "Cohere"
        default: return nil
        }
    }

    public static func cloudTag(_ model: String) -> Bool {
        let id = model.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return id == "cloud" || id.hasSuffix(":cloud") || id.hasSuffix("-cloud")
    }

    /// The planner's recipient as people read it: "OpenAI", or for a router
    /// that passes the request on, "OpenRouter (Google model)".
    public static func plannerName(provider: String, model: String?, localBaseURL: String? = nil) -> String? {
        let selected = BrainLaunch.provider(named: provider)
        if selected.vendor == "ollama" {
            let server = localServer(baseURL: localBaseURL)
            return cloudTag(selected.modelID(model)) ? cloud("Ollama", via: server) : server
        }
        guard let company = company(vendor: selected.vendor) else { return nil }
        guard let model, let routed = modelCompany(model), routed != company else { return company }
        return "\(company) (\(routed) model)"
    }

    public static func recipients(provider: String, model: String? = nil, liveProvider: String?, openAIKey: Bool,
                                  localBaseURL: String? = nil, voiceLocal: Bool = false) -> [String] {
        Sharing(provider: provider, model: model, liveProvider: liveProvider, openAIKey: openAIKey,
                localBaseURL: localBaseURL, voiceLocal: voiceLocal).recipients
    }

    /// Match the service's loopback rule, including IPv4-mapped IPv6.
    public static func isLoopback(host: String) -> Bool {
        let h = host.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        if h == "localhost" || h == "localhost." { return true }
        if let v6 = IPv6Address(h) { return v6.isLoopback || (v6.isIPv4Mapped && v6.rawValue[12] == 127) }
        return IPv4Address(h)?.rawValue.first == 127
    }

    /// The Local model's server when it is not on this Mac ("the Ollama
    /// server at gpu-box.lan"); nil for the default or a loopback address.
    public static func localServer(baseURL: String?) -> String? {
        guard let raw = baseURL?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        guard let host = URL(string: raw)?.host, !host.isEmpty else { return "an unverified Ollama server" }
        return isLoopback(host: host) ? nil : "the Ollama server at \(host)"
    }

    public static func remoteBrain(_ url: URL?) -> String? {
        guard let host = url?.host, !isLoopback(host: host) else { return nil }
        return "the service at \(host)"
    }

    fileprivate static func cloud(_ label: String, via server: String?) -> String {
        let target = label == "Ollama" ? "Ollama Cloud" : "a cloud model"
        return server.map { "\(target) via \($0)" } ?? target
    }

    /// Names used for consent come from the same routes as the sharing indicator.
    public struct Sharing: Equatable {
        public let screen, voice, replies: [String]
        public var recipients: [String] { unique(screen + voice + replies) }

        /// Before the service identifies the actual routes, show the configured ones.
        /// A remote connection itself receives both frames and microphone data.
        public init(provider: String, model: String? = nil, liveProvider: String? = nil, openAIKey: Bool = false,
                    localBaseURL: String? = nil, voiceLocal: Bool = false, brain: String? = nil,
                    unverified: Bool = false, cloudReply: Bool = false) {
            let planner = plannerName(provider: provider, model: model, localBaseURL: localBaseURL)
            let stream = voiceLocal ? nil : liveProvider?.split(separator: ":").first.flatMap { company(vendor: String($0)) }
            let openAI = openAIKey ? "OpenAI" : nil
            let unknown = unverified ? "services this older connection cannot identify" : nil
            screen = unique([planner, stream, openAI, brain, unknown].compactMap { $0 })
            voice = unique([brain, stream, voiceLocal ? nil : openAI, unknown].compactMap { $0 })
            replies = cloudReply ? ["OpenAI"] : []
        }

        public init(_ services: [String: ServiceDestination], brain: String?, live: String?, cloudReply: Bool) {
            let company = live.flatMap { $0.split(separator: ":").first }.flatMap { Disclosure.company(vendor: String($0)) }
            let liveName = company.map { services[$0 == "Google" ? "live_gemini" : "live_openai"]?.name ?? $0 }
            let image = ["planner", "checker", "pointer"] + (live == nil ? [] : ["grounder"])
            screen = unique(([brain, liveName] + image.map { services[$0]?.name }).compactMap { $0 })
            voice = unique([brain, services["speech"]?.name, liveName].compactMap { $0 })
            replies = cloudReply ? ["OpenAI"] : []
        }

        public func summary(capture: CaptureMode = .screen, targetApp: String? = nil, memory: String? = nil) -> String {
            let subject = capture == .screen ? "Your whole display and app text"
                : "Only the windows and text of \(targetApp ?? "one app you choose")"
            let image = screen.isEmpty ? "\(subject) stay on this Mac." : "\(subject) go to \(list(screen))."
            let mic = voice.isEmpty ? "Audio stays on this Mac." : "Microphone audio goes to \(list(voice))."
            let speech = replies.isEmpty ? nil : "OpenAI receives spoken replies as text."
            return [image, mic, speech, memory].compactMap { $0 }.joined(separator: " ")
        }
    }

    static func unique(_ names: [String]) -> [String] {
        var seen = Set<String>()
        return names.filter { seen.insert($0).inserted }
    }

    /// The Ollama base URL the brain the app starts will use: the
    /// LET_IT_COOK_OLLAMA_BASE_URL variable, else `ollama` under
    /// `[base_urls]` (or `base_urls.ollama`) in the brain's config file.
    public static func ollamaBaseURL(env: [String: String], configText: String?) -> String? {
        baseURL(vendor: "ollama", env: env, configText: configText)
    }

    /// A vendor's base URL as the brain the app starts will read it
    /// (`Config.base_url_unchecked`): LET_IT_COOK_<VENDOR>_BASE_URL, else
    /// `<vendor>` under `[base_urls]` (or `base_urls.<vendor>`) in the config
    /// file. nil when neither is set (the brain's default).
    public static func baseURL(vendor: String, env: [String: String], configText: String?) -> String? {
        let name = "LET_IT_COOK_\(vendor.uppercased().replacingOccurrences(of: "-", with: "_"))_BASE_URL"
        if let v = env[name], !v.isEmpty { return v }
        guard let text = configText else { return nil }
        var section = ""
        for raw in text.split(separator: "\n", omittingEmptySubsequences: false) {
            let line = raw.split(separator: "#", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? ""
            let t = line.trimmingCharacters(in: .whitespaces)
            if t.hasPrefix("[") { section = t.trimmingCharacters(in: CharacterSet(charactersIn: "[] ")); continue }
            guard let eq = t.firstIndex(of: "=") else { continue }
            let key = t[..<eq].trimmingCharacters(in: .whitespaces).replacingOccurrences(of: "\"", with: "")
            let value = t[t.index(after: eq)...].trimmingCharacters(in: .whitespaces)
                .trimmingCharacters(in: CharacterSet(charactersIn: "\"'"))
            if (section == "base_urls" && key == vendor) || (section.isEmpty && key == "base_urls.\(vendor)") {
                return value.isEmpty ? nil : value
            }
        }
        return nil
    }

    /// "OpenAI", "OpenAI and Google", "OpenRouter, Google and OpenAI".
    public static func list(_ names: [String]) -> String {
        switch names.count {
        case 0: return ""
        case 1: return names[0]
        default: return names.dropLast().joined(separator: ", ") + " and " + names[names.count - 1]
        }
    }

    /// Who receives per-app notes: the planner only (they go into its prompt),
    /// named as in `recipients`; for the Local model, its server when that is
    /// not on this Mac. nil: they stay on this Mac.
    public static func notesRecipient(provider: String, model: String?, localBaseURL: String?) -> String? {
        plannerName(provider: provider, model: model, localBaseURL: localBaseURL)
    }

    /// Per-app notes (Settings > Privacy), in "What leaves your Mac" and the notes section.
    public static func appNotesLine(recipient: String?) -> String {
        guard let recipient else {
            return "Notes for one app stay on this Mac: the model you picked runs here."
        }
        return "Notes for one app go to \(recipient) with requests while that app is the one Let it Cook works in or the one in front."
    }

    /// Memory (Settings > Privacy), when the model is remote.
    public static let memorySent = "Memory is on. The built-in brain keeps recent tasks and stated preferences in ~/.letitcook and may send relevant matches to your selected model."
    /// Memory with a model on this Mac: nothing leaves it.
    public static let memoryLocal = "Memory is on. Your recent requests and preferences stay on this Mac with a local model."

    /// An empty grant allows local processing. A missing grant still needs review.
    /// A display grant includes one app. Microphone and reply grants never include images.
    public struct Consent: Equatable, Sendable, Codable {
        private var windows, display: Set<String>?
        private var audio = Set<String>(), speech = Set<String>()

        public init(accepted: Set<String>? = nil) {
            windows = accepted
            display = accepted
            audio = accepted ?? []
            speech = audio
        }

        public var accepted: Set<String>? { windows.map { $0.union(audio).union(speech) } }

        public func unaccepted(_ recipients: [String]) -> [String] {
            let known = accepted ?? []
            return recipients.filter { !known.contains($0) }
        }

        public func covers(_ screen: [String], capture: CaptureMode = .screen,
                           voice: [String] = [], replies: [String] = []) -> Bool {
            let images = capture == .screen ? display : windows
            return images?.isSuperset(of: screen) == true && audio.isSuperset(of: voice) && speech.isSuperset(of: replies)
        }

        public mutating func accept(_ screen: [String], capture: CaptureMode = .screen,
                                    voice: [String] = [], replies: [String] = []) {
            windows = (windows ?? []).union(screen)
            if capture == .screen { display = (display ?? []).union(screen) }
            audio.formUnion(voice)
            speech.formUnion(replies)
        }

        /// Older lists identify recipients but cannot establish display, microphone or reply scope.
        public static func load(grants: Data? = nil, stored: [String]?, legacyAccepted: Bool,
                                legacyRecipients: () -> [String]) -> Consent {
            if let grants {
                guard let saved = try? PropertyListDecoder().decode(Self.self, from: grants),
                      let windows = saved.windows, windows.isSuperset(of: saved.display ?? []) else { return Consent() }
                return saved
            }
            var consent = Consent()
            if let old = stored ?? (legacyAccepted ? legacyRecipients() : nil) { consent.windows = Set(old) }
            return consent
        }

        public var stored: Data? { try? PropertyListEncoder().encode(self) }
    }

    /// The extra line when the disclosure is shown again: who is new.
    public static func newRecipientsLine(_ new: [String]) -> String? {
        new.isEmpty ? nil : "New since you last agreed: \(list(new))."
    }

    /// The line under it, next to the Private mode link.
    public static let privateModeHint = "Private mode sends only the windows of one app you pick."

    /// The menu-bar line. While Let it Cook works on something (a task, push to
    /// talk, Live): "Screen → OpenAI", "Safari → OpenAI, Google". While idle
    /// frames stay with the brain on this Mac until you ask: "Shared with
    /// OpenAI when you ask".
    public static func menuBarTitle(capture: CaptureMode, targetApp: String?, recipients: [String], active: Bool = true) -> String {
        let app = targetApp.flatMap { $0.isEmpty ? nil : $0 }
        if capture == .app && app == nil { return "Private: no app picked" }
        if recipients.isEmpty { return "Stays on this Mac" }
        guard active else { return "Shared with \(list(recipients)) when you ask" }
        return "\(capture == .screen ? "Screen" : app ?? "") → \(recipients.joined(separator: ", "))"
    }
}

extension ServiceDestination {
    fileprivate static let servers = ["ollama": "Ollama", "vllm": "vLLM", "lmstudio": "LM Studio",
                                      "nemotron": "Nemotron", "openai-compatible": "model", "dexter": "Dexter"]
    /// Service reports become visible text and persisted grant names.
    fileprivate var reviewable: Bool {
        guard Disclosure.company(vendor: vendor) != nil || Self.servers[vendor] != nil else { return false }
        for value in [host, route].compactMap({ $0 }) {
            guard value.utf8.count <= 253, !value.isEmpty,
                  value.range(of: #"[^A-Za-z0-9_.:-]"#, options: .regularExpression) == nil,
                  BrainLaunch.redact(value, secrets: []) == value else { return false }
        }
        return true
    }

    public var name: String {
        let label = Disclosure.company(vendor: vendor) ?? Self.servers[vendor] ?? "unrecognized"
        let server = host.map { "the \(label) server at \($0)" }
        if route == "cloud", Self.servers[vendor] != nil { return Disclosure.cloud(label, via: server) }
        var name = server ?? label
        if let route { name += " (\(Disclosure.modelCompany(route + "/") ?? route) model)" }
        return name
    }
}

extension SessionCreated {
    public var reviewableServices: Bool {
        services?.allSatisfy { role, service in
            ["planner", "checker", "pointer", "grounder", "speech", "live_gemini", "live_openai"].contains(role)
                && service.reviewable
        } ?? true   // Older peers get a separate unknown-recipient warning.
    }

    /// Older services omitted loopback relays. Respect a cloud tag in their reported model.
    public var reportingCloudRelays: Self {
        var session = self
        guard services != nil else { return self }
        for (role, spec) in [("planner", provider), ("checker", decider)] {
            guard let spec, Disclosure.cloudTag(spec) else { continue }
            let parts = spec.split(separator: ":", maxSplits: 2).map { $0.trimmingCharacters(in: .whitespaces).lowercased() }
            guard parts.count > 1 else { continue }
            let vendor = parts[0] == "structured" ? parts[1] : parts[0]
            guard ServiceDestination.servers[vendor] != nil, services?[role]?.route == nil else { continue }
            session.services?[role] = ServiceDestination(vendor: vendor, route: "cloud", host: services?[role]?.host)
        }
        return session
    }
}
