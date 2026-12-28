import CoreVideo
import Foundation
import ScreenCaptureKit
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

/// Public #1307: on a quiet 1x external display ScreenCaptureKit sent no
/// callbacks for 8.9 s, and the heartbeat ran only inside a callback. A
/// watchdog now asks for one fresh screenshot when the stream is silent for
/// a whole heartbeat, and handles it like a stream frame.
@Suite struct QuietStreamTests {
    final class Box: @unchecked Sendable {
        var frames: [CapturedFrame] = []
        var asked = 0
        var pending: ((CVPixelBuffer?) -> Void)?
    }

    /// A capturer on SecureFieldMaskTests' 80x60 pt area, nothing to mask,
    /// whose stream and last frame are both `quiet` seconds old.
    func capturer(quiet: Double, answer: Bool = true, window: Bool = false) throws -> (ScreenCapturer, Box) {
        let box = Box()
        var options = CaptureOptions()
        if window {
            options.mode = .app
            options.targetApp = "FixtureApp"
        }
        let c = ScreenCapturer(options: options, clock: SessionClock()) { box.frames.append($0) }
        c.display = SecureFieldMaskTests.area
        c.fullDisplay = SecureFieldMaskTests.area
        c.secureFields = { _, _ in .mask([]) }
        let now = c.clock.now()
        c.lastCallback = now - quiet
        c.lastSent = now - quiet
        let pb = try SecureFieldMaskTests.white()
        c.snapshot = { cfg, done in
            box.asked += 1
            #expect(cfg.width == 160 && cfg.height == 120)  // the stream's own configuration
            if answer { done(pb) } else { box.pending = done }
        }
        return (c, box)
    }

    /// Wait until what the capture queue was given has run.
    func drain(_ c: ScreenCapturer) { c.queue.sync {} }

    @Test func onlyPrivateWritesStillWaitingForAFrameRequestOnePicture() throws {
        let (screen, screenBox) = try capturer(quiet: 0.2)
        screen.requestSnapshot(afterWrite: screen.clock.now())
        drain(screen)
        #expect(screenBox.asked == 0)
        let (c, box) = try capturer(quiet: 0.2, answer: false, window: true)
        c.requestSnapshot(afterWrite: c.lastSent)
        #expect(box.asked == 0)
        c.requestSnapshot(afterWrite: c.clock.now())
        c.requestSnapshot(afterWrite: c.clock.now())
        #expect(box.asked == 1)
        box.pending?(try SecureFieldMaskTests.white())
        drain(c)
        #expect(c.framesSeen == 1 && box.frames.isEmpty) // no bound process, no pixels sent
    }

    @Test func lateStreamPixelsCannotUndoASnapshot() throws {
        let (c, box) = try capturer(quiet: 1.5)
        let earlier = c.clock.now()
        c.requestSnapshot()
        drain(c)
        #expect(box.frames.count == 1)
        c.process(try SecureFieldMaskTests.white(), status: .complete, displayTime: nil, captured: earlier)
        #expect(c.framesSeen == 1)
        c.process(try SecureFieldMaskTests.white(), status: .complete, displayTime: nil, captured: c.clock.now())
        #expect(c.framesSeen == 2)
    }

    @Test func anOlderBufferOrIdleCallbackCannotCancelThePostWritePicture() throws {
        let (c, box) = try capturer(quiet: 0.2, answer: false, window: true)
        let pb = try SecureFieldMaskTests.white()
        let older = c.clock.now() - 0.1
        c.requestSnapshot(afterWrite: c.clock.now())
        c.process(pb, status: .complete, displayTime: nil, captured: older)
        c.process(pb, status: nil, displayTime: nil, captured: older)
        c.process(pb, status: .idle, displayTime: nil, captured: c.clock.now())
        #expect(c.framesSeen == 0)
        box.pending?(pb)
        drain(c)
        #expect(c.framesSeen == 1 && !c.snapshotPending)
    }

    @Test func aStalledPostWriteSnapshotCannotSuppressIdleHeartbeats() throws {
        let (c, box) = try capturer(quiet: 1.5, answer: false, window: true)
        c.bound = ProcessIdentity.of(ProcessInfo.processInfo.processIdentifier)
        var checks = 0
        c.secureFields = { _, _ in checks += 1; return .hold(.focusedUnknown) }
        c.requestSnapshot(afterWrite: c.clock.now())
        let pb = try SecureFieldMaskTests.white()
        c.process(pb, status: .idle, displayTime: nil, captured: c.clock.now())
        box.pending?(pb)
        drain(c)
        #expect(checks == 1 && c.framesSeen == 0 && box.frames.isEmpty)
    }

    @Test func aNewerUnchangedBufferRefreshesAccessibilityExactlyOnceAndStillChecksPrivacy() throws {
        let (c, box) = try capturer(quiet: 0.2, answer: false, window: true)
        let pb = try SecureFieldMaskTests.white()
        c.bound = ProcessIdentity.of(ProcessInfo.processInfo.processIdentifier)
        var checks = 0
        c.secureFields = { _, _ in checks += 1; return .hold(.focusedUnknown) }
        c.process(pb, status: .complete, displayTime: nil, captured: c.clock.now())
        checks = 0
        c.requestSnapshot(afterWrite: c.clock.now())
        c.process(pb, status: .complete, displayTime: nil, captured: c.clock.now())
        c.process(pb, status: .complete, displayTime: nil, captured: c.clock.now())
        box.pending?(pb)
        drain(c)
        #expect(checks == 1 && c.framesSeen == 3 && box.frames.isEmpty)
    }

    @Test func anOlderFrameEncodedAfterTheWriteStillNeedsARefresh() throws {
        let (c, box) = try capturer(quiet: 0.2, window: true)
        let write = c.clock.now()
        c.send(Data(), width: 160, height: 120, changed: nil, area: c.display, windows: 1, captured: write - 0.01)
        c.requestSnapshot(afterWrite: write)
        drain(c)
        #expect(box.asked == 1 && c.framesSeen == 1)
    }

    @Test func aSuspendedStreamCancelsEvenAPostWriteSnapshot() throws {
        let (c, box) = try capturer(quiet: 0.2, answer: false, window: true)
        let pb = try SecureFieldMaskTests.white()
        let older = c.clock.now()
        c.requestSnapshot(afterWrite: c.clock.now())
        box.pending?(pb)
        drain(c)
        c.requestSnapshot(afterWrite: c.clock.now())
        c.process(pb, status: .suspended, displayTime: nil, captured: older)
        box.pending?(pb)
        drain(c)
        #expect(box.asked == 2 && c.framesSeen == 1 && box.frames.isEmpty && !c.snapshotPending)
    }

    @Test(arguments: [SCFrameStatus.blank, .suspended, .stopped])
    func suspensionWithoutPixelsPausesSharingUntilTheStreamRecovers(_ status: SCFrameStatus) throws {
        let (c, box) = try capturer(quiet: 1.5, answer: false)
        let pixels = try SecureFieldMaskTests.white()
        let previous = c.clock.now() - 1
        var holds: [SecureFieldMask.Hold?] = []
        c.onHold = { reason, _ in holds.append(reason) }
        c.requestSnapshot()
        for _ in 0..<2 { c.process(nil, status: status, displayTime: nil, captured: nil) }
        box.pending?(pixels)
        drain(c)
        c.lastCallback = -3
        c.requestSnapshot()
        c.process(pixels, status: .idle, displayTime: nil, captured: c.clock.now())
        c.process(pixels, status: .complete, displayTime: nil, captured: previous)
        #expect(holds == [.captureStopped] && box.asked == 1 && box.frames.isEmpty)
        c.process(pixels, status: .complete, displayTime: nil, captured: c.clock.now())
        #expect(box.frames.count == 1)
    }

    @Test func aSilentStreamGetsAFreshPictureAsAHeartbeat() throws {
        let (c, box) = try capturer(quiet: 1.5)
        let before = c.clock.now()
        c.requestSnapshot()
        drain(c)
        #expect(box.asked == 1)
        let frame = try #require(box.frames.first)
        // Dated no earlier than the request: new pixels, not an old frame re-stamped.
        let captured = try #require(frame.captured)
        #expect(captured >= before && captured <= frame.ts)
        #expect(c.framesSeen == 1 && c.framesSent == 1)
        // Sent just now: no second request until another heartbeat passes.
        c.requestSnapshot()
        drain(c)
        #expect(box.asked == 1 && box.frames.count == 1)
    }

    @Test func freshScreenshotHasRedactedPixelsBeforeTransmission() throws {
        let (c, box) = try capturer(quiet: 1.5)
        c.secureFields = { _, _ in .mask([SecureFieldMaskTests.field]) }
        c.requestSnapshot()
        drain(c)
        let jpeg = try #require(box.frames.first?.jpeg)
        let pixels = MaskTests.luma(jpeg).px
        #expect(pixels[20 * 160 + 60] < 10)
        #expect(pixels[96 * 160 + 60] > 240)
    }

    @Test func aStreamThatCallsBackOrJustSentNeedsNoSnapshot() throws {
        let (c, box) = try capturer(quiet: 1.5)
        c.lastCallback = c.clock.now()  // idle callbacks keep coming
        c.requestSnapshot()
        let (d, dbox) = try capturer(quiet: 1.5)
        d.lastSent = d.clock.now()  // a frame just went out
        d.requestSnapshot()
        let (e, ebox) = try capturer(quiet: 0.2)  // under a heartbeat
        e.requestSnapshot()
        drain(c); drain(d); drain(e)
        #expect(box.asked == 0 && dbox.asked == 0 && ebox.asked == 0)
    }

    @Test func oneRequestAtATimeAndACallbackMeanwhileWins() throws {
        let (c, box) = try capturer(quiet: 1.5, answer: false)
        c.requestSnapshot()
        c.requestSnapshot()  // still waiting for the first
        #expect(box.asked == 1)
        let pb = try SecureFieldMaskTests.white()
        c.lastCallback = c.clock.now()  // the stream spoke while the snapshot was taken
        box.pending?(pb)
        drain(c)
        #expect(box.frames.isEmpty && !c.snapshotPending)
    }

    @Test func theSnapshotGoesThroughTheSameMaskAndHolds() throws {
        let (c, box) = try capturer(quiet: 1.5)
        c.secureFields = { _, _ in .hold(.focusedUnknown) }
        c.requestSnapshot()
        drain(c)
        #expect(box.asked == 1 && box.frames.isEmpty)  // held like any frame
        let (s, sbox) = try capturer(quiet: 1.5)
        s.stop()
        s.requestSnapshot()
        drain(s)
        #expect(sbox.asked == 0 && sbox.frames.isEmpty)
        // A snapshot that failed sends nothing and allows the next try.
        let (f, fbox) = try capturer(quiet: 1.5)
        f.snapshot = { _, done in fbox.asked += 1; done(nil) }
        f.requestSnapshot()
        drain(f)
        #expect(fbox.asked == 1 && fbox.frames.isEmpty && !f.snapshotPending)
    }

    @Test func aPendingSnapshotCannotOutliveItsRegionOrStream() throws {
        let pb = try SecureFieldMaskTests.white()
        let changes: [(ScreenCapturer) -> Void] = [
            { $0.stop() }, { $0.regionPending = true },
            { $0.display.x += 5 }, { $0.regionSince += 1 }, { $0.filterPending = true }
        ]
        for change in changes {
            let (c, box) = try capturer(quiet: 1.5, answer: false)
            c.requestSnapshot()
            change(c)
            box.pending?(pb)
            drain(c)
            #expect(box.asked == 1 && box.frames.isEmpty && !c.snapshotPending)
        }
    }

    @Test func anUnusableSnapshotWaitsForTheNextHeartbeat() throws {
        let (c, box) = try capturer(quiet: 1.5)
        c.snapshot = { _, done in box.asked += 1; done(nil) }
        c.requestSnapshot()
        drain(c)
        c.requestSnapshot()
        drain(c)
        #expect(box.asked == 1 && box.frames.isEmpty)
    }
}
