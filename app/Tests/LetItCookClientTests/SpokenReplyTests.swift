import AVFoundation
import Foundation
import Testing
import LetItCookCore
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
        var level: Double?
        player.onLevel = { level = $0 }
        for seed in [131, 707, 321] {
            let samples = (0..<Int(count)).map { Int16(truncatingIfNeeded: $0 * seed) }
            var packet = Data([1])
            packet.append(PCMChunker.littleEndian(samples))
            packet.append(0)  // an unaligned slice and a trailing half sample
            player.play(packet.dropFirst())
            #expect(level == AudioLevel.level(samples))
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

    @Test func aDeviceStopDropsQueuedAudioBeforeTheNextPacket() throws {
        let player = VoicePlayer(), count: AVAudioFrameCount = 960
        defer { player.stop() }
        let format = player.format
        try player.engine.enableManualRenderingMode(.offline, format: format, maximumFrameCount: count)
        try #require(player.engine.isInManualRenderingMode)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: count))
        for n in 1...4 {
            player.play(Data(count: Int(count) * 4))
            player.engine.stop()  // Core Audio stopped without a user flush
            let samples = (0..<Int(count)).map { Int16(truncatingIfNeeded: ($0 + 1) * n) }
            player.play(PCMChunker.littleEndian(samples))
            try #require(try player.engine.renderOffline(count, to: buffer) == .success)
            let channel = try #require(buffer.floatChannelData?[0])
            #expect(samples.indices.allSatisfy { channel[$0] == Float(samples[$0]) / 32768 })
        }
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

    private func liveSession(speak: Bool) -> ClientSession {
        var cfg = SessionConfig()
        cfg.ownerToken = "fixture"
        cfg.speakLive = speak
        let s = verifiedSession(config: cfg, overlay: OverlayController())
        s.handle(Envelope(type: EventType.liveState, ts: 0, data: ["on": true]))
        return s
    }

    private func fragment(_ s: ClientSession, _ text: String, _ offset: Int, final: Bool = false) {
        s.handle(Envelope(type: EventType.liveTranscript, ts: 0, data: [
            "role": "agent", "text": .string(text), "offset": .number(Double(offset)), "final": .bool(final)
        ]))
    }

    @Test(arguments: [false, true])
    func longLiveRepliesKeepTheirBeginningAndRestartAfterInterruptions(_ spoken: Bool) {
        let s = liveSession(speak: spoken)
        #expect(s.capabilities.contains("live.delta"))
        var finals = [String]()
        s.events.liveTranscript = { if $0.final == true { finals.append($0.text) } }
        for _ in 0..<2 {
            fragment(s, "drop this", 0)
            s.handle(Envelope(type: EventType.liveActivity, ts: 0, data: ["who": "agent", "active": false, "interrupted": true]))
            var expected = ""
            for part in ["开头 ", "👨", "🏽", "\u{200d}", "💻", " e", "\u{301}", String(repeating: "Text 回答 ", count: 130), "end"] {
                fragment(s, part, expected.utf8.count)
                expected += part
            }
            fragment(s, "", expected.utf8.count, final: true)
            #expect(finals.removeFirst().utf8.elementsEqual(expected.utf8))
            #expect(s.overlay?.model.bubble?.shown(at: BuddyModel.now).hasSuffix("end") == true)
        }
    }

    @Test(arguments: [false, true])
    func aLiveConfirmationClearsThePreviousReplyAndIgnoresLateCaptions(_ spoken: Bool) {
        let s = liveSession(speak: spoken)
        defer { s.close() }
        var finals = [String]()
        s.events.liveTranscript = { if $0.final == true { finals.append($0.text) } }
        fragment(s, "old", 0)
        s.confirm(ConfirmRequest(confirmID: "one", cmdID: "cmd", summary: "Press Tab", countdown: 10))
        #expect(s.overlay?.model.confirm?.id == "one")
        #expect(s.overlay?.model.bubble == nil)
        fragment(s, "tail", 3)
        fragment(s, "", 7, final: true)
        #expect(s.overlay?.model.bubble == nil)
        s.overlay?.model.answerConfirm(false)
        fragment(s, "new", 0)
        fragment(s, "", 3, final: true)
        #expect(finals == ["new"])
    }

    @Test(arguments: [false, true])
    func aVerifiedFinalRepairsTheReplyWithoutAppendingOrReplayingIt(_ spoken: Bool) {
        let s = liveSession(speak: spoken)
        defer { s.close() }
        #expect(s.capabilities.contains("live.final"))
        var finals = [String]()
        s.events.liveTranscript = { if $0.final == true && $0.offset == 0 { finals.append($0.text) } }
        for (draft, answer) in [
            ("要点这里", "不要点这里"),
            ("👩🏾‍💻 Click", "👩🏾‍💻 Check"),
            ("", "Only the final arrived"),
            (String(repeating: "a", count: 65536), String(repeating: "界", count: 21845))
        ] {
            if !draft.isEmpty { fragment(s, draft, 0) }
            fragment(s, answer, draft.utf8.count, final: true)
            #expect(finals == [answer])
            finals.removeAll()
        }
        fragment(s, "你", 0)
        fragment(s, "wrong offset", 1, final: true)
        fragment(s, "turn", 0)
        s.escapePressed()
        fragment(s, "late", 4, final: true)
        fragment(s, String(repeating: "a", count: 65537), 0, final: true)
        #expect(finals.isEmpty)
        fragment(s, "ok", 0)
        fragment(s, "", 2, final: true)
        #expect(finals == ["ok"])
    }

    @Test func missingRepeatedOrOversizedFragmentsCannotCompleteALiveReply() {
        let s = liveSession(speak: false)
        var finals = [String]()
        s.events.liveTranscript = { if $0.final == true { finals.append($0.text) } }
        for offset in [-1, 0, 2, 4, 65537] {
            fragment(s, "你", 0)
            fragment(s, "goodbye", offset)
            fragment(s, "", 3, final: true)
        }
        fragment(s, String(repeating: "界", count: 22000), 0)
        fragment(s, "", 66000, final: true)
        fragment(s, "OK", 0)
        fragment(s, "", 2, final: true)
        #expect(finals == ["OK"])
    }

    @Test func escapeDiscardsTheRestOfTheCurrentLiveReplyOnly() {
        let s = liveSession(speak: false)
        var finals = [String]()
        s.events.liveTranscript = { if $0.final == true { finals.append($0.text) } }
        fragment(s, "A", 0)
        s.escapePressed()
        fragment(s, "B", 1)
        fragment(s, "", 2, final: true)
        #expect(s.overlay?.model.bubble == nil)
        fragment(s, "fresh", 0)
        fragment(s, "", 5, final: true)
        s.escapePressed()  // The turn already finished. No VAD marker is required to start another one.
        fragment(s, "next", 0)
        fragment(s, "", 4, final: true)
        #expect(finals == ["fresh", "next"])
    }

    @Test func lateScalarsNeverShowPartOfASpokenGrapheme() async {
        let sink = DelayedSink()
        var frames = [String]()
        let line = AudioCaption { frames.append($0) }
        line.play(Data(count: 96000), on: sink)
        sink.callbacks.removeFirst()()
        await drainCallbacks()
        let answer = "你👨🏽‍💻e\u{301}🇫🇷。"
        var text = ""
        for scalar in answer.unicodeScalars {
            text.unicodeScalars.append(scalar)
            line.update(text, final: false, extending: true)
        }
        line.update(text, final: true, extending: true)
        #expect(frames == (1...answer.count).map { String(answer.prefix($0)) })
    }

    @Test func silentBurstsCoalesceAndNeverOutliveTheTurn() async throws {
        let s = liveSession(speak: false)
        var shown: String? { s.overlay?.model.bubble?.shown(at: BuddyModel.now) }
        fragment(s, "start", 0)
        #expect(shown == "start")
        for i in 5..<105 { fragment(s, "a", i) }
        #expect(shown == "start")
        try await Task.sleep(for: .milliseconds(110))
        #expect(shown?.hasSuffix("aaa") == true)
        fragment(s, "END", 105)
        fragment(s, "", 108, final: true)
        #expect(shown?.hasSuffix("END") == true)
        fragment(s, "1", 0)
        fragment(s, "2", 1)
        s.escapePressed()
        try await Task.sleep(for: .milliseconds(110))
        #expect(shown == nil)
    }

    @Test func voiceSettingChangesDoNotDropOrRestartTheCurrentText() {
        for initial in [false, true] {
            let s = liveSession(speak: initial)
            var last = ""
            s.events.liveTranscript = { if $0.final == true { last = $0.text } }
            fragment(s, "你好", 0)
            s.speakLive = !initial
            #expect(s.overlay?.model.bubble?.shown(at: BuddyModel.now) == "你好")
            fragment(s, "世界", 6)
            s.speakLive = initial
            fragment(s, "", 12, final: true)
            #expect(last == "你好世界")
            #expect(s.overlay?.model.bubble?.shown(at: BuddyModel.now) == last)
        }
    }

    @Test func textRequestsDiscardOldFragmentsAndSnapshotsCannotCompleteADelta() {
        let s = liveSession(speak: false)
        var finals = [String]()
        s.events.liveTranscript = { if $0.final == true { finals.append($0.text) } }
        fragment(s, "old", 0)
        s.sendText("next")
        fragment(s, " reply", 3)
        fragment(s, "", 9, final: true)
        #expect(s.overlay?.model.bubble == nil)
        let legacy = Envelope(type: EventType.liveTranscript, ts: 0, data: [
            "role": "agent", "text": "tail", "final": true
        ])
        fragment(s, "partial", 0)
        s.handle(legacy)
        #expect(finals.isEmpty)
        s.handle(legacy)  // an older service can still show standalone snapshots
        #expect(finals == ["tail"])
        fragment(s, String(repeating: "🎧", count: 16384), 0)
        fragment(s, "", 65536, final: true)
        #expect(finals.last?.utf8.count == 65536)
    }
}
