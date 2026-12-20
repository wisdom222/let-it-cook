import Foundation
import LetItCookClient
import LetItCookCore
import SwiftUI

/// "Use my ChatGPT plan" for Settings and onboarding. Off by default: it is
/// on only while the provider is ChatGPT plan, which the user picks.
extension AppState {
    var useChatGPTPlan: Bool { provider == ChatGPTPlan.providerName }
    var canUseChatGPTPlan: Bool { chatgptSignIn.usable && !checkingAgents.contains(.codex) }

    /// Settings, onboarding and offers use the same check and replace a live session once.
    @discardableResult
    func chooseModel(_ name: String) -> Bool {
        let next = BrainLaunch.provider(named: name)
        guard next.name == name, provider != name else { return false }
        if name == ChatGPTPlan.providerName {
            guard canUseChatGPTPlan else { return false }
            defaults.set(provider, forKey: "providerBeforeChatGPT")
            defaults.set(model, forKey: "modelBeforeChatGPT")
        }
        let restore = useChatGPTPlan && name == defaults.string(forKey: "providerBeforeChatGPT")
        provider = name
        model = next.modelID(restore ? defaults.string(forKey: "modelBeforeChatGPT") : nil)
        applyBrainSettings()
        return true
    }

    func setUseChatGPTPlan(_ on: Bool) {
        guard on != useChatGPTPlan else { return }
        chooseModel(on ? ChatGPTPlan.providerName :
            ModelChoice.providerAfterChatGPTOff(previous: defaults.string(forKey: "providerBeforeChatGPT")))
    }

    /// What the popover offers while the selected model cannot do real work
    /// (the Demo model, or a provider with no key): the ChatGPT plan when the
    /// Codex CLI is signed in, else a provider whose key is saved, else Settings.
    var modelOffer: ModelChoice.Offer? {
        ModelChoice.offer(provider: provider, chatgpt: canUseChatGPTPlan ? .chatgpt : .unchecked, keySaved: keyIsSaved)
    }

    /// The offer's button. Returns false when there is nothing to switch to
    /// (the caller opens Settings > Models). A new company gets the
    /// disclosure again before any frame goes to it (connect() waits for it).
    @discardableResult
    func acceptModelOffer() -> Bool {
        let idle = !hasBrainConnection
        guard let name = modelOffer?.provider, chooseModel(name) else { return false }
        if idle { connect() }
        return true
    }

    /// A key was saved for `account`. On the Demo model this selects that
    /// key's provider, so Demo never silently stays on; then the brain restarts.
    func keySaved(account: String) {
        AppState.keyPresence.clear()
        if let name = ModelChoice.providerAfterSavingKey(current: provider, account: account) {
            chooseModel(name)
        } else {
            applyBrainSettings()
        }
    }

    func checkChatGPTPlan() { checkAgentAccounts(onlyCodex: true) }

    /// Settings checks just Codex. Onboarding can join that check without
    /// starting another process or overwriting the other accounts' results.
    func checkAgentAccounts(onlyCodex: Bool = false) {
        let requested = onlyCodex ? [.codex] : AgentCLI.allCases
        let pending = requested.filter { !checkingAgents.contains($0) }
        guard !pending.isEmpty else { return }
        checkingAgents.formUnion(pending)
        if !onlyCodex { agentAccounts = Dictionary(uniqueKeysWithValues: requested.map { ($0, .checking) }) }
        let env = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let nvm = (try? FileManager.default.contentsOfDirectory(atPath: home + "/.nvm/versions/node"))?
                .map { "\(home)/.nvm/versions/node/\($0)/bin" } ?? []
            let found = AgentAccounts.detect(pending, env: env, home: home, nvmBins: nvm)
            DispatchQueue.main.async { self?.checkedAgents(found) }
        }
    }

    func checkedAgents(_ found: [AgentCLI: AgentAccount]) {
        checkingAgents.subtract(found.keys)
        if !agentAccounts.isEmpty { agentAccounts.merge(found) { _, new in new } }
        guard let codex = found[.codex] else { return }
        switch codex {
        case .signedIn: chatgptSignIn = .chatgpt
        case .apiKeyOnly: chatgptSignIn = .apiKey
        case .signedOut: chatgptSignIn = .signedOut
        case .missing: chatgptSignIn = .missing
        default: chatgptSignIn = .unknown
        }
    }
}

/// The option row: toggle, one-line explanation, detected state.
struct ChatGPTPlanRow: View {
    @ObservedObject var state: AppState

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: Binding(get: { state.useChatGPTPlan }, set: { state.setUseChatGPTPlan($0) })) {
                Text("Use my ChatGPT plan")
            }
            .disabled(!state.useChatGPTPlan && !state.canUseChatGPTPlan)
            .accessibilityHint(ChatGPTPlan.explainer)
            Text(ChatGPTPlan.explainer).font(T.callout).foregroundStyle(P.ink2)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 6) {
                Image(systemName: state.chatgptSignIn.usable ? "checkmark.circle.fill" : "info.circle")
                    .foregroundStyle(state.chatgptSignIn.usable ? P.landed : P.ink3).font(.system(size: 11))
                Text(state.chatgptSignIn.summary).font(T.caption).foregroundStyle(P.ink3)
                Button("Check again") { state.checkChatGPTPlan() }.buttonStyle(LinkButton())
                    .disabled(state.checkingAgents.contains(.codex))
            }
        }
        .onAppear { if state.chatgptSignIn == .unchecked { state.checkChatGPTPlan() } }
    }
}
