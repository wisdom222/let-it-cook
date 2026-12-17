import AVFoundation
import Speech

/// Optional push-to-talk recovery. Authorization belongs to the Settings switch.
public enum MacSpeech {
    public static func authorize() async -> Bool {
        guard Bundle.main.object(forInfoDictionaryKey: "NSSpeechRecognitionUsageDescription") != nil else { return false }
        switch SFSpeechRecognizer.authorizationStatus() {
        case .authorized: return true
        case .notDetermined:
            return await withCheckedContinuation { result in
                SFSpeechRecognizer.requestAuthorization { result.resume(returning: $0 == .authorized) }
            }
        default: return false
        }
    }

    static let limit = 25 * 24_000 * 2

    static func request(_ pcm: Data) -> SFSpeechAudioBufferRecognitionRequest? {
        guard !pcm.isEmpty, pcm.count <= limit, pcm.count.isMultiple(of: 2),
              let format = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 24_000, channels: 1, interleaved: false),
              let audio = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(pcm.count / 2)),
              let samples = audio.int16ChannelData?[0] else { return nil }
        audio.frameLength = audio.frameCapacity
        pcm.copyBytes(to: UnsafeMutableRawBufferPointer(start: samples, count: pcm.count))
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true
        request.shouldReportPartialResults = false
        request.append(audio)
        request.endAudio()
        return request
    }

    public static func recognize(_ pcm: Data, language: String) async -> String? {
        let locale = language.isEmpty ? Locale.current : Locale(identifier: language)
        guard !Task.isCancelled, SFSpeechRecognizer.authorizationStatus() == .authorized,
              let speech = SFSpeechRecognizer(locale: locale), speech.supportsOnDeviceRecognition,
              speech.locale.language.languageCode == locale.language.languageCode,
              let request = request(pcm) else { return nil }
        let (results, output) = AsyncStream<String>.makeStream()
        let task = speech.recognitionTask(with: request) { result, error in
            if error == nil, let result, result.isFinal {
                output.yield(result.bestTranscription.formattedString)
                output.finish()
            } else if error != nil { output.finish() }
        }
        defer { task.cancel() }
        for await text in results { return text }
        return nil
    }
}
