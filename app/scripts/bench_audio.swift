import Foundation
import AVFoundation

@main struct MicrophoneBenchmark {
    @inline(never) static func run(_ samples: [Int16], ticks: Int) -> Int {
        var chunks = PCMChunker()
        var sum = 0
        for i in 0..<ticks {
            for part in chunks.push(samples) {
                sum += part.count + Int(part[(i * 11) % part.count])
            }
        }
        return sum + (chunks.flush()?.count ?? 0)
    }

    static func measure(_ title: String, _ run: () -> Int) {
        var times = [Double]()
        let expected = run()
        for _ in 0..<25 {
            let t = DispatchTime.now().uptimeNanoseconds
            precondition(run() == expected)
            times.append(Double(DispatchTime.now().uptimeNanoseconds - t) / 1e6)
        }
        times.sort()
        print(title, "checksum", expected, "p50 ms", times[12], "p95", times[23])
    }

    static func main() {
        let sample = (0..<512).map { Int16(truncatingIfNeeded: $0 * 7127) }
        measure("1280 x 512 mono") { run(sample, ticks: 1280) }
        let fmt = AVAudioFormat(standardFormatWithSampleRate: 48000, channels: 2)!
        let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 1024)!
        buf.frameLength = 1024
        for ch in 0..<2 { for i in 0..<1024 { buf.floatChannelData![ch][i] = Float(sample[i % 512]) / 32768 } }
        measure("1280 x 1024 stereo, convert and meter") {
            var total = 0
            let mic = MicStreamer()
            mic.onChunk = { total += $0.count + Int($0[0]) }
            mic.onLevel = { total += Int($0 * 1000) }
            for _ in 0..<1280 { mic.handle(buf) }
            return total
        }
    }
}
