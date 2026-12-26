import Foundation

extension LocalSpeechModel {
    /// CLI default. The suggestion in onboarding also considers the spoken language.
    public static let defaultID = "parakeet:v3"
    public static func suggested(for language: String) -> String {
        let code = language.lowercased().prefix { $0 != "-" && $0 != "_" }
        switch code {
        case "zh", "yue", "ja", "ko": return "sensevoice:small"
        case "ar", "hi", "th", "vi", "id", "fa", "he", "tr": return "whisper:small"
        default: return defaultID
        }
    }

    public var terms: URL? {
        id == "sensevoice:small" ? URL(string: "https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE") : nil
    }
}

/// The on-device speech model installer as a pure state machine: one model
/// at a time, fed by the lines of `let-it-cook speech-model` (status, install).
/// Nothing is downloaded until the user picks a model; a download that
/// stops before `ready` is a failure, a cancelled one is back to missing,
/// and a finished one is the model to use. The brain checks every file's
/// SHA-256 before it counts (src/letitcook/audio/local_speech.py).
public struct SpeechInstall: Equatable, Sendable {
    public private(set) var states: [String: SpeechModelState] = [:]
    /// The model being downloaded, nil when idle.
    public private(set) var working: String?
    private var receivedReady = false

    public init() {}

    public func state(_ id: String) -> SpeechModelState { states[id] ?? .checking }

    /// Downloaded and checked on this Mac.
    public var installed: [String] { LocalSpeechModel.all.map(\.id).filter { states[$0] == .ready } }

    /// A `speech-model status` line ("<spec> ready" or "<spec> missing").
    /// The model being downloaded keeps its progress.
    public mutating func status(line: String) {
        guard let s = LocalSpeechModel.status(line: line), s.id != working else { return }
        states[s.id] = s.state
    }

    /// The user picked a model to download. Refused while another one is
    /// downloading, for an unknown model, or for one already here.
    @discardableResult
    public mutating func begin(_ id: String) -> Bool {
        guard working == nil, LocalSpeechModel.named(id) != nil, states[id] != .ready else { return false }
        working = id
        receivedReady = false
        states[id] = .downloading(0)
        return true
    }

    /// One line of `speech-model install` output for the model being downloaded.
    public mutating func install(line: String) {
        guard let id = working, let s = SpeechModelState(line: line) else { return }
        if case .failed = states[id] { return }
        receivedReady = s == .ready
        if receivedReady { return }
        if case .downloading(let p) = s, case .downloading(let before)? = states[id], p < before { return }
        states[id] = s
    }

    /// The install tool ended. Returns the model to use when it is ready.
    @discardableResult
    public mutating func ended(succeeded: Bool = true) -> String? {
        guard let id = working else { return nil }
        working = nil
        if case .failed = states[id] { return nil }
        let ok = succeeded && receivedReady
        states[id] = ok ? .ready : .failed("The download stopped. Try again.")
        return ok ? id : nil
    }

    /// The user cancelled: the partial download is dropped (the brain keeps
    /// only files whose hash matched), and the model is missing again.
    public mutating func cancel() {
        guard let id = working else { return }
        working = nil
        states[id] = .missing
    }

    /// The model was removed from disk.
    public mutating func removed(_ id: String) {
        guard id != working else { return }
        states[id] = .missing
    }

    /// The row's progress, 0...1, while downloading.
    public func progress(_ id: String) -> Double? {
        if case .downloading(let p) = state(id) { return p }
        return nil
    }
}
