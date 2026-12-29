import Foundation
import LetItCookClient
import LetItCookCore

/// One open tap. Callback order is preserved even when release on main
/// races a packet. Only the active take can drain into the session.
final class MicrophoneTake {
    private let lock = NSLock()
    private var packets = [Data]()
    private var level = 0.0
    private var last: TimeInterval
    private var bytes = 0
    private var gap = false
    var warned = false  // main only
    var shortcut: Shortcut?  // main only, nil for the button and Live
    static let warning: TimeInterval = 2
    static let timeout: TimeInterval = 12

    init(now: TimeInterval) { last = now }

    func meter(_ value: Double) { lock.withLock { level = value } }

    /// A quiet microphone still supplies PCM. Wake main once per batch.
    func receive(_ data: Data, at now: TimeInterval) -> Bool {
        lock.withLock {
            guard !data.isEmpty, data.count.isMultiple(of: 2) else {
                defer { gap = true }
                return !gap && packets.isEmpty
            }
            if now - last >= Self.warning { gap = true }
            guard now - last < Self.timeout else { return false }
            last = now
            // Bound the queue to two seconds of 40 ms packets.
            guard packets.count < 50 else { gap = true; return false }
            bytes += data.count
            packets.append(data)
            return packets.count == 1
        }
    }

    func drain(at now: TimeInterval, startingLive: Bool = false) -> (packets: [Data], level: Double, bytes: Int?) {
        lock.withLock {
            if startingLive { gap = false; bytes = 0 }  // discard pre-acknowledgement audio
            defer { packets = [] }
            return (packets, level, gap || now - last >= Self.warning ? nil : bytes)
        }
    }

    func age(at now: TimeInterval) -> TimeInterval { lock.withLock { now - last } }
}

extension AppState {
    static let noAudioWarning = "No microphone audio"
    static let liveMicStopped = "Microphone stopped. Live is off."
    static let talkMicStopped = "Audio cut out. Please repeat."

    func openMicrophone() -> Bool {
        guard desktop?.check() != false else { return false }
        let clock = audioClock, take = MicrophoneTake(now: audioClock())
        audioTake = take
        mic.deviceID = chosenMicrophone
        mic.onLevel = { [weak take] in take?.meter($0) }
        mic.onChunk = { [weak self, weak take] data in
            guard let take, take.receive(data, at: clock()) else { return }
            // Never send from the tap thread. Release drains the final batch synchronously.
            DispatchQueue.main.async { [weak self, weak take] in
                guard let self, let take, self.audioTake === take else { return }
                self.deliver(take)
            }
        }
        do {
            try mic.start()
        } catch {
            closeMicrophone()
            session?.stopSpeaking()
            if overlay.model.confirm == nil {
                let issue = error as? MicStreamer.AccessError
                overlay.model.showError(issue?.rawValue ?? "Microphone unavailable")
                if issue == .denied {
                    showProblem("In System Settings → Privacy & Security → Microphone, turn on Let it Cook. You can also type your request.")
                } else if issue == .restricted {
                    showProblem("This Mac restricts microphone access. Type your request or check Screen Time and device management settings.")
                }
            }
            return false
        }
        let timer = Timer(timeInterval: 0.25, repeats: true) { [weak self] timer in
            guard let self else { timer.invalidate(); return }
            self.checkMicrophoneAudio()
        }
        audioTimer = timer
        RunLoop.main.add(timer, forMode: .common)
        if overlay.model.confirm == nil { overlay.model.set(state: .listening) }
        return true
    }

    @discardableResult
    private func deliver(_ take: MicrophoneTake) -> Int? {
        let batch = take.drain(at: audioClock())
        if !batch.packets.isEmpty {
            overlay.model.setMicLevel(batch.level)
            if take.warned { checkMicrophoneAudio() }
        }
        guard let session, status == .connected, listening || (live && session.live != nil) else { return nil }
        guard let bytes = batch.bytes else {
            if live { stopBrokenLiveAudio() }
            return nil
        }
        for data in batch.packets {
            audioSeq &+= 1
            session.sendAudio(data, seq: audioSeq)
        }
        return bytes
    }

    /// A cancelled take drops its tail and any callbacks waiting for main.
    @discardableResult
    func closeMicrophone(submit: Bool = false) -> Int? {
        audioTimer?.invalidate()
        audioTimer = nil
        guard let take = audioTake else { return nil }
        audioTake = nil
        mic.stop()
        mic.onLevel = nil
        mic.onChunk = nil
        defer { overlay.model.setMicLevel(0) }
        return submit ? deliver(take) : nil
    }

    private func stopBrokenLiveAudio() {
        endLive(notify: true)
        if overlay.model.confirm == nil { overlay.model.showError(Self.liveMicStopped) }
    }

    func checkMicrophoneAudio() {
        guard let take = audioTake, desktop?.check() != false else { return }
        let age = take.age(at: audioClock())
        let model = overlay.model
        if age >= MicrophoneTake.timeout || (live && session?.live != nil && age >= MicrophoneTake.warning) {
            if live { stopBrokenLiveAudio() } else { stopListening() }
            return
        }
        let warning = model.state == .error && model.labelText == Self.noAudioWarning
        guard model.state == .listening || model.state == .idle || warning else { return }
        if age >= MicrophoneTake.warning {
            take.warned = true
            if !warning { model.showError(Self.noAudioWarning) }
        } else if take.warned {
            take.warned = false
            model.set(state: .listening)
        }
    }
}
