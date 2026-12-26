import Foundation
import LetItCookCore
import Testing
@testable import LetItCookApp

/// The installer onboarding and Settings share, driven by a fake
/// `speech-model` tool that prints fixed lines. No brain, no model, no download.
@MainActor
@Suite(.serialized) struct SpeechModelsTests {
    let dir: URL

    init() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("ffspeech-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    }

    /// A tool that answers `speech-model status|install <id>` with `script`.
    func models(_ script: String) throws -> SpeechModels {
        let tool = dir.appendingPathComponent("tool").path
        try ("#!/bin/sh\n" + script + "\n").write(toFile: tool, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: tool)
        let m = SpeechModels()
        m.tool = { (tool, $0) }
        return m
    }

    func wait(_ m: SpeechModels, until done: @escaping () -> Bool) async {
        for _ in 0..<500 where !done() { try? await Task.sleep(nanoseconds: 20_000_000) }
    }

    @Test func installReportsProgressAndHandsBackTheReadyModel() async throws {
        let m = try models("""
        case "$2" in
          status) echo "parakeet:v3 missing"; echo "whisper:small ready";;
          install) echo "progress 0.5"; sleep 0.2; echo "progress 1"; echo ready;;
        esac
        """)
        m.refresh()
        await wait(m) { m.state("whisper:small") == .ready }
        #expect(m.state("parakeet:v3") == .missing)
        var picked: String?
        // The status run may still be finishing: one tool at a time, so retry until it is accepted.
        for _ in 0..<250 where m.working == nil && picked == nil {
            m.install("parakeet:v3") { picked = "parakeet:v3" }
            if m.working == nil { try? await Task.sleep(nanoseconds: 20_000_000) }
        }
        #expect(m.working == "parakeet:v3" || picked == "parakeet:v3")
        await wait(m) { picked != nil }
        #expect(picked == "parakeet:v3")
        #expect(m.state("parakeet:v3") == .ready)
        #expect(m.working == nil)
    }

    @Test func aRejectedHashIsShownAndNothingIsSelected() async throws {
        let m = try models(#"echo "progress 0.9"; echo "error The downloaded file vocab.txt is not the expected one. Try again."; exit 1"#)
        var picked = false
        m.install("whisper:small") { picked = true }
        await wait(m) { m.working == nil }
        #expect(!picked)
        #expect(m.state("whisper:small") == .failed("The downloaded file vocab.txt is not the expected one. Try again."))
    }

    @Test func aSplitUnicodeErrorIsKeptIntact() async throws {
        let m = try models(#"printf 'error \347'; sleep 0.03; printf '\243\201盘空间不足\n'; exit 1"#)
        m.install("whisper:small") { Issue.record("A failed model was selected") }
        await wait(m) { m.working == nil }
        #expect(m.state("whisper:small") == .failed("磁盘空间不足"))
    }

    @Test func failedStatusCannotReportReady() async throws {
        let m = try models("echo 'whisper:small ready'; exit 1")
        m.refresh()
        await wait(m) { !m.available || m.state("whisper:small") == .ready }
        #expect(!m.available && m.state("whisper:small") != .ready)
    }

    @Test func cancelStopsTheToolAndTheModelIsMissing() async throws {
        let m = try models(#"echo "progress 0.1"; exec sleep 30"#)
        var picked = false
        m.install("whisper:turbo") { picked = true }
        await wait(m) { m.state("whisper:turbo") == .downloading(0.1) }
        m.cancel()
        #expect(m.working == nil)
        #expect(m.state("whisper:turbo") == .missing)
        try? await Task.sleep(nanoseconds: 200_000_000)
        #expect(!picked)
        #expect(m.state("whisper:turbo") == .missing)
    }

    @Test(arguments: ["echo ready; exit 1", "echo 'error Disk full'; echo ready", "printf ready"])
    func aFailedOrIncompleteDownloadCannotSelectAModel(_ script: String) async throws {
        let m = try models(script)
        var picked = false
        m.install("whisper:small") { picked = true }
        await wait(m) { m.working == nil }
        #expect(!picked && m.state("whisper:small") != .ready)
    }

    @Test func progressArrivesWhileTheToolIsRunningAndReadyWaitsForExit() async throws {
        let m = try models("printf pro; sleep 0.03; echo 'gress 0.5'; sleep 0.3; echo ready; sleep 0.3; exit 1")
        var picked = false
        m.install("whisper:small") { picked = true }
        await wait(m) { m.state("whisper:small") == .downloading(0.5) || m.working == nil }
        #expect(m.working != nil && !picked)
        try await Task.sleep(for: .milliseconds(400))
        #expect(m.state("whisper:small") != .ready)
        await wait(m) { m.working == nil }
        #expect(!picked)
    }
}

extension SpeechModelsTests {
    @Test func oneSpeechSourceSurvivesRelaunchAndLegacyConflicts() throws {
        let suite = "cook.speech." + UUID().uuidString
        let store = try #require(UserDefaults(suiteName: suite))
        defer { store.removePersistentDomain(forName: suite) }
        store.set(true, forKey: "voiceLocal")
        store.set("zh", forKey: "voiceLanguage")
        let server = AppState(store: store)
        #expect(!server.appleSpeechRetry)
        server.appleSpeechRetry = true
        #expect(server.voiceKeptLocal)
        #expect(server.brainArguments == ["--stt", "whisper-local", "--stt-language", "zh"])
        store.set("whisper:small", forKey: "speechModel")
        let downloaded = AppState(store: store)
        #expect(downloaded.appleSpeechRetry)
        downloaded.appleSpeechRetry = false
        #expect(downloaded.brainArguments == ["--stt", "whisper:small", "--stt-language", "zh"])
        downloaded.speechModel = ""
        #expect(!AppState(store: store).voiceKeptLocal)
        #expect(store.object(forKey: "voiceLocal") == nil)
        #expect(AppState(store: store).brainArguments == ["--stt-language", "zh"])
        downloaded.speechModel = BrainLaunch.Voice.cloudSTT
        let explicit = AppState(store: store)
        #expect(!explicit.appleSpeechRetry)
        #expect(!explicit.voiceKeptLocal)
        #expect(explicit.brainArguments == ["--stt", BrainLaunch.Voice.cloudSTT, "--stt-language", "zh"])
        downloaded.speechModel = BrainLaunch.Voice.localSTT
        #expect(AppState(store: store).brainArguments == server.brainArguments)
    }
}
