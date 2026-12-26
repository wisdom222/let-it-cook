import AudioToolbox
import AVFoundation
import Combine
import Foundation

/// Converts any PCM buffer to 24 kHz mono 16-bit little-endian samples.
public final class PCMConverter {
    public static let outputFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 24_000, channels: 1, interleaved: true)!
    let converter: AVAudioConverter
    private var output: AVAudioPCMBuffer?

    public init?(from input: AVAudioFormat) {
        guard let c = AVAudioConverter(from: input, to: Self.outputFormat) else { return nil }
        // A discrete microphone layout has no speaker positions for a mono
        // downmix. Core Audio may return full buffers of zeros in that case.
        // Take the first input channel, leaving standard layouts unchanged.
        if input.channelCount > 1,
           input.channelLayout?.layoutTag == (kAudioChannelLayoutTag_DiscreteInOrder | input.channelCount) {
            c.channelMap = [0]
        }
        converter = c
    }

    public func convert(_ buffer: AVAudioPCMBuffer) -> [Int16] {
        resample(buffer) ?? []
    }

    /// A short buffer can prime the resampler without producing samples. Only nil signals lost audio.
    fileprivate func resample(_ buffer: AVAudioPCMBuffer) -> [Int16]? {
        guard buffer.format == converter.inputFormat else { return nil }
        let ratio = Self.outputFormat.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio + 32)
        if output?.frameCapacity != capacity {
            output = AVAudioPCMBuffer(pcmFormat: Self.outputFormat, frameCapacity: capacity)
        }
        guard let out = output else { return nil }
        out.frameLength = 0
        var fed = false
        var err: NSError?
        let result = converter.convert(to: out, error: &err) { _, status in
            if fed {
                status.pointee = .noDataNow
                return nil
            }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        guard result != .error, err == nil, let p = out.int16ChannelData else { return nil }
        return Array(UnsafeBufferPointer(start: p[0], count: Int(out.frameLength)))
    }
}

/// Collects samples and emits fixed-size chunks (default 40 ms at 24 kHz).
public struct PCMChunker {
    public let samplesPerChunk: Int
    var pending: [Int16] = []

    public init(chunkMs: Int = 40, sampleRate: Int = 24_000) {
        precondition((20...40).contains(chunkMs), "chunks are 20-40 ms")
        samplesPerChunk = sampleRate * chunkMs / 1000
        precondition(samplesPerChunk > 0)
    }

    /// Little-endian PCM16 chunks ready to send.
    public mutating func push(_ samples: [Int16]) -> [Data] {
        pending += samples
        let end = pending.count - pending.count % samplesPerChunk
        guard end > 0 else { return [] }
        defer { pending.removeFirst(end) }
        // All supported Macs store Int16 in the wire byte order. Copy each
        // packet once and compact the remaining samples only once per tap.
        return stride(from: 0, to: end, by: samplesPerChunk).map { i in
            pending[i..<(i + samplesPerChunk)].withUnsafeBytes { Data($0) }
        }
    }

    public mutating func flush() -> Data? {
        guard !pending.isEmpty else { return nil }
        defer { pending.removeAll() }
        return Self.littleEndian(pending)
    }

    public static func littleEndian(_ samples: [Int16]) -> Data {
        samples.withUnsafeBytes { Data($0) }
    }
}

/// RMS level in 0...1 (dBFS -50...0 mapped linearly), drives the listening rings.
public enum AudioLevel {
    public static func rms(_ s: [Int16]) -> Double {
        guard !s.isEmpty else { return 0 }
        var sum = 0.0
        for v in s { let f = Double(v) / 32768; sum += f * f }
        return (sum / Double(s.count)).squareRoot()
    }

    public static func level(_ s: [Int16]) -> Double { level(rms: rms(s)) }

    static func level(rms r: Double) -> Double {
        guard r > 0 else { return 0 }
        let db = 20 * log10(r)
        return min(1, max(0, (db + 50) / 50))
    }
}

/// Request access without opening an audio stream.
@MainActor
public final class MicrophonePermission: ObservableObject {
    @Published public private(set) var status: AVAuthorizationStatus
    @Published public private(set) var requesting = false
    private let readStatus: () -> AVAuthorizationStatus
    private let request: () async -> Bool

    public convenience init() {
        self.init(readStatus: { MicStreamer.permission },
                  request: { await AVCaptureDevice.requestAccess(for: .audio) })
    }

    init(readStatus: @escaping () -> AVAuthorizationStatus, request: @escaping () async -> Bool) {
        self.readStatus = readStatus
        self.request = request
        status = readStatus()
    }

    public func refresh() {
        let current = readStatus()
        if current != status { status = current }
    }

    public func resolve(openSettings: () -> Void) async {
        guard !requesting else { return }
        refresh()
        guard status == .notDetermined else {
            openSettings()
            return
        }
        requesting = true
        defer { requesting = false }
        _ = await request()
        refresh()
    }
}

public protocol MicrophoneStreaming: AnyObject {
    /// PCM16, or an empty packet when part of the recording was lost.
    var onChunk: ((Data) -> Void)? { get set }
    var onLevel: ((Double) -> Void)? { get set }
    var deviceID: UInt32? { get set }
    func start() throws
    func discardBufferedAudio()
    func stop()
}

/// Microphone -> 24 kHz mono PCM16 chunks. Starting it opens the mic (and may
/// prompt for permission); nothing starts it until the user holds the talk key.
public final class MicStreamer: MicrophoneStreaming {
    let engine = AVAudioEngine()
    private let tapLock = NSLock()
    private var tapID: UUID?
    private var nextSample: AVAudioFramePosition?
    private var liveStart: UInt64 = 0
    var converter: PCMConverter?
    var chunker = PCMChunker()
    public var onChunk: ((Data) -> Void)?
    public var onLevel: ((Double) -> Void)?
    public private(set) var running = false
    /// Core Audio device to open; nil = the system default input.
    public var deviceID: UInt32?

    public init() {}

    public static var permission: AVAuthorizationStatus { AVCaptureDevice.authorizationStatus(for: .audio) }

    public enum AccessError: String, Error {
        case pending = "Allow the microphone, then try again"
        case denied = "Microphone access is off"
        case restricted = "Microphone access is restricted"
    }

    static func checkAccess(_ state: AVAuthorizationStatus, request: () -> Void) throws {
        switch state {
        case .authorized: return
        case .notDetermined:
            request()
            throw AccessError.pending
        case .denied: throw AccessError.denied
        default: throw AccessError.restricted
        }
    }

    public func start() throws {
        guard !running else { return }
        // A permission dialog may outlive the key press. Never open a tap from its callback.
        try Self.checkAccess(Self.permission) { AVCaptureDevice.requestAccess(for: .audio) { _ in } }
        let input = engine.inputNode
        if var id = deviceID, let unit = input.audioUnit {
            // A device that vanished since Settings listed it: keep the default.
            _ = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                                     &id, UInt32(MemoryLayout<UInt32>.size))
        }
        let fmt = Self.tapFormat(hardware: input.inputFormat(forBus: 0), node: input.outputFormat(forBus: 0))
        guard Self.usable(fmt), let converter = PCMConverter(from: fmt) else { throw CocoaError(.featureUnsupported) }
        let id = beginTap(converter)
        input.installTap(onBus: 0, bufferSize: 1024, format: fmt) { [weak self] buf, time in
            self?.accept(buf, from: id, at: time)
        }
        do {
            try engine.start()
        } catch {
            // Left in place, this tap makes the next start install a second
            // one on bus 0, and AVAudioEngine raises an uncaught exception.
            input.removeTap(onBus: 0)
            _ = finishTap()
            throw error
        }
        running = true
    }

    private static func usable(_ format: AVAudioFormat) -> Bool {
        format.sampleRate.isFinite && format.sampleRate > 0 && format.channelCount > 0
    }

    // The output node may still have the speakers’ rate after a USB mic change.
    static func tapFormat(hardware: AVAudioFormat, node: AVAudioFormat) -> AVAudioFormat {
        usable(hardware) ? hardware : node
    }

    public func stop() {
        guard running else { return }
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        running = false
        if let tail = finishTap() { onChunk?(tail) }
    }

    // A callback can arrive after removeTap. Keep each converter, buffer
    // and final partial packet confined to the tap that produced them.
    func beginTap(_ converter: PCMConverter) -> UUID {
        tapLock.withLock {
            let id = UUID()
            tapID = id
            liveStart = 0
            nextSample = nil
            self.converter = converter
            chunker = PCMChunker()
            return id
        }
    }

    /// Live's acknowledgement is a new audio boundary, including partial packets.
    public func discardBufferedAudio() {
        tapLock.withLock {
            liveStart = mach_absolute_time()
            nextSample = nil
            converter?.converter.reset()
            chunker = PCMChunker()
        }
    }

    func accept(_ buffer: AVAudioPCMBuffer, from id: UUID, at time: AVAudioTime? = nil) {
        tapLock.withLock {
            guard tapID == id else { return }
            if let time, time.isHostTimeValid, time.hostTime < liveStart { return }
            if let time, time.isSampleTimeValid, time.sampleRate == buffer.format.sampleRate {
                let expected = nextSample
                nextSample = time.sampleTime &+ Int64(buffer.frameLength)
                if let expected, time.sampleTime != expected { onChunk?(Data()); return }
            } else { nextSample = nil }
            handle(buffer)
        }
    }

    func finishTap() -> Data? {
        tapLock.withLock {
            tapID = nil
            converter = nil
            return chunker.flush()
        }
    }

    /// Public so tests can feed generated buffers without a microphone.
    public func handle(_ buf: AVAudioPCMBuffer) {
        if converter == nil { converter = PCMConverter(from: buf.format) }
        guard let samples = converter?.resample(buf) else { onChunk?(Data()); return }
        guard !samples.isEmpty else { return }
        onLevel?(AudioLevel.level(samples))
        for c in chunker.push(samples) { onChunk?(c) }
    }
}
