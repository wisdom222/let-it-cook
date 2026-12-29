import AVFoundation
import Foundation
import Testing
@testable import LetItCookClient

@Suite struct LiveEchoTests {
    private func signal(_ count: Int, seed: UInt32 = 13) -> [Int16] {
        var state = seed
        return (0..<count).map { _ in
            state = state &* 1664525 &+ 1013904223
            return Int16(truncatingIfNeeded: state >> 16) / 2
        }
    }

    private func play(_ output: [Int16], on echo: LiveEcho, at now: ContinuousClock.Instant) {
        output.map { Float($0) / 32768 }.withUnsafeBufferPointer { echo.played($0, at: now) }
    }

    @Test(arguments: [480, 720, 960])
    func onlyQuieterRecentPlaybackIsSilenced(_ n: Int) {
        let echo = LiveEcho(), now = ContinuousClock.now
        let other = signal(n, seed: 71), source = signal(13_000)
        play(Array(source.prefix(8_097)), on: echo, at: now)
        play(Array(source.dropFirst(8_097)), on: echo, at: now)
        for lag in [0, 7, 4_587, 9_600] {
            let part = source.dropLast(lag).suffix(n)
            let mic = part.map { $0 / -3 }
            let quiet = PCMChunker.littleEndian(mic)
            var slice = Data([5])
            slice.append(quiet)
            #expect(echo.filter(slice.dropFirst(), at: now) == Data(count: quiet.count))
            let overlap = zip(mic, other).map { $0 + $1 / 30 }
            var onset = mic
            for i in 0..<96 { onset[i] += other[i] / 18 }
            var quietOnset = part.map { $0 / 30 }
            quietOnset[n - 1] += 70  // A brief onset can disappear in the mean error.
            for keep in [overlap, onset, quietOnset, other, Array(part), part.map { $0 * 2 }] {
                let pcm = PCMChunker.littleEndian(keep)
                #expect(echo.filter(pcm, at: now) == pcm)
            }
        }
        let old = PCMChunker.littleEndian(source.prefix(n).map { $0 / 2 })
        let fresh = PCMChunker.littleEndian(source.suffix(n).map { $0 / 2 })
        for keep in [old, fresh.prefix(958), fresh.dropLast(), fresh + fresh + fresh] {
            #expect(echo.filter(keep, at: now) == keep)
        }
        let later = now + .milliseconds(401)
        #expect(echo.filter(fresh, at: later) == fresh)
        play(other, on: echo, at: later)
        #expect(echo.filter(fresh, at: later) == fresh)
    }

    @Test func aNewBufferDoesNotRenewOldPlayback() {
        let echo = LiveEcho(), now = ContinuousClock.now
        let first = signal(960), second = signal(960, seed: 71)
        let old = PCMChunker.littleEndian(first.map { $0 / 3 })
        let recent = PCMChunker.littleEndian(second.map { $0 / 3 })
        play(first, on: echo, at: now)
        play(second, on: echo, at: now + .milliseconds(300))
        #expect(echo.filter(old, at: now + .milliseconds(401)) == old)
        #expect(echo.filter(recent, at: now + .milliseconds(401)) == Data(count: recent.count))
        #expect(echo.filter(recent, at: now + .milliseconds(701)) == recent)
    }

    @Test(arguments: [480, 720, 960])
    func elapsedTimeAndBufferedAudioShareTheLagLimit(_ n: Int) {
        let echo = LiveEcho(), now = ContinuousClock.now
        let source = signal(10_560)
        play(source, on: echo, at: now)
        for lag in [9, 71, 300] {
            let mic = PCMChunker.littleEndian(source.dropLast(lag * 24).suffix(n).map { $0 / 4 })
            let expiry = now + .milliseconds(400 - lag)
            #expect(echo.filter(mic, at: expiry) == Data(count: mic.count))
            #expect(echo.filter(mic, at: expiry + .microseconds(1)) == mic)
            #expect(echo.filter(mic, at: now - .milliseconds(1)) == mic)
        }
    }

    @Test func aFortyMillisecondPacketCanEndAtTheLimitAcrossPlaybackCallbacks() {
        let echo = LiveEcho(), now = ContinuousClock.now
        let source = signal(960)
        let mic = PCMChunker.littleEndian(source.map { $0 / 3 })
        play(Array(source.prefix(480)), on: echo, at: now)
        play(Array(source.suffix(480)), on: echo, at: now + .milliseconds(20))
        #expect(echo.filter(mic, at: now + .milliseconds(420)) == Data(count: mic.count))
        #expect(echo.filter(mic, at: now + .milliseconds(421)) == mic)
        let separated = LiveEcho()
        play(Array(source.prefix(480)), on: separated, at: now)
        play(Array(source.suffix(480)), on: separated, at: now + .milliseconds(340))
        #expect(separated.filter(mic, at: now + .milliseconds(620)) == mic)
    }

    @Test @MainActor func unplayedAndFlushedBuffersNeverEnterTheReference() async throws {
        let player = VoicePlayer(), count: AVAudioFrameCount = 480
        let renderedAt = ContinuousClock.now
        player.playbackTime = { renderedAt }
        defer { player.stop() }
        try player.engine.enableManualRenderingMode(.offline, format: player.format, maximumFrameCount: count)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: player.format, frameCapacity: count))
        let source = signal(4_800)
        let first = PCMChunker.littleEndian(source.prefix(480).map { $0 / 3 })
        let last = PCMChunker.littleEndian(source.suffix(480).map { $0 / 3 })
        var captions = [String]()
        let line = AudioCaption { captions.append($0) }
        player.playLive(PCMChunker.littleEndian(source), caption: line)
        line.update("Spoken", final: true)
        #expect(player.microphone(first) == first)
        for _ in 0..<6 { try #require(try player.engine.renderOffline(count, to: buffer) == .success) }
        let deadline = ContinuousClock.now + .seconds(1)
        while captions.isEmpty && .now < deadline { try await Task.sleep(for: .milliseconds(2)) }
        #expect(captions.last == "S")
        #expect(player.microphone(first) == Data(count: first.count))
        #expect(player.microphone(last) == last)
        player.playbackTime = { renderedAt + .milliseconds(401) }
        #expect(player.microphone(first) == first)
        player.playbackTime = { renderedAt }
        player.flush()
        player.playLive(Data(count: source.count * 2), caption: line)
        try #require(try player.engine.renderOffline(count, to: buffer) == .success)
        await drainCallbacks()
        #expect(player.microphone(first) == first)
        #expect(player.microphone(last) == last)
    }
}
