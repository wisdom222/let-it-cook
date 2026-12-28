import Accelerate
import Foundation

/// A short reference to the Live reply already played on this Mac. Main queue only.
final class LiveEcho {
    private var output = [Float]()
    private var last: ContinuousClock.Instant?

    func played(_ samples: UnsafeBufferPointer<Float>, at now: ContinuousClock.Instant = .now) {
        if let last, now - last > .milliseconds(400) { output.removeAll(keepingCapacity: true) }
        last = now
        let limit = 10_560  // 40 ms of speech plus 400 ms of lag at 24 kHz
        output.append(contentsOf: samples.suffix(limit))
        output.removeFirst(max(0, output.count - limit))
    }

    func filter(_ pcm: Data, at now: ContinuousClock.Instant = .now) -> Data {
        let n = pcm.count / 2
        guard let last, now - last <= .milliseconds(400), (480...960).contains(n),
              pcm.count == 2 * n, n <= output.count else { return pcm }
        let mic = pcm.withUnsafeBytes { bytes in
            (0..<n).map { Float(bytes.loadUnaligned(fromByteOffset: $0 * 2, as: Int16.self)) / 32768 }
        }
        let power = vDSP.sumOfSquares(mic)
        guard power > Float(n) * 2.5e-7 else { return pcm }

        // Seek with a short, distinct peak. Verify only one alignment on the whole packet.
        let width = 96
        let start = max(0, min(n - width, Int(vDSP.indexOfMaximumMagnitude(mic).0) - width / 2))
        let peak = mic[start..<(start + width)]
        let search = output[start..<(output.count - n + start + width)]
        let energy = vDSP.slidingWindowSum(vDSP.square(search), usingWindowLength: width)
        var dots = [Float](repeating: 0, count: energy.count)
        vDSP.correlate(search, withKernel: peak, result: &dots)
        let minimum = vDSP.sumOfSquares(peak)
        var best = minimum * 0.98, offset: Int?
        for i in dots.indices where energy[i] > minimum && dots[i] * dots[i] > best * energy[i] {
            best = dots[i] * dots[i] / energy[i]
            offset = i
        }
        guard let i = offset else { return pcm }
        let part = output[i..<(i + n)]
        let gain = vDSP.dot(part, mic) / vDSP.sumOfSquares(part)
        guard abs(gain) < 0.99 else { return pcm }
        // Preserve quiet speech, including a short onset under a much louder reply.
        let rest = vDSP.subtract(multiplication: (part, gain), mic)
        let error = vDSP.maximumMagnitude(rest)
        // Every sample must be within 5% of the microphone RMS and 0.4% of full scale.
        guard error < 0.004, error * error * Float(n) <= 0.0025 * power else { return pcm }
        return Data(count: pcm.count)
    }
}
