import AVFoundation
import Foundation
import LetItCookCore

/// Spoken replies: every `say` line is spoken as it arrives.
///
/// The default engine is the on-device voice (AVSpeechSynthesizer): no key,
/// no network. The optional cloud voice uses the OpenAI key the app already
/// keeps for the brain, streams PCM and starts playing on the first chunk.
/// It is off by default and falls back to the on-device voice without a key.
/// `stop()` silences either engine at once (talk shortcut, Esc).
public protocol SpeechEngine: AnyObject {
    var name: String { get }
    /// Queue one line; lines play in order.
    func speak(_ text: String)
    /// Stop now and drop everything queued.
    func stop()
}

/// What the user picked in Settings > Voice.
public struct SpeechSettings: Equatable, Sendable {
    public enum Engine: String, CaseIterable, Sendable {
        case system  // on-device, default
        case openai  // cloud, optional
    }

    /// Spoken replies are opt-in: off unless the user turned them on.
    public var enabled = false
    public var engine: Engine = .system
    /// On-device: an AVSpeechSynthesisVoice identifier (nil = the system
    /// voice for the user's language). Cloud: an OpenAI voice name.
    public var voice: String?
    /// 0...1, 0.5 is normal speed.
    public var rate: Double = 0.5

    public init(enabled: Bool = false, engine: Engine = .system, voice: String? = nil, rate: Double = 0.5) {
        self.enabled = enabled
        self.engine = engine
        self.voice = voice
        self.rate = rate
    }

    public static let cloudVoices = ["alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer"]
}

public enum Speech {
    /// The engine for these settings, or nil when voice is off. The cloud
    /// voice needs an OpenAI key; without one the on-device voice speaks.
    public static func make(_ s: SpeechSettings, openAIKey: () -> String?) -> SpeechEngine? {
        guard s.enabled else { return nil }
        let local = SystemSpeech(voice: s.engine == .system ? s.voice : nil, rate: s.rate)
        if s.engine == .openai, let key = openAIKey()?.trimmingCharacters(in: .whitespacesAndNewlines), !key.isEmpty {
            let voice = s.voice.flatMap { SpeechSettings.cloudVoices.contains($0) ? $0 : nil } ?? "alloy"
            return OpenAISpeech(key: key, voice: voice, rate: s.rate, fallback: local)
        }
        return local
    }
}

// MARK: - On-device

public final class SystemSpeech: NSObject, SpeechEngine, AVSpeechSynthesizerDelegate {
    var caption: ((String) -> Void)?
    private var pending: Set<ObjectIdentifier> = []
    public let name = "system"
    // A cloud fallback or an idle voice may never actually speak.
    private lazy var synth: AVSpeechSynthesizer = {
        let engine = AVSpeechSynthesizer()
        engine.delegate = self
        return engine
    }()
    let voice: AVSpeechSynthesisVoice?
    let rate: Float

    public init(voice: String? = nil, rate: Double = 0.5) {
        self.voice = voice.flatMap { AVSpeechSynthesisVoice(identifier: $0) }
        // AVSpeechUtterance's own scale: 0...1, default 0.5.
        let lo = Double(AVSpeechUtteranceMinimumSpeechRate), hi = Double(AVSpeechUtteranceMaximumSpeechRate)
        self.rate = Float(lo + (hi - lo) * min(1, max(0, rate)))
        super.init()
    }

    /// The utterance `speak` plays for a line; nil for a blank one.
    public func utterance(_ text: String) -> AVSpeechUtterance? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return nil }
        let u = AVSpeechUtterance(string: t)
        u.voice = voice
        u.rate = rate
        return u
    }

    public func speak(_ text: String) {
        guard let u = utterance(text) else { return }
        pending.insert(ObjectIdentifier(u))
        synth.speak(u)  // queued after anything still speaking
    }

    public func stop() {
        guard !pending.isEmpty else { return }
        pending.removeAll()
        synth.stopSpeaking(at: .immediate)
    }

    // AVFoundation reports UTF-16 offsets. A range can end inside a
    // composed character (emoji, diacritics), never reveal half of it.
    static func prefix(_ text: String, through range: NSRange) -> String? {
        let s = text as NSString
        guard range.location >= 0, range.length > 0, range.location < s.length,
              range.length <= s.length - range.location else { return nil }
        return s.substring(to: NSMaxRange(s.rangeOfComposedCharacterSequences(for: range)))
    }

    public func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, willSpeakRangeOfSpeechString range: NSRange,
                                  utterance u: AVSpeechUtterance) {
        guard pending.contains(ObjectIdentifier(u)), let part = Self.prefix(u.speechString, through: range) else { return }
        caption?(part)
    }

    public func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish u: AVSpeechUtterance) {
        if pending.remove(ObjectIdentifier(u)) != nil { caption?(u.speechString) }
    }

    public func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel u: AVSpeechUtterance) {
        pending.remove(ObjectIdentifier(u))
    }

    /// Installed voices for the Settings picker: (identifier, "Name (language)").
    public static var voices: [(id: String, name: String)] {
        AVSpeechSynthesisVoice.speechVoices()
            .sorted { ($0.language, $0.name) < ($1.language, $1.name) }
            .map { ($0.identifier, "\($0.name) (\($0.language))") }
    }
}

// MARK: - Cloud (OpenAI), streamed

/// Where streamed PCM16 24 kHz mono audio goes. `VoicePlayer` plays it.
public protocol PCMSink: AnyObject {
    func play(_ pcm: Data, played: @escaping () -> Void)
    func flush()
}

extension VoicePlayer: PCMSink {}

/// PCM streams have no word timings. Pace captions from *played* samples,
/// not network arrival. A line can finish downloading long before it plays.
final class AudioCaption {
    var display: (String) -> Void
    private var seconds = 0.0
    private var queued = 0
    private var remaining = Substring()
    private var spent = 0.0
    private var final = false
    private var last = ""
    private let speed: Double

    init(speed: Double = 1, display: @escaping (String) -> Void) {
        self.speed = speed
        self.display = display
    }

    func update(_ value: String, final: Bool, extending: Bool = false) {
        // A verified append keeps the spoken prefix. The next fragment can still extend the last grapheme.
        if extending, let end = value.utf8.index(value.startIndex, offsetBy: last.utf8.count, limitedBy: value.endIndex),
           let cursor = String.Index(end, within: value) {
            remaining = value[cursor...]
            if !final { remaining = remaining.dropLast() }
        } else {
            remaining = value[...]
            spent = 0
        }
        self.final = final
        render()
    }

    func play(_ pcm: Data, on sink: PCMSink) {
        queued += 1
        let duration = Double(pcm.count) / 48_000
        sink.play(pcm) { [self] in
            DispatchQueue.main.async {
                self.seconds += duration
                self.queued -= 1
                self.render()
            }
        }
    }

    private func render() {
        var part = remaining.base
        if !final || queued > 0 {
            // Roughly five Han characters or sixteen Latin characters/sec.
            let budget = seconds * speed * 16
            while let ch = remaining.first {
                let cost = ch.unicodeScalars.contains { $0.value >= 0x2E80 } ? 3.0 : 1.0
                if spent + cost > budget { break }
                spent += cost
                remaining.removeFirst()
            }
            part = String(part[..<remaining.startIndex])
        }
        guard !part.isEmpty, part != last else { return }
        last = part
        display(part)
    }
}

public final class OpenAISpeech: SpeechEngine {
    public let name = "openai"
    public static let endpoint = URL(string: "https://api.openai.com/v1/audio/speech")!
    public static let model = "gpt-4o-mini-tts"
    /// 100 ms of PCM16 at 24 kHz: the first chunk played, and each after it.
    static let chunkBytes = 4_800

    /// Bytes of the response body as they arrive; throws on a non-2xx status.
    public typealias Fetch = (URLRequest) -> AsyncThrowingStream<Data, Error>

    let key: String
    let voice: String
    let speed: Double
    let sink: PCMSink
    let fetch: Fetch
    let fallback: SpeechEngine?
    /// Plain-words errors (never the key), for the client log.
    public var onError: ((String) -> Void)?
    var caption: ((String) -> Void)?

    private let lock = NSLock()
    // Stop invalidates the line immediately, then waits for the packet in flight.
    // A sink can also call stop synchronously from inside play.
    private let playback = NSRecursiveLock()
    private var queue: [String] = []
    private var worker: Task<Void, Never>?
    private var generation = 0

    public init(key: String, voice: String = "alloy", rate: Double = 0.5, sink: PCMSink = VoicePlayer(),
                fallback: SpeechEngine? = nil, fetch: @escaping Fetch = OpenAISpeech.urlSessionFetch) {
        self.key = key
        self.voice = voice
        // 0.5 -> 1x; 0 -> 0.5x; 1 -> 2x (the API takes 0.25...4).
        self.speed = pow(2, (min(1, max(0, rate)) - 0.5) * 2)
        self.sink = sink
        self.fallback = fallback
        self.fetch = fetch
    }

    public func request(for text: String) -> URLRequest {
        var r = URLRequest(url: Self.endpoint)
        r.httpMethod = "POST"
        r.timeoutInterval = 20
        r.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let body: [String: Any] = ["model": Self.model, "input": text, "voice": voice, "response_format": "pcm",
                                   "speed": (speed * 100).rounded() / 100]
        r.httpBody = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
        return r
    }

    public func speak(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        lock.withLock {
            queue.append(String(t.prefix(4_000)))
            if worker == nil { worker = Task { [weak self, generation] in await self?.drain(generation) } }
        }
    }

    public func stop() {
        let old = lock.withLock {
            generation &+= 1
            queue.removeAll()
            defer { worker = nil }
            return worker
        }
        old?.cancel()
        playback.withLock {
            sink.flush()
            fallback?.stop()
        }
    }

    func next(_ gen: Int) -> String? {
        lock.lock()
        defer { lock.unlock() }
        guard gen == generation, !queue.isEmpty else {
            if gen == generation { worker = nil }
            return nil
        }
        return queue.removeFirst()
    }

    @discardableResult
    private func deliver(_ gen: Int, _ body: () -> Void) -> Bool {
        playback.withLock {
            guard lock.withLock({ gen == generation }), !Task.isCancelled else { return false }
            body()
            return true
        }
    }

    /// One line at a time; each line's audio is scheduled while it streams,
    /// so the player starts on the first chunk and lines stay in order.
    @MainActor func drain(_ gen: Int) async {
        while let text = next(gen) {
            var pending = Data()
            var played = false
            let line = AudioCaption(speed: speed) { [weak self] part in
                self?.deliver(gen) { self?.caption?(part) }
            }
            line.update(text, final: false)
            do {
                for try await bytes in fetch(request(for: text)) {
                    pending.append(bytes)
                    while pending.count >= Self.chunkBytes {
                        guard deliver(gen, { line.play(pending.prefix(Self.chunkBytes), on: sink) }) else { return }
                        pending.removeFirst(Self.chunkBytes)
                        played = true
                    }
                }
                let even = pending.count - pending.count % 2
                guard played || even > 0 else { throw FetchError.empty }
                deliver(gen) {
                    if even > 0 { line.play(pending.prefix(even), on: sink) }
                    line.update(text, final: true)
                }
            } catch {
                let local = played ? nil : fallback
                let note = local == nil ? "showing the text" : "using the on-device voice"
                deliver(gen) { onError?("cloud voice failed: \(Self.describe(error)), \(note)") }
                deliver(gen) {
                    if let local { local.speak(text) } else { line.update(text, final: true) }
                }
            }
        }
    }

    public enum FetchError: Error, Equatable { case status(Int), empty }

    static func describe(_ error: Error) -> String {
        if case FetchError.status(let code) = error { return "HTTP \(code)" }
        if case FetchError.empty = error { return "no audio" }
        return (error as? URLError).map { "network error \($0.code.rawValue)" } ?? "error"
    }

    // Keep a warm connection for successive lines without sharing app cookies or caches.
    private static let service = ServiceSession.make(timeout: 300)

    /// URLSession streaming: yields the body in pieces as they arrive.
    public static func urlSessionFetch(_ request: URLRequest) -> AsyncThrowingStream<Data, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let (bytes, response) = try await service.bytes(for: request)
                    if let http = response as? HTTPURLResponse, !(200..<300).contains(http.statusCode) {
                        throw FetchError.status(http.statusCode)
                    }
                    var buf = Data()
                    buf.reserveCapacity(chunkBytes)
                    for try await b in bytes {
                        buf.append(b)
                        if buf.count >= chunkBytes {
                            continuation.yield(buf)
                            buf = Data()
                            buf.reserveCapacity(chunkBytes)
                        }
                    }
                    if !buf.isEmpty { continuation.yield(buf) }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}
