import AVFoundation
import Foundation
import Testing
@testable import LetItCookClient

/// Spoken replies: the on-device voice renders real audio for a `say` line.
/// Rendered to buffers with AVSpeechSynthesizer.write, never played.
/// LET_IT_COOK_REPLY_WAV=<path> also writes the audio to a WAV there, so a
/// speech-to-text check can compare it with the reply text (README: Voice that stays on your Mac).
@Suite @MainActor struct SpokenReplyTests {
    static let reply = "I typed hello"

    // Some voices send two empty buffers before the final delegate call.
    // Keep both the delegate and the synthesizer alive through that call.
    private final class Completion: NSObject, AVSpeechSynthesizerDelegate {
        let done: CheckedContinuation<Void, Never>
        init(_ done: CheckedContinuation<Void, Never>) { self.done = done }
        func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
            done.resume()
        }
    }

    /// Renders `u` and returns (frames, sample rate, peak 0...1).
    static func render(_ u: AVSpeechUtterance, to path: String?) async -> (frames: Int, rate: Double, peak: Float) {
        let synth = AVSpeechSynthesizer()
        var completion: Completion?
        var frames = 0, rate = 0.0
        var peak: Float = 0
        var file: AVAudioFile?
        await withCheckedContinuation { done in
            completion = Completion(done)
            synth.delegate = completion
            synth.write(u) { buffer in
                guard let pcm = buffer as? AVAudioPCMBuffer, pcm.frameLength > 0 else { return }
                frames += Int(pcm.frameLength)
                rate = pcm.format.sampleRate
                if let ch = pcm.floatChannelData?[0] {
                    for i in 0..<Int(pcm.frameLength) { peak = max(peak, abs(ch[i])) }
                } else if let ch = pcm.int16ChannelData?[0] {
                    for i in 0..<Int(pcm.frameLength) { peak = max(peak, abs(Float(ch[i]) / 32768)) }
                }
                if let path {
                    if file == nil {
                        file = try? AVAudioFile(forWriting: URL(fileURLWithPath: path), settings: pcm.format.settings,
                                                commonFormat: pcm.format.commonFormat, interleaved: pcm.format.isInterleaved)
                    }
                    try? file?.write(from: pcm)
                }
            }
        }
        return withExtendedLifetime((synth, completion)) { (frames, rate, peak) }
    }

    @Test(.timeLimit(.minutes(1))) func onDeviceVoiceRendersTheReply() async throws {
        let speech = SystemSpeech()
        #expect(speech.utterance("   ") == nil)  // a blank line is never spoken
        let u = try #require(speech.utterance("  \(Self.reply)\n"))
        #expect(u.speechString == Self.reply)
        let out = ProcessInfo.processInfo.environment["LET_IT_COOK_REPLY_WAV"]
        let r = await Self.render(u, to: out)
        #expect(r.rate > 0)
        let seconds = Double(r.frames) / r.rate
        // Three words at normal speed: well under a second is silence or a
        // stub, several seconds a stuck voice.
        #expect(seconds > 0.4 && seconds < 5, "rendered \(seconds) s")
        #expect(r.peak > 0.05, "peak \(r.peak): the audio is not silent")
    }
}

@Suite @MainActor struct CaptionTests {
    final class DelayedSink: PCMSink {
        var callbacks = [() -> Void]()
        func play(_ pcm: Data, played: @escaping () -> Void) { callbacks.append(played) }
        func flush() { callbacks.removeAll() }
    }

    @Test func flushStopsRenderingAndTheNextReplyStartsClean() async throws {
        let player = VoicePlayer()
        defer { player.stop() }
        let format = player.format
        let count: AVAudioFrameCount = 960
        try player.engine.enableManualRenderingMode(.offline, format: format, maximumFrameCount: count)
        try #require(player.engine.isInManualRenderingMode && player.engine.manualRenderingMode == .offline)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: count))
        for seed in [131, 707, 321] {
            let samples = (0..<Int(count)).map { Int16(truncatingIfNeeded: $0 * seed) }
            var packet = Data([1])
            packet.append(PCMChunker.littleEndian(samples))
            packet.append(0)  // an unaligned slice and a trailing half sample
            player.play(packet.dropFirst())
            let status = try player.engine.renderOffline(count, to: buffer)
            try #require(status == .success && buffer.frameLength == count)
            let channel = try #require(buffer.floatChannelData?[0])
            #expect(samples.indices.allSatisfy { channel[$0] == Float(samples[$0]) / 32768 })
            player.play(Data(count: Int(count) * 2))  // must not survive interruption
            player.flush()
            try #require(!player.engine.isRunning)
        }
        // A completed line also releases the graph without an explicit stop.
        player.play(Data(count: Int(count) * 2))
        for _ in 0..<3 { _ = try player.engine.renderOffline(count, to: buffer) }
        let deadline = ContinuousClock.now + .seconds(3)
        while player.engine.isRunning && .now < deadline { try await Task.sleep(for: .milliseconds(20)) }
        #expect(!player.engine.isRunning)
    }

    @Test func speechRangesKeepGraphemesIntact() {
        let s = "你👩🏽‍💻e\u{301}。"
        #expect(SystemSpeech.prefix(s, through: NSRange(location: 1, length: 1)) == "你👩🏽‍💻")
        #expect(SystemSpeech.prefix(s, through: NSRange(location: 0, length: s.utf16.count - 2)) == "你👩🏽‍💻é")
        #expect(SystemSpeech.prefix(s, through: NSRange(location: NSNotFound, length: 3)) == nil)
    }

    @Test func waitsForPlaybackAndDrainsTheLastWords() async {
        let sink = DelayedSink()
        var captions = [String]()
        let line = AudioCaption { captions.append($0) }
        let text = "打开屏幕左侧的文件。"
        line.update(text, final: false)
        line.play(Data(count: 12_000), on: sink)
        line.play(Data(count: 12_000), on: sink)
        line.update(text, final: true)
        #expect(captions.isEmpty)
        sink.callbacks.removeFirst()()
        await Task.yield()
        #expect(captions == ["打"])
        sink.callbacks.removeFirst()()
        await Task.yield()
        #expect(captions == ["打", text])
    }

    @Test func aCorrectionRecomputesTheSpokenPrefixWithoutBreakingCharacters() async {
        let sink = DelayedSink()
        var captions = [String]()
        let line = AudioCaption { captions.append($0) }
        line.update("abcde", final: false)
        for _ in 0..<3 { line.play(Data(count: 12_000), on: sink) }
        sink.callbacks.removeFirst()()
        await drainCallbacks()
        #expect(captions == ["abcd"])
        let corrected = "👩🏽‍💻e\u{301}点击菜单"
        line.update(corrected, final: false)
        #expect(captions.last == "👩🏽‍💻é")
        sink.callbacks.removeFirst()()
        await drainCallbacks()
        #expect(captions.last == "👩🏽‍💻é点")
        line.update(corrected, final: true)
        #expect(captions.count == 3)
        sink.callbacks.removeFirst()()
        await drainCallbacks()
        #expect(captions == ["abcd", "👩🏽‍💻é", "👩🏽‍💻é点", corrected])
    }

    @Test func textOnlyDoesNotWaitForAudioAndEscClears() {
        let overlay = OverlayController()
        let session = verifiedSession(config: SessionConfig(), overlay: overlay)
        session.say("你好")
        #expect(overlay.model.bubble?.shown(at: BuddyModel.now) == "你好")
        session.escapePressed()
        #expect(overlay.model.bubble == nil)
        session.say("刚才的回答")
        session.sendText("下一条")
        #expect(overlay.model.bubble == nil)
    }
}
