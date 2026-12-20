import AVFoundation
import Testing
@testable import LetItCookClient

/// Public #1207: a 48 kHz USB mic with a 44.1 kHz output device. The tap was
/// installed with the node's output format (44.1 kHz), the hardware ran at
/// 48 kHz, and installTap raised "format mismatch". Synthetic formats only:
/// no audio device, tap or permission prompt.
@Suite struct MicTapFormatTests {
    func format(_ rate: Double, _ channels: AVAudioChannelCount) throws -> AVAudioFormat {
        try #require(AVAudioFormat(standardFormatWithSampleRate: rate, channels: channels))
    }

    @Test(arguments: [20, 30, 40])
    func signedSamplesSurviveOddSplitsAndAFlush(_ milliseconds: Int) {
        var c = PCMChunker(chunkMs: milliseconds)
        let values: [Int16] = [.min, -1, 0, 1, .max]
        var expected = Data(), received = Data()
        for size in [0, 13, 127, 1024, 1, 2762, 39] {
            let samples = (0..<size).map { values[$0 % values.count] }
            for value in samples {
                expected.append(UInt8(truncatingIfNeeded: value))
                expected.append(UInt8(truncatingIfNeeded: value >> 8))
            }
            for packet in c.push(samples) {
                #expect(packet.count == c.samplesPerChunk * 2)
                received += packet
            }
        }
        if let tail = c.flush() { received += tail }
        #expect(received == expected)
        #expect(c.flush() == nil)
    }

    @Test func aReusedOutputDoesNotReplaySamplesIntoSilence() throws {
        let input = try format(48_000, 1)
        let audio = try #require(AVAudioPCMBuffer(pcmFormat: input, frameCapacity: 1024))
        let converter = try #require(PCMConverter(from: input))
        let channel = try #require(audio.floatChannelData?[0])
        audio.frameLength = 1024
        channel.update(repeating: 0.5, count: 1024)
        let first = converter.convert(audio)
        channel.update(repeating: 0, count: 1024)
        _ = converter.convert(audio)  // resampler tail
        let quiet = converter.convert(audio)
        #expect(first.contains { $0 > 10_000 })
        #expect(!quiet.isEmpty && quiet.allSatisfy { $0 == 0 })
    }

    @Test func retiredTapCannotFeedTheNextRecording() throws {
        let mic = MicStreamer()
        let fmt = try format(24_000, 1)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 1600))
        buffer.frameLength = 1600
        buffer.floatChannelData?[0].update(repeating: 0.25, count: 1600)
        var packets = 0
        mic.onChunk = { _ in packets += 1 }
        let first = mic.beginTap(try #require(PCMConverter(from: fmt)))
        mic.accept(buffer, from: first)
        #expect(packets == 1)
        #expect(mic.finishTap() != nil)
        let second = mic.beginTap(try #require(PCMConverter(from: fmt)))
        mic.accept(buffer, from: first)
        #expect(packets == 1)
        mic.accept(buffer, from: second)
        #expect(packets == 2)
        #expect(mic.finishTap() != nil)
    }

    @Test(arguments: [24_000.0, 44_100.0, 48_000.0])
    func liveStartDropsBufferedSamplesAndDelayedCallbacks(_ hz: Double) throws {
        let mic = MicStreamer(), fmt = try format(hz, 1)
        let input = try #require(AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 2400))
        let channel = try #require(input.floatChannelData?[0])
        let id = mic.beginTap(try #require(PCMConverter(from: fmt)))
        var packets = [Data]()
        mic.onChunk = { packets.append($0) }
        channel.update(repeating: 0.5, count: 2400)
        input.frameLength = 700
        mic.accept(input, from: id)
        mic.discardBufferedAudio()
        input.frameLength = 2400
        mic.accept(input, from: id, at: AVAudioTime(hostTime: 1))
        channel.update(repeating: 0, count: 2400)
        mic.accept(input, from: id, at: AVAudioTime(hostTime: mach_absolute_time()))
        if let tail = mic.finishTap() { packets.append(tail) }
        #expect(!packets.isEmpty && packets.allSatisfy { !$0.isEmpty && $0.allSatisfy { $0 == 0 } })
    }

    @Test(arguments: [0, 1, -1, 1024])
    func discontinuousHardwareSamplesReportAGap(_ jump: Int64) throws {
        let mic = MicStreamer(), fmt = try format(48_000, 1)
        let input = try #require(AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 1024))
        let id = mic.beginTap(try #require(PCMConverter(from: fmt)))
        var gaps = 0
        mic.onChunk = { if $0.isEmpty { gaps += 1 } }
        var start: Int64 = 80_000
        for length: UInt32 in [1, 511, 1024, 960] {
            input.frameLength = length
            mic.accept(input, from: id, at: AVAudioTime(sampleTime: start, atRate: 48_000))
            start += Int64(length)
        }
        #expect(gaps == 0)
        mic.accept(input, from: id, at: AVAudioTime(sampleTime: start + jump, atRate: 48_000))
        #expect(gaps == (jump == 0 ? 0 : 1))
        _ = mic.finishTap()
    }

    @Test func theTapUsesTheInputHardwareFormat() throws {
        let hardware = try format(48_000, 1)
        let node = try format(44_100, 1)  // the output device's rate
        let tap = MicStreamer.tapFormat(hardware: hardware, node: node)
        #expect(tap.sampleRate == 48_000)
        #expect(tap == hardware)
    }

    @Test func theNodeFormatIsTheFallbackWhenTheHardwareReportsNone() throws {
        let node = try format(44_100, 1)
        #expect(MicStreamer.tapFormat(hardware: AVAudioFormat(), node: node) == node)
    }

    /// The chosen format feeds the converter: 48 kHz hardware PCM still
    /// comes out as 24 kHz mono PCM16.
    @Test(arguments: [44_100.0, 48_000.0, 96_000.0])
    func theConverterTakesTheHardwareRate(_ rate: Double) throws {
        let hardware = try format(rate, 1)
        let tap = MicStreamer.tapFormat(hardware: hardware, node: try format(44_100, 1))
        let input = try #require(AVAudioPCMBuffer(pcmFormat: tap, frameCapacity: AVAudioFrameCount(rate / 10)))
        input.frameLength = input.frameCapacity
        let data = try #require(input.floatChannelData)
        for i in 0..<Int(input.frameLength) { data[0][i] = 0.25 * sin(2 * .pi * 440 * Float(i) / Float(rate)) }
        let samples = try #require(PCMConverter(from: tap)).convert(input)
        #expect(samples.count >= 960)  // at least one 40 ms packet at 24 kHz
        #expect(AudioLevel.rms(samples) > 0.1)
    }
}
