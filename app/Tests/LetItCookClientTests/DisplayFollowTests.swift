import Foundation
import ScreenCaptureKit
import Testing
@testable import LetItCookClient
import LetItCookCore

/// A 2x and a 1x display with equal output buffer sizes. No real capture or input.
@Suite struct DisplayFollowTests {
    let original = SecureFieldMaskTests.area
    let other = DisplayGeometry(id: 2, x: 1600, y: -100, widthPt: 600, heightPt: 400, scale: 1)
    let window: CaptureSource.Bounds = (1708, -42, 144, 104)

    private func capture(cropped: Bool = true, collector: @escaping (CapturedFrame) -> Void = { _ in }) throws -> ScreenCapturer {
        var options = CaptureOptions()
        options.mode = .app
        options.targetApp = "Fixture"
        options.cropToTarget = cropped
        let c = ScreenCapturer(options: options, clock: SessionClock(), onFrame: collector)
        c.display = original
        c.fullDisplay = original
        let id = try #require(ProcessIdentity.of(ProcessInfo.processInfo.processIdentifier))
        c.bound = id
        c.secureFields = { _, _ in .mask([]) }
        c.displays = { [original, other] in [original, other] }
        c.appWindows = { [window] _ in [window] }
        return c
    }

    private func refresh(_ c: ScreenCapturer) async throws {
        c.queue.sync {
            c.lastRegionCheck = -2
            c.refreshRegionIfDue()
        }
        let end = ContinuousClock.now + .seconds(1)
        while c.queue.sync(execute: { c.regionPending }), ContinuousClock.now < end {
            try await Task.sleep(for: .milliseconds(1))
        }
        #expect(!c.queue.sync { c.regionPending })
    }

    @Test func privateFramesDistinguishReplacementWindowsWithoutSharingIdentifiers() throws {
        var frames = [CapturedFrame]()
        let c = try capture(cropped: false) { frames.append($0) }
        let first = AppWindow(id: 93301, pid: 731, frame: original.bounds)
        let second = AppWindow(id: 93302, pid: first.pid, frame: first.frame)
        let moved = AppWindow(id: second.id, pid: first.pid, frame: first.frame.offsetBy(dx: 1, dy: 0))
        let pixels = try SecureFieldMaskTests.white()
        for visible in [[first], [first], [second], [first], [first, second], [second, first], [moved, first]] {
            c.appWindows = { [weak c] _ in c?.maskBounds(visible) ?? [] }
            c.emit(pixels, width: 160, height: 120, changed: [], area: original)
        }
        #expect(frames.map { $0.meta.window_revision } == [1, 1, 2, 3, 4, 5, 6])
        #expect(c.reusedJPEGs == 1)
        #expect(frames.map(\.changedRect) == [[0, 0, 160, 120], []] + Array(repeating: [0, 0, 160, 120], count: 5))
        #expect(frames[0].jpeg == frames[2].jpeg && frames[0].meta.windows == frames[2].meta.windows)
        let json = String(decoding: try JSONEncoder().encode(frames.map(\.meta)), as: UTF8.self)
        #expect(json.contains("window_revision") && !json.contains("93301") && !json.contains("93302"))
        c.stop()
    }

    @Test func aMoveRejectsTheOldBufferEvenAtExactlyTheNewSize() async throws {
        var frames: [CapturedFrame] = []
        let c = try capture { frames.append($0) }
        let id = try #require(c.bound)
        var holds: [SecureFieldMask.Hold?] = []
        c.onHold = { reason, _ in holds.append(reason) }
        c.configure = { [weak c] process, dest, cfg in
            #expect(process == id && dest == 2 && c?.bound == nil)
            #expect(cfg.width == 160 && cfg.height == 120)
            #expect(cfg.sourceRect == CGRect(x: 100, y: 50, width: 160, height: 120))
            return nil
        }
        var late: ((CVPixelBuffer?) -> Void)?
        c.snapshot = { _, reply in late = reply }
        c.lastCallback = -3
        c.lastSent = -3
        c.requestSnapshot()
        try await refresh(c)
        #expect(c.bound == id && c.fullDisplay == other && holds == [.movingDisplay])
        #expect(c.regionSince > 0)
        let pixels = try SecureFieldMaskTests.white()
        late?(pixels)
        c.queue.sync {}
        #expect(frames.isEmpty)
        for time: UInt64? in [nil, c.regionSince - 1] {
            c.process(pixels, status: .complete, displayTime: time, captured: nil)
        }
        #expect(c.framesSeen == 0 && frames.isEmpty)
        c.process(pixels, status: .complete, displayTime: c.regionSince + 1, captured: c.clock.now())
        #expect(frames.count == 1 && frames.first?.display == c.display)
        #expect(frames.first?.meta.region == [1700, -50, 160, 120] && frames.first?.meta.scale == 1)
        #expect(frames.first?.windows == 1)
        c.stop()
    }

    @Test(arguments: [false, true]) func aPartialSwitchStaysPausedUntilBothUpdatesSucceed(moveBack: Bool) async throws {
        let c = try capture(cropped: false)
        let id = try #require(c.bound)
        c.configure = { _, dest, cfg in
            #expect(dest == 2 && cfg.width == 600 && cfg.height == 400)
            throw ScreenCapturer.stoppedError
        }
        try await refresh(c)
        let pixels = try SecureFieldMaskTests.white()
        #expect(c.bound == nil && c.fullDisplay == original)
        #expect(c.geometry(of: pixels, displayTime: UInt64.max) == nil)
        c.snapshot = { _, _ in Issue.record("snapshot while display filter was uncertain") }
        c.lastCallback = -3
        c.requestSnapshot()
        if moveBack { c.appWindows = { _ in [(-240, 40, 80, 60)] } }
        let expected = moveBack ? original : other
        c.configure = { process, dest, _ in
            #expect(process == id && dest == expected.id)
            return nil
        }
        try await refresh(c)
        #expect(c.bound == id && c.fullDisplay == expected && c.display == expected)
        c.stop()
    }

    @Test func hidingTheWindowRevokesInputUntilItReappears() async throws {
        let c = try capture()
        defer { c.stop() }
        let id = try #require(c.bound)
        var events = [SecureFieldMask.Hold?]()
        c.onHold = { why, _ in events.append(why) }
        c.seq = 1
        c.appWindows = { _ in [] }
        c.displays = { Issue.record("No window to locate"); return [] }
        try await refresh(c)
        try await refresh(c)
        #expect(events == [.movingDisplay] && c.bound == nil)
        c.displays = { [original, other] in [original, other] }
        c.appWindows = { _ in [(-220, 50, 30, 22)] }
        c.configure = { process, dest, _ in
            #expect(process == id && dest == 1)
            return nil
        }
        try await refresh(c)
        #expect(c.bound == id && c.regionSince > 0)
    }

    @Test func aClosedCaptureCannotResumeWhenAnUpdateFinishesLate() async throws {
        let c = try capture()
        c.configure = { [weak c] _, _, _ in
            c?.stop()
            return nil
        }
        try await refresh(c)
        #expect(c.stopped && c.bound == nil && c.fullDisplay == original && c.regionSince == 0)
    }

    @Test func movingAgainDuringTheSwitchKeepsOldCoordinatesDisabled() async throws {
        let c = try capture()
        c.configure = { [weak c] _, _, _ in
            c?.appWindows = { _ in [(-240, 40, 80, 60)] }
            return nil
        }
        try await refresh(c)
        #expect(c.bound == nil && c.regionSince == 0)
        try await refresh(c)
        #expect(c.bound != nil && c.fullDisplay == original && c.regionSince > 0)
        c.stop()
    }

    @Test func stayingOnTheSameDisplayOnlyUpdatesTheCrop() async throws {
        let c = try capture()
        c.appWindows = { _ in [(-220, 50, 30, 22)] }
        c.displays = { Issue.record("enumerated displays unnecessarily"); return [] }
        c.configure = { _, dest, _ in
            #expect(dest == nil)
            return nil
        }
        try await refresh(c)
        #expect(c.display == DisplayGeometry(id: 1, x: -228, y: 42, widthPt: 46, heightPt: 38, scale: 2))
        c.stop()
    }

    @Test func movementDetectedByTheMaskDropsThePartialFrameWithoutAnotherWindowRead() throws {
        var frames = 0, reads = 0
        let c = try capture { _ in frames += 1 }
        c.lastRegionCheck = c.clock.now()
        c.appWindows = { _ in reads += 1; return [(-220, 50, 30, 22)] }
        c.configure = { _, _, _ in nil }
        let pixels = try SecureFieldMaskTests.white()
        c.queue.sync {
            c.process(pixels, status: .complete, displayTime: nil, captured: 0)
            #expect(c.regionPending && reads == 1 && frames == 0)
        }
        c.stop()
    }
}
