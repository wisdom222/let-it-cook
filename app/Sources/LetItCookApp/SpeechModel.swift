import Foundation
import LetItCookClient
import LetItCookCore
import SwiftUI

/// The on-device speech models: asks the brain's `speech-model` command to
/// check, download or remove them, one at a time, and follows its output.
/// The states live in `SpeechInstall` (LetItCookCore), which is tested.
/// Used by Settings > Voice and by the Voice step of onboarding.
final class SpeechModels: ObservableObject {
    @Published private(set) var flow = SpeechInstall()
    @Published var available = true
    @Published var needsRuntime = false  // this brain has no local-stt extra: nothing to download into
    @Published private(set) var removing: String?  // the model being removed
    @Published private(set) var removalErrors: [String: String] = [:]  // why the last remove failed, by model
    private var process: ToolOutput?
    /// The brain's command line for `speech-model ...`; a fake tool in tests.
    var tool: ([String]) throws -> (executable: String, arguments: [String]) = {
        let c = try BrainProcess.tool($0)
        return (c.executable, c.arguments)
    }

    init(preview: SpeechInstall? = nil) {
        if let preview { flow = preview }
    }

    func state(_ id: String) -> SpeechModelState { flow.state(id) }
    /// The model being downloaded or removed.
    var working: String? { flow.working ?? removing }

    func refresh() {
        var snapshot = SpeechInstall(), runtime = false
        run(["status"]) { line in
            if line == "needs-runtime" { runtime = true }
            snapshot.status(line: line)
        } end: { [weak self] ok in
            self?.needsRuntime = ok && runtime
            self?.available = ok && !snapshot.states.isEmpty
            if ok { self?.flow = snapshot }
        }
    }

    /// Downloads one model (only when the user picked it); `done` gets it once ready.
    func install(_ id: String, then done: @escaping () -> Void) {
        guard process == nil, flow.begin(id) else { return }
        removalErrors[id] = nil
        run(["install", id]) { [weak self] line in
            self?.flow.install(line: line)
        } end: { [weak self] ok in
            if self?.flow.ended(succeeded: ok) == id { done() }
        }
    }

    func remove(_ id: String) {
        guard process == nil, working == nil else { return }
        removing = id
        removalErrors[id] = nil
        var output: [String] = []
        run(["remove", id]) { output.append($0) } end: { [weak self] ok in
            self?.removing = nil
            if let why = SpeechModelState.removalError(succeeded: ok, output: output) {
                // Files may remain: show why, and re-read what is really on disk.
                self?.removalErrors[id] = why
                self?.refresh()
            } else {
                self?.flow.removed(id)
            }
        }
    }

    func cancel() {
        process?.cancel()
        process = nil
        removing = nil
        flow.cancel()
    }

    /// Runs the tool off the main thread; `line` and `end` come on it, and
    /// not at all once cancelled.
    private func run(_ action: [String], line: @escaping (String) -> Void, end: @escaping (Bool) -> Void) {
        guard process == nil else { return }
        guard let cmd = try? tool(["speech-model"] + action) else {
            available = false
            return end(false)
        }
        let p = ToolOutput(cmd.executable, cmd.arguments)
        process = p
        func onMain(_ f: @escaping () -> Void) {
            DispatchQueue.main.async { [weak self] in if self?.process === p { f() } }
        }
        DispatchQueue.global().async {
            let result = p.run(linesOnStdout: true) { text in onMain { line(text) } }
            onMain {
                self.process = nil
                end(result?.status == 0)
            }
        }
    }
}

/// Settings > Voice: who turns speech into text.
struct SpeechRecognitionSection: View {
    @ObservedObject var state: AppState
    @StateObject private var models = SpeechModels()
    @State private var requesting = false
    @State private var refused = false

    private func setRetry(_ enabled: Bool) {
        refused = false
        guard enabled else { state.appleSpeechRetry = false; return }
        requesting = true
        Task { @MainActor in
            let allowed = await MacSpeech.authorize()
            requesting = false
            refused = !allowed
            if allowed { state.appleSpeechRetry = true }
        }
    }

    var body: some View {
        Section(header: FormHeader("Speech recognition")) {
            Picker("Understand speech with", selection: $state.speechModel) {
                Text("Automatic").tag("")
                Text("OpenAI (cloud)").tag(BrainLaunch.Voice.cloudSTT)
                Text("Local Whisper server").tag(BrainLaunch.Voice.localSTT)
                ForEach(LocalSpeechModel.all.filter { models.state($0.id) == .ready || $0.id == state.speechModel }) {
                    Text($0.name + " (on this Mac)").tag($0.id)
                }
            }
            Picker("Language", selection: Binding(get: { state.voiceLanguage }, set: { code in
                state.voiceLanguage = code
                state.brainSettingsChanged()
            })) {
                ForEach(BrainLaunch.Voice.languages, id: \.code) { Text($0.name).tag($0.code) }
            }
            Text(note).font(T.callout).foregroundStyle(P.ink2)
            if state.remoteBrain == nil && state.voiceSession?.ptt_disabled != true {
                if state.autoStartBrain {
                    Toggle("Retry with Apple Speech on this Mac", isOn: Binding(get: { state.appleSpeechRetry }, set: setRetry))
                        .disabled(requesting || state.live || state.listening || state.current != nil)
                    if refused {
                        Text("Allow Let it Cook in System Settings → Privacy & Security → Speech Recognition.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                if state.appleSpeechRetry || LocalSpeechModel.all.contains(where: { $0.id != state.speechModel && models.state($0.id) == .ready }) {
                    Text("If your service is unavailable, an installed model can retry up to 25 seconds of speech. Apple Speech can help next when enabled and supported on this Mac. Your service may already have received the audio. The planner can receive the transcript.")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
        }
        .onAppear { models.refresh() }
        Section(header: FormHeader("Models on this Mac")) {
            if models.available {
                if models.needsRuntime {
                    Text("On-device speech is not part of this brain. Let-it-Cook.dmg includes it; for a source install with Python 3.12 or 3.13, run in the Let it Cook folder: make app")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
                ForEach(LocalSpeechModel.all) { row($0) }
            } else {
                Text("On-device speech needs Python 3.12 or 3.13. Install Python 3.13, delete the .venv folder in the Let it Cook folder, then run: make app")
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
    }

    func row(_ m: LocalSpeechModel) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 8) {
                Text(m.name)
                Text(m.size).font(T.caption).foregroundStyle(P.ink3)
                if let terms = m.terms { Link("Alibaba · Model license", destination: terms).font(T.callout) }
                Spacer()
                switch models.state(m.id) {
                case .checking, .unavailable: ProgressView().controlSize(.small)
                case .missing, .failed:
                    Button("Download") { models.install(m.id) { state.speechModel = m.id } }
                        .disabled(models.working != nil || models.needsRuntime)
                case .downloading(let p):
                    ProgressView(value: p).frame(width: 110)
                    Text("\(Int(p * 100)) %").font(T.mono.monospacedDigit()).foregroundStyle(P.ink2)
                    Button("Cancel") { models.cancel() }
                case .ready:
                    if state.speechModel == m.id {
                        Text("In use").font(T.caption).foregroundStyle(P.landed)
                            .help("Choose another speech source before removing this model.")
                    } else {
                        Button("Remove") { models.remove(m.id) }.disabled(models.working != nil)
                    }
                }
            }
            Text(m.note).font(T.callout).foregroundStyle(P.ink2)
            if case .failed(let why) = models.state(m.id) { Text(why).font(T.callout).foregroundStyle(.red) }
            if let why = models.removalErrors[m.id] { Text(why).font(T.callout).foregroundStyle(.red) }
        }
    }

    var note: String {
        switch state.speechModel {
        case "": return state.automaticSpeechNote
        case BrainLaunch.Voice.cloudSTT: return "Push-to-talk audio goes to OpenAI. Requires an OpenAI key in Settings → Models."
        case BrainLaunch.Voice.localSTT: return "Requires your own Whisper server at \(BrainLaunch.Voice.localURL). The transcript goes to your planner. Live is off."
        default: return "Audio stays on this Mac. The transcript can go to your planner. Live is off. A language hint can help Whisper and SenseVoice recognize short commands."
        }
    }
}
