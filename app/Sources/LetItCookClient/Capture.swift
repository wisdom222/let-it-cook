import CoreImage
import CoreMedia
import Foundation
import LetItCookCore
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers

/// One encoded screen frame, ready for the wire.
public struct CapturedFrame: Sendable {
    public var jpeg: Data
    public var seq: UInt32
    public var ts: Double
    public var width: Int
    public var height: Int
    /// The screen area this frame shows: the whole display, or (when cropped
    /// to the target app) the app's windows, as a display-like geometry so
    /// `Mapping` works unchanged.
    public var display: DisplayGeometry
    public var changedRect: [Int]?
    public var cropped = false
    /// Target-app capture: how many of the app's windows the frame shows.
    public var windows: Int?
    public var windowRevision: Int?
    /// When ScreenCaptureKit captured the pixels (session clock, at most `ts`);
    /// nil when unknown, e.g. the gray placeholder frame.
    public var captured: Double?
    /// Reuse the privacy mask's window identities locally. Never part of frame metadata.
    var documents: [AppWindow] = []

    public var mapping: Mapping { Mapping(shotW: width, shotH: height, display: display) }
    public var meta: FrameMeta {
        FrameMeta(seq: seq, width: width, height: height, display: display.id, scale: display.scale, changedRect: changedRect,
                  region: cropped ? [display.x, display.y, display.widthPt, display.heightPt] : nil, windows: windows,
                  windowRevision: windowRevision, captured: captured.map { min($0, ts) })
    }
}

public struct CaptureOptions: Sendable {
    public var maxFPS: Double = 4
    public var maxEdge: Int = 1280
    public var jpegQuality: Double = 0.7
    /// Send at least one frame this often even when nothing changed (s).
    public var heartbeat: Double = 1.0
    /// Let the model see Let it Cook's own windows (overlay, popover).
    public var includeOwnWindows = false
    /// `screen`: the whole display, every window. `app` (Private mode): only
    /// `targetApp`'s windows, masked; nothing at all without a target app.
    public var mode: CaptureMode = .defaultMode
    /// The app input is aimed at (name, bundle id or pid). In `app` mode
    /// only its windows are captured, at their screen positions.
    public var targetApp: String?
    /// Private mode with a target app: mask, crop and bind to its process.
    public var guardsFrames: Bool { mode.guardsFrames(targetApp: targetApp) }
    /// How long a just-launched target app gets to appear on screen.
    public var targetWait: Double = 5
    /// With a target app, crop frames to the bounding box of its windows
    /// instead of sending the whole display with everything else black.
    /// Fewer pixels to encode and upload, fewer image tokens, and larger
    /// targets for the model to point at. The window mask still applies.
    public var cropToTarget = true
    public var displayID: CGDirectDisplayID = CGMainDisplayID()
    public init() {}
}

/// Continuous ScreenCaptureKit capture of one display, change-gated by
/// SCFrameStatus plus a color sample grid, downscaled, JPEG, session-clock
/// timestamped, with strictly increasing sequence numbers.
public final class ScreenCapturer: NSObject, SCStreamOutput, SCStreamDelegate {
    public let options: CaptureOptions
    let clock: SessionClock
    var onFrame: (CapturedFrame) -> Void
    public var onError: ((String) -> Void)?
    /// Diagnostics (target window changes, region switches), logged only,
    /// never sent to the brain.
    public var onLog: ((String) -> Void)?
    private var _stream: SCStream?
    private var stream: SCStream? { stopLock.withLock { _stream } }
    let queue = DispatchQueue(label: "letitcook.capture")
    var gate = FrameGate()
    var seq: UInt32 = 0
    var lastSent: Double = -1
    private var lastCaptured: Double?
    let ci = CIContext(options: [.cacheIntermediates: false])
    var display: DisplayGeometry
    public private(set) var framesSeen = 0
    public private(set) var framesSent = 0
    private(set) var reusedJPEGs = 0

    public init(options: CaptureOptions, clock: SessionClock, onFrame: @escaping (CapturedFrame) -> Void = { _ in }) {
        self.options = options
        self.clock = clock
        self.onFrame = onFrame
        self.display = Displays.geometry(for: options.displayID)
        self.fullDisplay = display
    }

    public static var hasPermission: Bool { CGPreflightScreenCaptureAccess() }

    /// The running process for `targetApp`: a pid, or the same lookup the
    /// executor uses (bundle id, then name), so capture and input agree on
    /// one process even when a second instance of the app is running.
    static func targetProcess(_ target: String) -> NSRunningApplication? {
        if let pid = Int32(target) { return NSRunningApplication(processIdentifier: pid) }
        return Apps.find(target)
    }

    /// The target's SCRunningApplication, matched by pid, when that process
    /// has a normal window on screen (all of its windows are searched).
    static func capturableApp(pid: pid_t, in content: SCShareableContent) -> SCRunningApplication? {
        let wins = content.windows.compactMap { w in
            w.owningApplication.map { CaptureSource.Window(pid: $0.processID, onScreen: w.isOnScreen, layer: w.windowLayer) }
        }
        guard CaptureSource.capturable(pid: pid, windows: wins) else { return nil }
        return content.applications.first { $0.processID == pid }
    }

    public func start() async throws {
        if stopped { throw Self.stoppedError }
        wireMaskLog()
        var content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        // A just-launched app can take a moment to appear in the shareable
        // content. Wait for it; never fall back to the whole display, or the
        // model would see everything else on screen.
        var targetApp: SCRunningApplication?
        var running: NSRunningApplication?
        if options.mode == .app, let target = options.targetApp {
            let deadline = Date().addingTimeInterval(options.targetWait)
            while !stopped {
                running = Self.targetProcess(target)
                if let running, CredentialWindows.hidden(running) {
                    throw NSError(domain: "Let it Cook", code: 2,
                                  userInfo: [NSLocalizedDescriptionKey: "Password windows cannot be shared. Choose another app."])
                }
                if let pid = running?.processIdentifier { targetApp = Self.capturableApp(pid: pid, in: content) }
                if targetApp != nil || !(Date() < deadline) { break }
                try await Task.sleep(nanoseconds: 250_000_000)
                if stopped { throw Self.stoppedError }
                content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            }
        }
        if stopped { throw Self.stoppedError }  // stop() during the startup wait
        let plan = CaptureSource.choose(mode: options.mode, targetApp: options.targetApp, appCapturable: targetApp != nil)
        if plan == .refuse {
            let why = options.targetApp.map { "target app '\($0)' has no capturable window; not capturing anything else" }
                ?? "Private mode needs an app to share; not capturing anything"
            throw NSError(domain: "Let it Cook", code: 2, userInfo: [NSLocalizedDescriptionKey: why])
        }
        // With a target app, capture the display that holds its first
        // on-screen window (it may live on a secondary display).
        var displayID = options.displayID
        if let app = targetApp, let w = content.windows.first(where: {
            $0.owningApplication?.processID == app.processID && $0.isOnScreen && $0.windowLayer == 0
        }), let d = content.displays.first(where: { $0.frame.contains(CGPoint(x: w.frame.midX, y: w.frame.midY)) }) {
            displayID = d.displayID
        }
        guard let scDisplay = content.displays.first(where: { $0.displayID == displayID }) else {
            throw NSError(domain: "Let it Cook", code: 1, userInfo: [NSLocalizedDescriptionKey: "no display to capture"])
        }
        fullDisplay = Displays.geometry(for: scDisplay.displayID)
        display = fullDisplay
        let me = ProcessInfo.processInfo.processIdentifier
        let filter: SCContentFilter
        switch plan {
        case .targetApp:
            // Bind to this process instance (pid + start time) for the whole
            // capture; a later owner of the same pid is never captured.
            guard let app = targetApp, let id = ProcessIdentity.of(app.processID),
                  requiredTarget == nil || requiredTarget == id else { throw Self.stoppedError }
            filter = Self.privateFilter(scDisplay, app)
            bound = id
            // Crop only here, to the process matched and bound above.
            if options.cropToTarget {
                display = Self.appRegion(pid: id.pid, in: fullDisplay) ?? fullDisplay
            }
        case .display:
            // Whole display: only in screen mode, never in Private mode.
            guard options.mode == .screen else { throw Self.stoppedError }
            filter = Self.displayFilter(scDisplay, content: content, includeOwn: options.includeOwnWindows, me: me)
        case .refuse:
            throw Self.stoppedError  // handled above; never capture on refuse
        }
        let s = SCStream(filter: filter, configuration: configuration(for: display), delegate: self)
        try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        if stopped { throw Self.stoppedError }
        try await s.startCapture()
        let active = stopLock.withLock {
            guard !_stopped else { return false }
            _stream = s
            if plan == .display { followDrawLayer(scDisplay) }
            return true
        }
        guard active else { try? await s.stopCapture(); return }
        watchStream(filter)
    }

    static let stoppedError = NSError(domain: "Let it Cook", code: 3, userInfo: [NSLocalizedDescriptionKey: "capture stopped"])

    /// Set once by stop() (or when the bound process goes away); no frame is
    /// emitted afterwards.
    private let stopLock = NSLock()
    private var _stopped = false
    private var _bound: ProcessIdentity?
    // A system retry must never follow a replacement process with the same name or pid.
    var requiredTarget: ProcessIdentity?
    var originalTarget: ProcessIdentity? { stopLock.withLock { _bound ?? requiredTarget } }
    private var moving = false
    var stopped: Bool { stopLock.withLock { _stopped } }
    /// A stopped stream never authorizes another read or input.
    var bound: ProcessIdentity? {
        get { stopLock.withLock { _stopped || moving ? nil : _bound } }
        set { stopLock.withLock { _bound = newValue } }
    }

    var fullDisplay: DisplayGeometry
    var lastRegionCheck: Double = 0

    private static func privateFilter(_ screen: SCDisplay, _ app: SCRunningApplication) -> SCContentFilter {
        SCContentFilter(display: screen, including: [app], exceptingWindows: [])
    }

    func configuration(for area: DisplayGeometry, on screen: DisplayGeometry? = nil) -> SCStreamConfiguration {
        let full = screen ?? fullDisplay
        let cfg = SCStreamConfiguration()
        let (w, h) = Mapping.frameSize(widthPt: area.widthPt, heightPt: area.heightPt, scale: area.scale, maxEdge: options.maxEdge)
        cfg.width = w
        cfg.height = h
        if area != full {
            cfg.sourceRect = area.bounds.offsetBy(dx: -full.x, dy: -full.y)
        }
        cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(1, options.maxFPS.rounded())))
        cfg.pixelFormat = kCVPixelFormatType_32BGRA
        cfg.showsCursor = true
        cfg.queueDepth = 3
        return cfg
    }

    public static func appRegion(pid: pid_t, in display: DisplayGeometry, pad: Double = 8) -> DisplayGeometry? {
        CaptureSource.cropRegion(windows: windowBounds(pid: pid), display: display, pad: pad)
    }

    private var lastWindows: [AppWindow] = []
    private var windowRevision = 0
    lazy var appWindows: (pid_t) -> [CaptureSource.Bounds] = { [weak self] pid in
        self?.maskBounds(Array(AppWindow.visible(pid: pid))) ?? []
    }

    /// Reuse the mask lookup. Equal rectangles can belong to different documents.
    func maskBounds(_ windows: [AppWindow]) -> [CaptureSource.Bounds] {
        if windows != lastWindows {
            windowRevision += 1
            lastWindows = windows
        }
        return windows.map(\.bounds)
    }
    var displays: () -> [DisplayGeometry] = Displays.all

    /// A failed configuration may leave the filter on a different display.
    /// While moving, always reapply both before accepting any pixels.
    lazy var configure: (ProcessIdentity, UInt32?, SCStreamConfiguration) async throws -> SCContentFilter? = { [weak self] id, dest, cfg in
        guard let self, let stream = self.stream, !self.stopped else { throw ScreenCapturer.stoppedError }
        var filter: SCContentFilter?
        if let dest {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            guard let screen = content.displays.first(where: { $0.displayID == dest }),
                  let app = ScreenCapturer.capturableApp(pid: id.pid, in: content),
                  !self.stopped, ProcessIdentity.of(id.pid) == id else { throw ScreenCapturer.stoppedError }
            let next = ScreenCapturer.privateFilter(screen, app)
            try await stream.updateContentFilter(next)
            filter = next
        }
        try await stream.updateConfiguration(cfg)
        return filter
    }

    /// Capture queue only. Ordinary crops need one window list and no display enumeration.
    func refreshRegionIfDue() {
        guard options.guardsFrames, !regionPending, clock.now() - lastRegionCheck >= 1,
              let id = stopLock.withLock({ _stopped ? nil : _bound }), boundAlive(id) else { return }
        follow(appWindows(id.pid), of: id)
    }

    private func follow(_ windows: [CaptureSource.Bounds], of id: ProcessIdentity) {
        let now = clock.now()
        lastRegionCheck = now
        var full = fullDisplay
        var crop = CaptureSource.cropRegion(windows: windows, display: full)
        if moving || crop == nil {
            // A minimized window or a move with no unique destination must
            // revoke the old coordinates even before a new display is known.
            if !moving && (seq > 0 || !windows.isEmpty) {
                stopLock.withLock { moving = true }
                previous = nil
                onHold?(.movingDisplay, now)
            }
            guard !windows.isEmpty, let next = CaptureSource.singleDisplay(windows: windows, displays: displays()) else { return }
            full = next
            crop = CaptureSource.cropRegion(windows: windows, display: full)
        }
        guard let crop else { return }
        let area = options.cropToTarget ? crop : full
        let switchFilter = moving
        guard switchFilter || area != display else { return }
        previous = nil
        regionPending = true
        let cfg = configuration(for: area, on: full), destination = full
        let finish: (Result<SCContentFilter?, Error>) -> Void = { [weak self] result in
            let applied = mach_absolute_time()
            guard let self else { return }
            self.queue.async {
                self.regionPending = false
                guard !self.stopped, self.boundAlive(id) else { return }
                guard case .success(let filter) = result else {
                    self.onLog?("Waiting for the shared window to settle.")
                    return
                }
                if switchFilter {
                    guard CaptureSource.singleDisplay(windows: self.appWindows(id.pid), displays: self.displays()) == destination
                    else { return }  // it moved again while ScreenCaptureKit was updating
                    self.snapshotFilter = filter
                    self.fullDisplay = destination
                    self.movedAt = Double(DispatchTime.now().uptimeNanoseconds) / 1e9
                    self.stopLock.withLock { self.moving = false }
                }
                self.display = area
                self.regionSince = applied
                self.gate.reset()
            }
        }
        let apply = configure
        Task {
            do { finish(.success(try await apply(id, switchFilter ? destination.id : nil, cfg))) }
            catch { finish(.failure(error)) }
        }
    }

    /// Capture-queue state for region switches (see refreshRegionIfDue).
    var regionPending = false
    var regionSince: UInt64 = 0

    /// The geometry `pb` was captured with, or nil when the frame may belong
    /// to a configuration other than the current one.
    func geometry(of pb: CVPixelBuffer, displayTime: UInt64?) -> DisplayGeometry? {
        guard !regionPending, !moving, (displayTime ?? 0) >= regionSince else { return nil }
        let (w, h) = Mapping.frameSize(widthPt: display.widthPt, heightPt: display.heightPt, scale: display.scale, maxEdge: options.maxEdge)
        guard CVPixelBufferGetWidth(pb) == w, CVPixelBufferGetHeight(pb) == h else { return nil }
        return display
    }

    /// The whole display, with Let it Cook's own windows left out except the
    /// drawing layer while the model may see its drawings (OwnWindowFilter).
    static func displayFilter(_ d: SCDisplay, content: SCShareableContent, includeOwn: Bool, me: pid_t) -> SCContentFilter {
        let layer = OwnWindows.drawLayer()
        let choice = OwnWindowFilter.choose(includeOwn: includeOwn, drawVisible: layer.visible, drawWindows: layer.ids)
        switch choice {
        case .excludeApp(let except):
            let excluded = content.applications.filter {
                $0.processID == me || CredentialWindows.protected($0.bundleIdentifier, $0.applicationName)
            }
            let keep = content.windows.filter { except.contains($0.windowID) && $0.owningApplication?.processID == me }
            return SCContentFilter(display: d, excludingApplications: excluded, exceptingWindows: keep)
        case .excludeWindows(let ids):
            let hidden = content.windows.filter {
                let app = $0.owningApplication
                return ids.contains($0.windowID) || CredentialWindows.protected(app?.bundleIdentifier, app?.applicationName)
            }
            return SCContentFilter(display: d, excludingWindows: hidden)
        }
    }

    private var drawObserver: NSObjectProtocol?

    /// The drawing panels were rebuilt or the user hid or showed them to the
    /// model: rebuild the filter of a running full-display capture.
    private func followDrawLayer(_ d: SCDisplay) {
        let includeOwn = options.includeOwnWindows
        drawObserver = NotificationCenter.default.addObserver(forName: DrawOverlayController.windowsChanged, object: nil,
                                                              queue: .main) { [weak self] _ in
            guard let self, let s = self.stream else { return }
            Task {
                guard let content = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
                else { return }
                let me = ProcessInfo.processInfo.processIdentifier
                let filter = Self.displayFilter(d, content: content, includeOwn: includeOwn, me: me)
                self.updateFilter(filter, on: s)
            }
        }
    }

    /// Serialize draw-layer changes so a slow completion cannot restore an old filter.
    private func updateFilter(_ filter: SCContentFilter, on stream: SCStream) {
        queue.async { [self] in
            guard !stopped else { return }
            nextFilter = filter
            applyFilter(on: stream)
        }
    }

    private func applyFilter(on stream: SCStream) {
        guard !filterPending, let filter = nextFilter else { return }
        nextFilter = nil
        filterPending = true
        stream.updateContentFilter(filter) { [weak self] error in
            guard let self else { return }
            self.queue.async {
                self.filterPending = false
                guard !self.stopped else { return }
                if error == nil { self.snapshotFilter = filter; self.previous = nil }
                self.applyFilter(on: stream)
            }
        }
    }

    public func stop() { stop(failure: nil) }

    @discardableResult private func stop(failure: Failure?) -> Bool {
        let ended: (SCStream?, NSObjectProtocol?)? = stopLock.withLock {
            guard !_stopped else { return nil }
            _failure = failure
            _stopped = true
            defer { _stream = nil; drawObserver = nil }
            return (_stream, drawObserver)
        }
        guard let (s, observer) = ended else { return false }
        if let observer { NotificationCenter.default.removeObserver(observer) }
        queue.async { [self] in
            watchdog?.cancel()
            watchdog = nil
            snapshotFilter = nil
            nextFilter = nil
            previous = nil
            gate.reset()
        }
        if let s { Task { try? await s.stopCapture() } }
        return true
    }

    /// Password fields to black out of every frame (SecureFieldMask): the
    /// shared app's in Private mode, the whole screen's otherwise. A held
    /// verdict sends nothing. Replaceable in tests.
    private var movedAt: Double?
    private var credentials = CredentialWindows()
    lazy var secureFields: (SecureFieldMask.Scope, Double?) -> SecureFieldMask.Verdict = { [weak self] scope, pixelsAt in
        guard let self else { return .hold(.captureStopped) }
        return credentials.mask(scope, SecureFieldMask.shared.verdict(scope, afterMove: movedAt, pixelsAt: pixelsAt))
    }
    /// The last reason frames were held, so the log says it once per change.
    var lastHold: SecureFieldMask.Hold?
    /// When the current hold began (session clock), and whether it was
    /// reported. Definite permission loss is always reported immediately.
    var holdSince: Double?
    var holdReported: SecureFieldMask.Hold?
    var holdReportAfter = 2.0
    public var onHold: ((SecureFieldMask.Hold?, Double) -> Void)?
    /// The mask's own log lines go to this capturer's log.
    func wireMaskLog() {
        SecureFieldMask.shared.onLog = { [weak self] in self?.onLog?($0) }
    }
    public static let needsAccessibility = "Screen sharing is paused because Let it Cook cannot hide password fields. Check Let it Cook in System Settings > Privacy & Security > \(AXPermission.settings.page)."

    /// The fields to mask, or nil when this frame is held.
    func maskFields(_ scope: SecureFieldMask.Scope, captured: Double?) -> [CGRect]? {
        switch secureFields(scope, captured.flatMap(clock.uptime)) {
        case .mask(let fields):
            if lastHold != nil { onLog?("frames resumed: password fields can be hidden again") }
            lastHold = nil
            if holdReported != nil { onHold?(nil, holdSince ?? 0) }
            holdSince = nil
            holdReported = nil
            return fields
        case .hold(let why):
            let now = clock.now()
            let since = holdSince ?? now
            holdSince = since
            if why == .noAccess || why == .credentials || now - since >= holdReportAfter, holdReported != why {
                holdReported = why
                onHold?(why, since)
            }
            if lastHold != why {
                lastHold = why
                onLog?(why.rawValue)
                if why == .noAccess { onError?(Self.needsAccessibility) }
            }
            return nil
        }
    }

    enum Failure {
        case user, temporary, other

        init(_ error: Error) {
            let e = error as NSError
            guard e.domain == SCStreamError.errorDomain else { self = .other; return }
            switch SCStreamError.Code(rawValue: e.code) {
            case .userStopped, .userDeclined: self = .user
            case .failedApplicationConnectionInterrupted, .failedApplicationConnectionInvalid: self = .temporary
            default:
                if #available(macOS 15, *), e.code == SCStreamError.Code.systemStoppedStream.rawValue {
                    self = .temporary
                } else { self = .other }
            }
        }
    }

    private var _failure: Failure?
    var failure: Failure? { stopLock.withLock { _failure } }

    public func stream(_ stream: SCStream, didStopWithError error: Error) {
        interrupted(error)
    }

    func interrupted(_ error: Error) {
        guard stop(failure: Failure(error)) else { return }
        onError?("capture stopped by macOS (\((error as NSError).code))")
    }

    public func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, !stopped, sb.isValid else { return }
        let info = Self.frameInfo(sb)
        let displayTime = (info?[.displayTime] as? NSNumber)?.uint64Value
        // When these pixels were on screen (an idle frame: nothing changed
        // since), so the brain can place the frame after an input it saw
        // posted even when the frame beats that input's acknowledgement.
        let captured = displayTime.flatMap { clock.at(hostTicks: $0) }
        let status = (info?[.status] as? Int).flatMap { SCFrameStatus(rawValue: $0) }
        process(sb.imageBuffer, status: status, displayTime: displayTime, captured: captured)
    }

    private static func frameInfo(_ sb: CMSampleBuffer) -> [SCStreamFrameInfo: Any]? {
        (CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first
    }

    // MARK: One-shot capture

    /// Latest usable stream callback or snapshot attempt on the session clock.
    var lastCallback: Double = -1
    private var suspendedAt: Double?
    private var lastSnapshot: Double = -1
    private var pendingWrite: Double?
    var snapshotPending = false
    var filterPending = false
    private var nextFilter: SCContentFilter?
    private var watchdog: DispatchSourceTimer?
    /// The stream's current content filter, for `snapshot`.
    var snapshotFilter: SCContentFilter?
    /// One fresh picture with the stream's own filter and `cfg`, or nil.
    /// Replaceable in tests.
    lazy var snapshot: (SCStreamConfiguration, @escaping (CVPixelBuffer?) -> Void) -> Void = { [weak self] cfg, done in
        guard let filter = self?.snapshotFilter else { return done(nil) }
        SCScreenshotManager.captureSampleBuffer(contentFilter: filter, configuration: cfg) { sb, error in
            guard error == nil, let sb, sb.isValid else { return done(nil) }
            if let raw = Self.frameInfo(sb)?[.status] as? Int, raw != SCFrameStatus.complete.rawValue { return done(nil) }
            done(sb.imageBuffer)
        }
    }

    /// A quiet stream needs a heartbeat. After typing into a private window,
    /// the service also needs a new control table without waiting for the next tick.
    func requestSnapshot(afterWrite: Double? = nil) {
        guard !stopped, suspendedAt == nil, !snapshotPending, !filterPending, !regionPending else { return }
        let asked = clock.now()
        if let afterWrite {
            guard options.guardsFrames, (lastCaptured ?? lastSent) < afterWrite else { return }
        } else if asked - max(lastCallback, lastSent) < options.heartbeat { return }
        refreshRegionIfDue()
        guard !regionPending, !moving else { return }
        let area = display, since = regionSince, filter = snapshotFilter
        lastCallback = asked
        snapshotPending = true
        pendingWrite = afterWrite == nil ? nil : asked
        snapshot(configuration(for: area)) { [weak self] pb in
            guard let self else { return }
            self.queue.async {
                self.snapshotPending = false
                self.pendingWrite = nil
                // A same-size move can change every coordinate without changing the buffer size.
                guard let pb, !self.stopped, self.lastCallback == asked,
                      !self.regionPending, self.display == area, self.regionSince == since,
                      !self.filterPending, self.snapshotFilter === filter else { return }
                self.lastSnapshot = asked
                self.process(pb, status: nil, displayTime: since, captured: asked)
            }
        }
    }

    private func watchStream(_ filter: SCContentFilter) {
        queue.async { [self] in
            guard !stopped else { return }
            snapshotFilter = filter
            lastCallback = clock.now()
            lastRegionCheck = lastCallback
            let t = DispatchSource.makeTimerSource(queue: queue)
            let interval = max(0.1, options.heartbeat)
            t.schedule(deadline: .now() + interval, repeating: interval / 2, leeway: .milliseconds(30))
            t.setEventHandler { [weak self] in
                self?.refreshRegionIfDue()
                self?.requestSnapshot()
            }
            t.resume()
            watchdog = t
        }
    }

    /// One picture from the stream or a quiet-stream snapshot. `status` nil:
    /// a complete frame.
    func process(_ pb: CVPixelBuffer?, status: SCFrameStatus?, displayTime: UInt64?, captured: Double?) {
        // These callbacks may have no image buffer. Cancel any in-flight
        // snapshot and wait for the stream itself to signal recovery.
        let now = clock.now()
        if status == .blank || status == .suspended || status == .stopped {
            if suspendedAt == nil { onHold?(.captureStopped, now) }
            suspendedAt = now
            previous = nil
            lastCallback = now
            pendingWrite = nil
            return
        }
        if let suspendedAt {
            guard status == .complete || status == .started, (captured ?? now) >= suspendedAt else { return }
            self.suspendedAt = nil
            gate.reset()
        }
        // A callback without pixels cannot replace a pending or overdue heartbeat.
        guard let pb, status == nil || status == .complete || status == .idle else { return }
        let complete = status == nil || status == .complete
        if let captured, captured < lastSnapshot { return }
        // A queued buffer cannot answer a post-write request. Prefer a newer
        // complete frame, but keep heartbeats running if the snapshot stalls.
        if let pendingWrite {
            if status == .idle && now - lastSent < options.heartbeat { return }
            if complete, let captured, captured < pendingWrite { return }
        }
        // A late buffer cannot delay the heartbeat or cancel a new snapshot.
        guard let area = geometry(of: pb, displayTime: displayTime) else { return }
        let forWrite = pendingWrite != nil
        pendingWrite = nil
        lastCallback = now
        // Only complete frames carry new pixels; idle/blank/suspended do not.
        if !complete {
            heartbeatIfDue(pb, area: area, captured: captured)
            return
        }
        framesSeen += 1
        let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb)
        let changed: [Int]?
        do {
            guard CVPixelBufferLockBaseAddress(pb, .readOnly) == kCVReturnSuccess else { return }
            defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
            guard let bytes = CVPixelBufferGetBaseAddress(pb) else { return }
            changed = gate.feed(bytes: bytes, width: w, height: h, bytesPerRow: CVPixelBufferGetBytesPerRow(pb))
        }
        // Refresh the AX table even when the grid missed a small edit.
        if changed != nil || forWrite || captured == lastSnapshot || now - lastSent >= options.heartbeat {
            emit(pb, width: w, height: h, changed: changed ?? [], area: area, captured: captured)
        }
    }

    func heartbeatIfDue(_ pb: CVPixelBuffer, area: DisplayGeometry, captured: Double? = nil) {
        guard clock.now() - lastSent >= options.heartbeat else { return }
        emit(pb, width: CVPixelBufferGetWidth(pb), height: CVPixelBufferGetHeight(pb), changed: [], area: area, captured: captured)
    }

    private struct Layout: Equatable {
        let mapping: Mapping
        let scope: SecureFieldMask.Scope
        let revision: Int
        let fields: [CGRect]
        let windows: [CGRect]?
        let color: CGColorSpace?
    }

    private var previous: (layout: Layout, pixels: Data, jpeg: Data)?

    func emit(_ pb: CVPixelBuffer, width: Int, height: Int, changed: [Int]?, area: DisplayGeometry, captured: Double? = nil) {
        guard !stopped else { return }
        let prior = previous?.layout, priorJPEG = previous?.jpeg
        var pixels = previous?.pixels ?? Data()
        previous = nil // A failed mask, process check or encode breaks continuity.
        let mapping = Mapping(shotW: width, shotH: height, display: area)
        let scope: SecureFieldMask.Scope
        var windows: [CGRect]?
        var owner: ProcessIdentity?
        if options.guardsFrames {
            guard !regionPending, let id = bound, boundAlive(id) else { return }
            let visible = appWindows(id.pid)
            follow(visible, of: id)
            guard !moving, !regionPending else { return }
            owner = id
            scope = .app(id.pid)
            windows = Self.windowMasks(visible, mapping: mapping)
        } else {
            scope = .screen(front: Apps.frontmost?.processIdentifier)
        }
        guard let hidden = maskFields(scope, captured: captured), windows?.isEmpty != true else { return }
        let fields = Self.fieldMasks(hidden, mapping: mapping)
        let image = CIImage(cvPixelBuffer: pb)
        let layout = Layout(mapping: mapping, scope: scope, revision: windowRevision, fields: fields,
                            windows: windows, color: image.colorSpace)
        let same = prior == layout
        let heartbeat = changed?.isEmpty == true
        let cacheable = heartbeat && fields.count + (windows?.count ?? 1) <= 32
        if !same || !cacheable { pixels = Data() }
        let jpeg: Data
        if cacheable, Self.match(pb, windows: windows, fields: fields, pixels: &pixels), let priorJPEG {
            jpeg = priorJPEG
            reusedJPEGs += 1
        } else {
            guard let data = Self.encoded(image, fields: fields, windows: windows, quality: options.jpegQuality, context: ci) else { return }
            jpeg = data
        }
        if let owner, !boundAlive(owner) { return }
        guard !stopped else { return }
        // A sample missed an edit, the mask moved or a change never reached the client.
        let full = !same || heartbeat && priorJPEG != jpeg
        previous = (layout, pixels, jpeg)
        send(jpeg, width: width, height: height, changed: full ? [0, 0, width, height] : changed,
             area: area, windows: windows?.count, captured: captured)
    }

    /// Split at mask edges. Within each horizontal strip the same columns are visible on every row.
    private static func visible(_ shown: [CGRect], excluding hidden: [CGRect]) -> [CGRect] {
        if shown.count == 1 && hidden.isEmpty { return shown }
        let edges = Set((shown + hidden).flatMap { [$0.minY, $0.maxY] }).sorted()
        var result = [CGRect]()
        for (y, end) in zip(edges, edges.dropFirst()) {
            var columns = IndexSet()
            for r in shown where r.minY <= y && y < r.maxY {
                columns.insert(integersIn: Int(r.minX)..<Int(r.maxX))
            }
            for r in hidden where r.minY <= y && y < r.maxY {
                columns.remove(integersIn: Int(r.minX)..<Int(r.maxX))
            }
            for span in columns.rangeView {
                result.append(CGRect(x: CGFloat(span.lowerBound), y: y, width: CGFloat(span.count), height: end - y))
            }
        }
        return result
    }

    /// Reuse the encoder's integral Core Image masks. Pack only authorized bytes, with no row padding.
    static func match(_ pb: CVPixelBuffer, windows: [CGRect]?, fields: [CGRect], pixels: inout Data) -> Bool {
        let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb), stride = CVPixelBufferGetBytesPerRow(pb)
        let frame = CGRect(x: 0, y: 0, width: w, height: h), shown = windows ?? [frame]
        guard CVPixelBufferGetPixelFormatType(pb) == kCVPixelFormatType_32BGRA, w <= 1280, h <= 1280, stride / 4 >= w,
              (shown + fields).allSatisfy({ !$0.isEmpty && frame.contains($0) && $0 == $0.integral }),
              CVPixelBufferLockBaseAddress(pb, .readOnly) == kCVReturnSuccess else { pixels = Data(); return false }
        defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(pb) else { pixels = Data(); return false }
        let rects = visible(shown, excluding: fields)
        let size = rects.reduce(0) { $0 + Int($1.width * $1.height) * 4 }
        let known = pixels.count == size && size > 0
        if !known { pixels.count = size }
        return pixels.withUnsafeMutableBytes { stored in
            var same = known, offset = 0
            for r in rects {
                let width = Int(r.width) * 4
                for y in (h - Int(r.maxY))..<(h - Int(r.minY)) {
                    let src = base + y * stride + Int(r.minX) * 4, dst = stored.baseAddress! + offset
                    offset += width
                    if known && memcmp(dst, src, width) == 0 { continue }
                    dst.copyMemory(from: src, byteCount: width)
                    same = false
                }
            }
            return same
        }
    }

    /// True while the bound process still runs under its pid. Once it exits
    /// (or the pid now belongs to another process) capture stops for good:
    /// a relaunch needs a fresh capture.
    func boundAlive(_ id: ProcessIdentity) -> Bool {
        if ProcessIdentity.stillBound(id, current: ProcessIdentity.of(id.pid)) { return true }
        stop()
        onError?("capture stopped: the target app exited")
        return false
    }

    /// On-screen normal windows of one process, Quartz global points.
    static func windowBounds(pid: pid_t) -> [CaptureSource.Bounds] {
        AppWindow.visible(pid: pid).map(\.bounds)
    }

    /// Both the encoder and the comparison use integral pixels with a bottom-left origin.
    static func windowMasks(_ visible: [CaptureSource.Bounds], mapping: Mapping) -> [CGRect] {
        CaptureSource.maskRects(windows: visible, mapping: mapping).map { r in
            CGRect(x: r[0], y: mapping.shotH - r[1] - r[3], width: r[2], height: r[3])
        }
    }

    static func fieldMasks(_ fields: [CGRect], mapping: Mapping) -> [CGRect] {
        let area = mapping.display, height = Double(mapping.shotH)
        guard !fields.isEmpty, area.widthPt > 0, area.heightPt > 0 else { return [] }
        let sx = Double(mapping.shotW) / area.widthPt, sy = height / area.heightPt
        let frame = CGRect(x: 0, y: 0, width: mapping.shotW, height: mapping.shotH)
        return fields.compactMap { f in
            guard SecureFieldMask.valid(f) else { return nil }
            let top = (Double(f.minY) - area.y) * sy
            let px = CGRect(x: (Double(f.minX) - area.x) * sx, y: height - top - Double(f.height) * sy,
                            width: Double(f.width) * sx, height: Double(f.height) * sy)
            let r = px.insetBy(dx: -2, dy: -2).integral.intersection(frame)
            return r.isEmpty ? nil : r
        }
    }

    static func encoded(_ image: CIImage, fields: [CGRect], windows: [CGRect]?, quality: Double, context: CIContext) -> Data? {
        var out = image
        for r in fields { out = CIImage(color: .black).cropped(to: r).composited(over: out) }
        if let windows {
            guard !windows.isEmpty else { return nil }
            let redacted = out
            out = CIImage(color: .black).cropped(to: image.extent)
            for r in windows { out = redacted.cropped(to: r).composited(over: out) }
        }
        let data = NSMutableData()
        guard let cg = context.createCGImage(out, from: out.extent),
              let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(dest, cg, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
        return CGImageDestinationFinalize(dest) ? data as Data : nil
    }

    func send(_ jpeg: Data, width: Int, height: Int, changed: [Int]?, area: DisplayGeometry, windows: Int?, captured: Double? = nil) {
        seq &+= 1
        let ts = clock.now()
        lastSent = ts
        lastCaptured = captured
        framesSent += 1
        onFrame(CapturedFrame(jpeg: jpeg, seq: seq, ts: ts, width: width, height: height, display: area, changedRect: changed,
                              cropped: area != fullDisplay, windows: windows,
                              windowRevision: windows == nil ? nil : windowRevision, captured: captured,
                              documents: windows == nil ? [] : lastWindows))
    }
}
