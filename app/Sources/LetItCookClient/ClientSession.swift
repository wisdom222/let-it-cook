import AppKit
import Foundation
import LetItCookCore

public struct SessionConfig {
    public var brainURL = URL(string: LetItCook.defaultBrainURL)!
    /// Background (acting, pointer untouched) by default; Dry-run on request.
    public var mode: InputMode = .background
    public var driveConsent = false
    /// The owner token of the brain the app started (BrainProcess), proved
    /// (never sent) in session.create so that brain honors the user's Drive
    /// consent, confirmations and Live provider, and required back from it
    /// before anything else leaves the app. nil for any other brain: there
    /// the brain's own settings decide and this client can only be stricter.
    public var ownerToken: String?
    public var targetApp: String?
    /// `screen` (default): stream the whole display. `app`: Private mode.
    public var captureMode: CaptureMode = .defaultMode
    /// Ask before sending or deleting. Required safety reviews still apply.
    public var confirmations = true
    /// How long the confirmation pill waits before answering no. The brain's
    /// countdown is a backstop (it keeps the request open longer); Settings
    /// picks this shorter one. 10 matches the old hard cap.
    public var confirmCountdown: Double = 10
    public var capture = CaptureOptions()
    /// Private mode with a target app: frames, element tables, AX answers and
    /// the reported frontmost app stay limited to that app.
    public var isPrivate: Bool { captureMode.guardsFrames(targetApp: targetApp) }
    public var captureEnabled = true
    /// Without an overlay (let-it-cook-client), confirmations are answered by this policy.
    public var autoConfirm: Bool? = nil
    public var staleMs: Double = 1500
    /// The companion flies to each pointer or element action. It flies
    /// alongside the action: the action never waits for it to land.
    public var flyToTargets = true
    public var suggestRoutines = false
    /// Stop a running command when the user touches the mouse or keyboard.
    /// nil = by mode: on for drive and dry-run, off for background (the user
    /// keeps working while Let it Cook acts inside another app; Esc twice still
    /// stops everything).
    public var interruptOnUserInput: Bool? = nil
    /// Guide never acts, so the user's own clicks (following the pointer)
    /// never stop it.
    public var interruptsOnInput: Bool { interruptOnUserInput ?? (mode != .background && mode != .guide) }
    /// How much pointer motion counts as a takeover (Settings > Safety).
    /// Applies in Drive and Dry-run; Background keeps Standard.
    public var pointerTolerance: PointerTolerance = .standard
    public var takeoverTolerance: PointerTolerance { pointerTolerance.effective(for: mode) }
    /// Live mode: play the agent's voice (brain -> client PCM). Off for let-it-cook-client.
    public var speakLive = false
    /// Spoken `say` lines (Settings > Voice). nil = silent (let-it-cook-client default).
    public var speech: SpeechSettings?
    public var localRetry: ((Data) async -> String?)?
    /// The OpenAI key for the optional cloud voice, read only when it is picked.
    public var speechKey: () -> String? = { nil }
    /// Install the listen-only takeover tap. Drive always installs it; only
    /// the app's `--self-test` (a dry run) turns it off, so the test never
    /// asks for Input Monitoring.
    public var inputTap = true
    /// With capture off: send a plain gray frame twice a second instead of
    /// the screen. Only the app's `--self-test` uses it, with the scripted
    /// Demo model (which never looks at the frame), so the test proves the
    /// brain and the session without recording anything.
    public var blankFrames = false
    /// The model sees its own drawings in the frames (Settings > Drawings,
    /// on by default). Full-screen capture only: Private mode frames never
    /// hold the drawing layer.
    public var drawingsVisible = true
    public init() {}
}

/// Where Guide showed something, in global points (for logs and tests).
public struct GuideMark: Equatable, Sendable {
    public var kind: String  // point | clear | a draw shape (box, circle, arrow, step, answer...)
    public var point: CGPoint?
    public var rect: CGRect?
    public var label: String?
    public init(kind: String, point: CGPoint? = nil, rect: CGRect? = nil, label: String? = nil) {
        self.kind = kind
        self.point = point
        self.rect = rect
        self.label = label
    }
}

/// What the UI (or let-it-cook-client) hears about. All callbacks run on the main queue.
public struct SessionEvents {
    public var log: (String) -> Void = { _ in }
    public var authorize: (SessionCreated) -> Bool = { _ in true }
    public var connected: (SessionCreated) -> Void = { _ in }
    public var disconnected: (String) -> Void = { _ in }
    public var stopMicrophone: () -> Void = {}
    public var label: (LabelUpdated) -> Void = { _ in }
    public var task: (TaskUpdated) -> Void = { _ in }
    public var clock: (ClockReport) -> Void = { _ in }
    public var say: (String) -> Void = { _ in }
    public var selectionAnswer: (String) -> Void = { _ in }
    public var memoryLookup: ((MemoryTopic) -> Void)?
    public var memoryReview: ((String) -> Void)?
    public var error: (ErrorEvent) -> Void = { _ in }
    public var commandDone: (WireCommand, ExecOutcome) -> Void = { _, _ in }
    public var safety: (SafetyEvent, Bool) -> Void = { _, _ in }  // (event, finished)
    public var frame: (CapturedFrame) -> Void = { _ in }
    public var liveState: (LiveState) -> Void = { _ in }
    public var liveTranscript: (LiveTranscript) -> Void = { _ in }
    public var liveActivity: (LiveActivity) -> Void = { _ in }
    public var axQuery: (AXQuery, Int, Double) -> Void = { _, _, _ in }  // (query, elements, ms)
    /// A point or ink line was shown on the overlay.
    public var guide: (GuideMark) -> Void = { _ in }
    public init() {}
}

/// The client half of PROTOCOL.md: streams frames up, runs commands down,
/// acknowledges every line, NACKs on user input, releases held input on stop.
public final class ClientSession {
    public let config: SessionConfig
    /// Pill timeout, copied from `config` so Settings can change it on the
    /// session that is already open.
    public var confirmCountdown: Double
    /// Live voice playback, copied from `config` so turning spoken replies off
    /// in Settings silences the session that is already open.
    public var speakLive: Bool { didSet { if oldValue, !speakLive { resetLiveCaption(keepText: true) } } }
    public var events = SessionEvents()
    public let clock = SessionClock()
    public let executor: Executor
    public let connection: BrainConnection
    public let overlay: OverlayController?
    public private(set) var sessionID: String?
    public private(set) var busy = false
    public private(set) var stopped = false
    private var planning = false
    private var takeoverPending = false
    var acceptsTakeover: Bool {
        config.interruptsOnInput && !takeoverPending && !stopped &&
            (firstText != nil || planning || busy || !executor.held.isEmpty)
    }
    private var _capturer: ScreenCapturer?
    var capturer: ScreenCapturer? {
        get { generationLock.withLock { _capturer } }
        set {
            if let old = capturer, old !== newValue { pauseCapture() }
            generationLock.withLock { _capturer = newValue }
        }
    }
    var tap: UserInputTap?
    package var desktop: MacDesktop?
    var onDesktop: Bool { desktop?.check() ?? true }
    var history: FrameHistory
    // Changing pixel coordinates or entering or leaving Secure Input invalidates pending observations.
    private var viewRevision = 0
    var latest: Mapping? {
        didSet {
            guard latest == nil || (oldValue != nil && oldValue != latest) else { return }
            generationLock.withLock {
                viewRevision &+= 1
                history = FrameHistory(staleMs: config.staleMs)
            }
            clearPendingInput()
            clearControls()
            overlay?.model.cancelPreview()
        }
    }
    /// Runs dry-run commands. Internal so tests can read what it recorded.
    let simulation = Executor(mode: .dryRun)
    /// Stop invalidates queued and running input before waiting for releases.
    private var generation: UUID {
        get { generationLock.withLock { _generation } }
        set { generationLock.withLock { _generation = newValue } }
    }
    private var _generation = UUID()
    private let generationLock = NSLock()

    func backend(for command: WireCommand) -> Executor? {
        guard !stopped else { return nil }
        if command.mode == InputMode.dryRun.rawValue { return simulation }
        guard command.mode == config.mode.rawValue,
              config.mode != .drive || config.driveConsent else { return nil }
        return executor
    }

    var queue: [WireCommand] = []
    var inFlight: WireCommand?
    /// Input this session started and has not finished: a command queued or
    /// running, or a key or mouse button still held. Stop clears all of it.
    public var inputUnfinished: Bool { firstText != nil || inFlight != nil || !queue.isEmpty || !executor.held.isEmpty }
    let work = DispatchQueue(label: "letitcook.exec")
    let axWork = DispatchQueue(label: "letitcook.ax")
    var secureInput = SecureFieldMask.liveAX.secureInput
    private var controlsHidden = false
    var readShortcut: (pid_t, AXNode?, TabAction?, () -> Bool) throws -> ShortcutCheck? = ShortcutCheck.init
    var readDestination: (String, ProcessIdentity) -> ShortcutCheck? = ShortcutCheck.init
    public private(set) var live: LiveState?
    private(set) var liveRequest: String?
    /// Only the app opens an input device. A Live connection alone carries no such guarantee.
    public var microphoneOpen: () -> Bool = { false }
    lazy var voice = VoicePlayer()
    var lastState: ClientState?
    private var lastFront: ProcessIdentity?
    private var frontDocument: DocumentWindow?
    private var frontRevision: UInt32 = 0
    private var privateDrive: Bool { config.isPrivate && config.mode == .drive && config.driveConsent && config.ownerToken?.isEmpty == false }
    // Main owns the request and views. Input reads only front and revision, under generationLock.
    private let driveFocus = DriveFocus()
    var identity: (pid_t) -> ProcessIdentity? = ProcessIdentity.of
    var activateDocument: (ProcessIdentity, ProcessIdentity) -> Bool = { origin, target in
        guard origin.pid == getpid() || NSRunningApplication(processIdentifier: origin.pid)?.activationPolicy == .regular,
              let app = NSRunningApplication(processIdentifier: target.pid), app.activationPolicy == .regular,
              ProcessIdentity.of(target.pid) == target, ProcessIdentity.of(origin.pid) == origin,
              Apps.frontmost?.processIdentifier == origin.pid else { return false }
        return app.activate()
    }
    var lastFocus: AXSearch.Focus?
    var lastPassword: InputFocus? {
        didSet {
            if let review = passwordReview, review.field != lastPassword { passwordReview = nil }
        }
    }
    private var passwordReview: (request: ConfirmRequest, field: InputFocus, approvedUntil: Double?)?
    var lastFocusAfter: String?  // the last command run when `lastFocus` was read
    var lastRanCmd: String?  // cmd_id of the last command this client finished
    var seenCmds: SeenCommands
    var readingFocus = false
    var stateTimer: Timer?
    /// The brain answered session.created and, for the brain the app
    /// started, proved it holds the owner token. Until then nothing leaves
    /// this client but session.create, and nothing the brain sends runs.
    var brainVerified = false
    // The stream delegate can revoke sharing before the main queue closes the session.
    private var canTransmit: Bool {
        guard brainVerified else { return false }
        return capturer?.failure.map { $0 == .temporary } ?? true
    }
    var pendingLookup: (id: String, until: ContinuousClock.Instant)?
    private var canPreviewAnswers: Bool {
        overlay != nil && config.ownerToken?.isEmpty == false && !config.capture.includeOwnWindows
    }
    private var answerRequestID: String? {
        didSet {
            if overlay?.model.bubble?.style == .preview { overlay?.model.bubble = nil }
        }
    }
    /// The owner proof the brain must send back (nil: no owner token, any brain).
    var expectedBrainProof: String?

    /// Speaks `say` lines; nil = silent. Replaceable (tests use a fake).
    public var speaker: SpeechEngine?
    private var liveLine: AudioCaption?
    private var liveReply: String? = ""  // nil discards the rest of an interrupted or incomplete reply
    private var captionTick: DispatchWorkItem? { didSet { oldValue?.cancel() } }
    private var voiceRequested: Bool
    // A stream started without voice has no audio clock. Unmuting mid-sentence waits for the next reply.
    private var playVoice: Bool {
        speakLive && voiceRequested && overlay?.model.confirm == nil && (liveLine != nil || liveReply?.isEmpty == true)
    }
    private var captionGeneration = 0

    private func liveCaption() -> AudioCaption {
        if let liveLine { return liveLine }
        let gen = captionGeneration
        let line = AudioCaption { [weak self] part in
            guard let self, gen == self.captionGeneration else { return }
            self.overlay?.model.caption(part)
        }
        liveLine = line
        return line
    }

    func resetLiveCaption(keepText: Bool = false) {
        captionTick = nil
        if !keepText { liveReply = "" }
        captionGeneration &+= 1
        liveLine = nil
        voice.flush()
        if keepText, let text = liveReply, !text.isEmpty { overlay?.model.caption(text) }
        else { overlay?.model.bubble = nil }
    }

    private func transcript(_ event: LiveTranscript) {
        guard live != nil, !stopped else { return }
        if event.role == "user" {
            captionTick = nil
            overlay?.model.transcript(event.text)
            events.liveTranscript(event)
            return
        }
        guard event.role == "agent", overlay?.model.confirm == nil else { return }
        var t = event
        let final = t.final == true, spoken = playVoice
        defer { if final { captionTick = nil; liveLine = nil; liveReply = "" } }
        guard let count = liveReply?.utf8.count else { return }
        let correction = final && t.offset != nil && !t.text.isEmpty
        if t.offset != nil || count > 0 {
            guard config.ownerToken?.isEmpty == false else { return }
            let offset = t.offset ?? -1, limit = 64 * 1024
            guard offset == count, t.text.utf8.count <= (correction ? limit : limit - count),
                  final || !t.text.isEmpty else {
                resetLiveCaption()
                liveReply = nil
                overlay?.model.caption(offset > limit ? "Live reply too long to show in full" : "Incomplete Live reply")
                return
            }
            if !correction {
                liveReply?.append(t.text)
                t.text = liveReply ?? ""
            }
            t.offset = 0  // local consumers receive a complete snapshot
            if t.text.isEmpty { return }  // audio-only turn
        }
        if spoken {
            liveCaption().update(t.text, final: final, extending: t.offset != nil && !correction)
        } else if final || count == 0 || t.offset == nil {
            overlay?.model.caption(t.text)
        } else if captionTick == nil, overlay != nil {
            // First and last words are immediate. Lay out a burst only once per frame.
            let tick = DispatchWorkItem { [weak self] in
                guard let self, let text = self.liveReply else { return }
                self.captionTick = nil
                self.overlay?.model.caption(text)
            }
            captionTick = tick
            DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(33), execute: tick)
        }
        events.liveTranscript(t)
    }

    /// For a drawing at a point: the window under it (the drawing follows it)
    /// and the password fields of the app to check (frames only). Tests
    /// replace it so they never read the real screen.
    public var drawLookup: (_ at: CGPoint, _ pid: pid_t?, _ window: Bool) -> (window: DrawingStore.Window?, fields: [CGRect]) = { p, pid, window in
        let win = window ? DrawOverlayController.window(at: p) : nil
        let owner = pid ?? win?.pid
        return (win, owner.map { SecureFields.rects(pid: $0) } ?? [])
    }

    public convenience init(config: SessionConfig, overlay: OverlayController? = nil) {
        self.init(config: config, overlay: overlay, poster: nil)
    }

    init(config: SessionConfig, overlay: OverlayController? = nil, poster: EventPoster?) {
        self.config = config
        seenCmds = SeenCommands(ordered: config.ownerToken?.isEmpty == false)
        confirmCountdown = config.confirmCountdown
        speakLive = config.speakLive
        voiceRequested = config.speakLive
        self.overlay = overlay
        executor = Executor(mode: config.mode, targetApp: config.targetApp, poster: poster, clock: clock)
        executor.restrictClicksToTarget = config.captureMode.restrictsClicks(targetApp: config.targetApp)
        simulation.targetApp = config.targetApp  // element commands check the target even in dry-run
        connection = BrainConnection(url: config.brainURL)
        history = FrameHistory(staleMs: config.staleMs)
        if config.captureMode == .app {
            executor.boundTarget = { [weak self] in self?.capturer?.bound }
            simulation.boundTarget = executor.boundTarget
        }
        if let s = config.speech { setSpeech(s, key: config.speechKey) }
    }

    /// Swap the voice (Settings > Voice changed): stops the old one first.
    public func setSpeech(_ settings: SpeechSettings?, key: () -> String?) {
        speaker?.stop()
        speaker = settings.flatMap { Speech.make($0, openAIKey: key) }
        let caption: (String) -> Void = { [weak self] text in self?.overlay?.model.caption(text) }
        (speaker as? SystemSpeech)?.caption = caption
        if let cloud = speaker as? OpenAISpeech {
            cloud.caption = caption
            (cloud.fallback as? SystemSpeech)?.caption = caption
            cloud.onError = { [weak self] m in DispatchQueue.main.async { self?.events.log(m) } }
        }
    }

    public func cancelMemoryLookup() { pendingLookup = nil }

    /// Silence now (talk shortcut, Esc). Queued lines are dropped too.
    public func stopSpeaking() {
        discardAudioRetry()
        pendingLookup = nil
        clearPendingInput()
        speaker?.stop()
        let interrupt = live != nil && (liveLine != nil || liveReply?.isEmpty != true)
        resetLiveCaption()
        if interrupt { liveReply = nil }
    }

    /// One Esc: stop talking and wipe the drawings (the brain hears it).
    /// Esc twice still stops everything.
    func escapePressed() {
        stopSpeaking()
        overlay?.model.clearInk()
        overlay?.drawing.store.clear(byUser: true)
    }

    /// What this client tells the brain it can do.
    var capabilities: [String] {
        var c = LetItCook.capabilities
        c += ["point.window", "ax.empty"]
        if config.ownerToken?.isEmpty == false { c += ["point.read", "live.delta", "live.final", "save.json"] }
        if offersSettings {
            c.append("open.settings")
            if canPreviewAnswers { c.append("search.site") }
            if config.mode == .drive { c.append("open.active") }
        }
        if config.ownerToken != nil, config.localRetry != nil { c.append(EventType.speechLocal) }
        if config.ownerToken != nil, events.memoryLookup != nil { c.append(EventType.memoryLookup) }
        if config.ownerToken != nil, events.memoryReview != nil { c.append(EventType.memoryReview) }
        if config.suggestRoutines, config.isPrivate, config.ownerToken?.isEmpty == false {
            c.append("routines")
            if !config.capture.includeOwnWindows { c.append("routines.query") }
        }
        if overlay != nil {
            if canPreviewAnswers { c.append(EventType.answerPreview) }
            if config.isPrivate, config.ownerToken != nil, !config.capture.includeOwnWindows { c.append("search.edit") }
            c.append("draw")
            if config.drawingsVisible && config.captureMode == .screen && !config.isPrivate { c.append("draw.visible") }
        }
        return c
    }

    // MARK: - Lifecycle

    public static let inputRequired = "Drive requires Input Monitoring"
    package static let startCancelled = "Stopped before connecting"
    package static let sharingStopped = "Sharing stopped. Reconnect to share."
    package static let sharingFailed = "Sharing failed. Reconnect to retry."

    func inputUnavailable() {
        guard config.mode == .drive else {
            events.log("input tap unavailable; user takeover detection is off")
            return
        }
        terminate(Self.inputRequired)
    }

    private func terminate(_ reason: String) {
        // Invalidate the worker immediately. Never wait for it inside a tap callback.
        revokeConnection()
        DispatchQueue.main.async { [self] in
            close()
            events.stopMicrophone()
            events.disconnected(reason)
        }
    }

    public func start() {
        guard !stopped else { return }
        if desktop == nil, config.inputTap || config.captureEnabled || config.mode == .drive || config.mode == .background {
            desktop = MacDesktop { [weak self] in self?.terminate(MacDesktop.unavailable) }
        }
        guard onDesktop else { return }
        KeyboardLayout.shared.warmUp()
        connection.onOpen = { [weak self] in self?.opened() }
        connection.onEvent = { [weak self] in self?.handle($0) }
        connection.onMessage = { [weak self] in self?.handle($0) }
        connection.onMedia = { [weak self] m in
            guard let self, self.brainVerified, self.live != nil, m.kind == .voice, self.playVoice, !self.stopped,
                  self.onDesktop else { return }
            self.voice.playLive(m.payload, caption: self.liveCaption())
        }
        connection.onClose = { [weak self] why in
            guard let self, self.onDesktop else { return }
            if self.capturer?.failure != nil || self.captureAttempt > 0 { self.terminate(Self.sharingStopped); return }
            self.events.disconnected(why)
            self.close()
        }
        // Connect only after the takeover tap is installed in drive mode.
        if config.inputTap || config.mode == .drive {
            let t = UserInputTap(clock: clock)
            t.tolerance = config.takeoverTolerance
            t.agentBusy = { [weak self] in self?.acceptsTakeover ?? false }
            t.onDecision = { [weak self] d, _ in
                DispatchQueue.main.async { self?.userInput(d) }
            }
            t.onEscape = { [weak self] in
                DispatchQueue.main.async { self?.escapePressed() }
            }
            tap = t
            t.onUnavailable = { [weak self] in self?.inputUnavailable() }
            if !t.start() {
                inputUnavailable()
                if stopped { return }
            }
        } else {
            events.log("input tap off for this session")
        }
        connection.connect()
        overlay?.model.onStop = { [weak self] in self?.userStop() }
        overlay?.model.onLog = { [weak self] line in self?.events.log(line) }
        overlay?.drawing.store.onEvent = { [weak self] e in
            guard let self, !self.stopped else { return }
            self.send(EventType.drawEvent, e)
        }
        installCrashRelease()
    }

    private func revokeConnection() {
        firstText = nil
        generation = UUID()
        stopped = true
        brainVerified = false
        desktop = nil
        connection.onEvent = nil
        connection.onMedia = nil
        connection.onOpen = nil
        connection.onClose = nil
    }

    public func close() {
        revokeConnection()
        connection.close()
        liveRequest = nil
        live = nil
        stopSpeaking()
        capturer?.stop()
        halt(nack: nil)
        latest = nil
        lastState = nil
        overlay?.model.answerConfirm(false)
        appObservers.forEach { workspace.removeObserver($0) }
        appObservers.removeAll()
        capturing = true  // no more retries
        // Electron apps and browsers asked for their accessibility tree go
        // back as they were: here, not on a capture restart inside the session.
        if capturer != nil { SecureFieldMask.restoreManualAccessibility() }
        tap?.stop()
        stateTimer?.invalidate()
        blankTimer?.invalidate()
    }

    func opened() {
        guard !stopped, onDesktop else { return }
        let displays = Displays.all().map(Displays.info)
        var create = SessionCreate(displays: displays, mode: config.mode, inputBackend: executor.inputBackend, targetApp: config.targetApp,
                                   capture: config.captureMode, confirmations: config.confirmations, capabilities: capabilities)
        create.drive_consent = config.driveConsent
        if let token = config.ownerToken {
            // Prove the token without sending it, and ask the brain to prove it too.
            let nonce = BrainLaunch.newOwnerToken()
            create.owner_nonce = nonce
            create.owner_proof = BrainLaunch.ownerProof(token: token, role: .app, nonce: nonce)
            expectedBrainProof = BrainLaunch.ownerProof(token: token, role: .brain, nonce: nonce)
        }
        let event = WireEnvelope(type: EventType.sessionCreate, ts: clock.now(), data: create)
        guard let text = try? event.encoded() else { terminate("Could not prepare the session."); return }
        connection.send(encoded: text)
        events.log("connected to brain, mode \(config.mode.rawValue)")
        // A listener that never answers session.created gets nothing either;
        // the session ends instead of waiting forever.
        DispatchQueue.main.asyncAfter(deadline: .now() + createdTimeout) { [weak self] in
            guard let self, !self.brainVerified, !self.stopped else { return }
            self.events.log("no session.created in time; closing")
            self.events.disconnected(Self.noAnswer)
            self.close()
        }
    }

    /// How long the brain has to answer session.create.
    var createdTimeout: Double = 10
    public static let noAnswer = "The brain did not answer in time, so nothing was sent to it."

    /// session.created arrived. The brain the app started must prove it holds
    /// the owner token first; anything else listening on its port gets no
    /// frame, no state and no input.
    func created(_ c: SessionCreated) -> Bool {
        if config.ownerToken != nil {
            guard let expected = expectedBrainProof, let proof = c.owner_proof, BrainLaunch.proofsMatch(proof, expected) else {
                events.log("brain did not prove it is the one this app started; closing")
                overlay?.model.showError("Another program answered as the brain")
                events.disconnected(Self.unverifiedBrain)
                close()
                return false
            }
        }
        guard events.authorize(c) else {
            close()
            return false
        }
        brainVerified = true
        supportsRoutines = c.routines == true && capabilities.contains("routines")
        supportsQuery = supportsRoutines && c.routine_query == true && capabilities.contains("routines.query")
        canCancelAudio = c.audio_cancel == true
        if config.captureEnabled {
            startCapture()
        } else if config.blankFrames {
            startBlankFrames()
        }
        stateTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in self?.publishState() }
        return true
    }

    public static let unverifiedBrain = "Another program is answering on the brain's port and could not prove it is the brain Let it Cook started. Nothing was sent to it."

    /// A capturer for this session. A restart (Private mode retry) continues
    /// the numbering: the brain refuses a frame whose seq is not above the
    /// last one it has.
    func newCapturer(replacing old: ScreenCapturer? = nil) -> ScreenCapturer {
        let c = ScreenCapturer(options: old?.options ?? configCapture(), clock: clock)
        c.requiredTarget = old?.originalTarget
        c.seq = lastFrameSeq
        let deliver: (@escaping (ClientSession) -> Void) -> Void = { [weak self, weak c] work in
            DispatchQueue.main.async {
                guard let self, let c, self.capturer === c, !self.stopped else { return }
                work(self)
            }
        }
        c.onFrame = { frame in deliver { $0.sendFrame(frame) } }
        // Even a successful mask can be followed by a failed encode.
        // Only sendFrame can announce that pixels are available again.
        c.onHold = { why, since in
            if let why { deliver { $0.heldFrames(why, since: since) } }
        }
        c.onLog = { line in deliver { $0.events.log(line) } }
        c.onError = { [weak self, weak c] error in
            DispatchQueue.main.async {
                guard let self, let c, self.capturer === c, self.brainVerified else { return }
                self.events.log(error)
                if let reason = c.failure {
                    self.captureEnded(c, reason)
                } else if c.stopped {
                    self.capturing = false
                    self.pauseCapture()
                } else if error == ScreenCapturer.needsAccessibility {
                    self.events.error(ErrorEvent(code: "accessibility", message: error))
                }
            }
        }
        return c
    }

    private var captureAttempt = 0
    var canCapture = { ScreenCapturer.hasPermission }
    var startStream: (ScreenCapturer) async throws -> Void = { try await $0.start() }
    var scheduleCapture: (Double, DispatchWorkItem) -> Void = { delay, retry in
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: retry)
    }

    private func captureEnded(_ source: ScreenCapturer, _ why: ScreenCapturer.Failure) {
        guard capturing else { return }
        capturing = false
        guard why != .user, !stopped else { terminate(Self.sharingStopped); return }
        heldFrames(.captureStopped, since: clock.now())
        captureAttempt += 1
        guard why == .temporary, let delay = ReconnectPolicy().delay(before: captureAttempt),
              !config.isPrivate || source.originalTarget != nil else { terminate(Self.sharingFailed); return }
        scheduleCapture(delay, DispatchWorkItem { [weak self, weak source] in
            guard let self, let source, self.capturer === source, self.brainVerified, !self.stopped,
                  self.connection.isOpen, self.onDesktop else { return }
            if let id = source.originalTarget, ProcessIdentity.of(id.pid) != id {
                self.terminate(Self.sharingFailed)
                return
            }
            guard self.canCapture() else { self.terminate(Self.sharingStopped); return }
            self.startCapture(replacing: source)
        })
    }

    func startCapture(replacing old: ScreenCapturer? = nil) {
        let c = newCapturer(replacing: old)
        capturer = c
        capturing = true
        Task {
            do { try await startStream(c) } catch {
                await MainActor.run {
                    self.captureStartFailed(c, error: error, permitted: self.canCapture())
                }
            }
        }
        watchTargetApp()
    }

    private var lastCaptureFailure: String?

    /// For permission hints only. A valid frame can arrive before macOS
    /// updates its preflight result. Never count a blank demo or a held view.
    public var hasRecentScreenFrame: Bool {
        guard config.captureEnabled, !config.blankFrames, brainVerified, !stopped,
              capturing, capturer?.stopped == false, latest != nil,
              let frame = history.latest, frame.seq == lastFrameSeq, acceptsFrame(frame.seq) else { return false }
        return (0...5).contains(clock.now() - frame.ts)
    }

    /// The socket can be healthy even when capture never produced a frame.
    /// Keep system error text and private app names out of the overlay.
    func captureStartFailed(_ source: ScreenCapturer, error: Error, permitted: Bool) {
        guard capturer === source, !source.stopped else { return }
        let failure = ScreenCapturer.Failure(error)
        if failure == .user || captureAttempt > 0 || (failure == .temporary && permitted) {
            source.interrupted(error)
            return
        }
        let missingGrant = !permitted && !hasRecentScreenFrame
        capturing = false
        if source.bound != nil || latest != nil { source.stop(); pauseCapture() }
        let cause = error as NSError
        let message: String
        if missingGrant {
            message = "Check Screen Recording permission"
        } else if cause.domain == "Let it Cook", cause.code == 2 {
            message = source.options.targetApp == nil ? "Choose an app to share" : "Show the shared app's window"
        } else {
            message = "Screen capture failed. Try reconnecting."
        }
        events.log("capture failed (\(cause.code)): \(message)")
        // Multiple launch and Space notifications can describe one failure.
        guard lastCaptureFailure != message else { return }
        lastCaptureFailure = message
        overlay?.model.showError(message)
        events.error(ErrorEvent(code: "capture_start", message: message))
    }

    /// False when target-app capture refused (app not on screen yet) or the
    /// bound process exited.
    var capturing = false
    var appObservers: [NSObjectProtocol] = []
    var workspace = NSWorkspace.shared.notificationCenter

    /// Private mode: when the target app launches (or relaunches) after the
    /// session started, or the user switches Space, try capture again. Each
    /// start() binds to the new process instance (pid + start time) from scratch.
    func watchTargetApp() {
        guard appObservers.isEmpty else { return }
        let ws = workspace
        if config.mode == .drive || config.captureMode == .screen {
            appObservers.append(ws.addObserver(forName: NSWorkspace.didActivateApplicationNotification, object: nil,
                                               queue: .main) { [weak self] note in
                guard let self, self.brainVerified, !self.stopped, self.framesHeld == nil else { return }
                // Two queued activations may already have returned to the original app.
                if let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication {
                    self.noteFront(app.processIdentifier)
                }
                self.publishState()
            })
        }
        guard config.captureMode == .app, let target = config.targetApp else { return }
        let retry: (Notification) -> Void = { [weak self] note in
            guard let self, !self.stopped, self.connection.isOpen, self.brainVerified,
                  self.captureAttempt == 0, self.capturer?.failure == nil else { return }
            // A fast relaunch can beat the old stream's final callback.
            if self.capturing, let c = self.capturer, !c.stopped,
               c.bound == nil || self.executor.capturedApp != nil { return }
            guard self.onDesktop, let app = ScreenCapturer.targetProcess(target) else { return }
            if let launched = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication,
               launched.processIdentifier != app.processIdentifier { return }
            guard self.canCapture() else { return }
            self.capturer?.stop()
            self.events.log("capture: retrying target app")
            self.startCapture()
        }
        appObservers += [
            ws.addObserver(forName: NSWorkspace.didLaunchApplicationNotification, object: nil, queue: .main, using: retry),
            ws.addObserver(forName: NSWorkspace.activeSpaceDidChangeNotification, object: nil, queue: .main, using: retry),
        ]
    }

    func configCapture() -> CaptureOptions {
        var o = config.capture
        o.targetApp = config.targetApp
        o.mode = config.captureMode
        // Screen mode: the display the user is working on (the pointer's).
        if o.mode == .screen, let d = Displays.containing(Displays.pointer) { o.displayID = d.id }
        return o
    }

    // MARK: - Outgoing

    func send<T: Encodable>(_ type: String, _ payload: T, lookup: Bool = false, id: String = Envelope.newID()) {
        guard brainVerified, onDesktop else { return }
        sendChecked(type, payload, lookup: lookup, id: id)
    }

    /// Frame metadata and command results share their caller's synchronous desktop check.
    private func sendChecked<T: Encodable>(_ type: String, _ payload: T, lookup: Bool = false, id: String = Envelope.newID()) {
        guard canTransmit,
              let text = try? WireEnvelope(type: type, id: id, session: sessionID, ts: clock.now(), data: payload).encoded() else { return }
        if type == EventType.liveStart {
            discardAudioRetry()
            guard brainVerified else { return }
            clearPendingInput()
            liveRequest = id
            voiceRequested = speakLive
        }
        if type == EventType.inputAudioEnd, let take = retryAudio {
            take.id = id
            DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in
                if self?.retryAudio?.id == id { self?.discardAudioRetry() }
            }
        }
        if lookup || type == EventType.selectionAsk, canPreviewAnswers { answerRequestID = id }
        if lookup, config.ownerToken != nil, events.memoryLookup != nil || events.memoryReview != nil {
            pendingLookup = (id, .now + .seconds(30))
        } else if type == EventType.memorySet || type == EventType.liveStart || type == EventType.inputTextAppend {
            pendingLookup = nil
        }
        connection.send(encoded: text)
    }

    private var resumedAt: Double = -.infinity

    public func resumeInput() {
        guard brainVerified else { return }
        cancelFirstText()
        if stopped { resumedAt = clock.now() }
        stopped = false
        tap?.resetKillSwitch()
    }

    /// `replay: true` (History's replay) asks the brain to start it as a
    /// model task: the title may be model text, so it is never remembered.
    public func sendText(_ text: String, replay: Bool = false) {
        sendText([InputTextAppend(text: text, replay: replay ? true : nil)])
    }

    // The brain matches named controls as soon as it receives the request.
    // Wait on the Mac, where neither capture nor AX needs the socket reader.
    private var firstText: (requests: [InputTextAppend], timeout: DispatchWorkItem)? {
        didSet { oldValue?.timeout.cancel() }
    }

    package func sendText(_ requests: [InputTextAppend]) {
        guard !requests.isEmpty, brainVerified else { return }
        resumeInput()
        stopSpeaking()
        if capturer != nil { publishState() }
        beginDriveRequest(recording: false)
        let ready = latest != nil && (config.targetApp == nil || tables.latest != nil)
        if capturing, !stopped, framesHeld == nil, !ready {
            let timeout = DispatchWorkItem { [weak self] in self?.sendFirstText() }
            firstText = (requests, timeout)
            // A request to open the selected app can precede its first window.
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5, execute: timeout)
        } else {
            appendText(requests)
        }
    }

    private func sendFirstText() {
        guard firstText != nil else { return }
        guard capturer?.stopped == false, !config.isPrivate || latest == nil || executor.capturedApp != nil else {
            cancelFirstText()
            return
        }
        publishState()  // a foreground change can withdraw the request
        guard let requests = firstText?.requests, !stopped else { return }
        firstText = nil
        appendText(requests)
    }

    private func cancelFirstText() {
        guard firstText != nil else { return }
        firstText = nil
        events.error(ErrorEvent(code: "stale_text", message: "Request stopped before the first view"))
    }

    private func appendText(_ requests: [InputTextAppend]) {
        for request in requests where !stopped {
            send(EventType.inputTextAppend, request, lookup: request.replay != true)
        }
    }

    var microphoneKind: MediaFrame.Kind {
        live?.audio_kind == MediaFrame.Kind.livePCM16.rawValue ? .livePCM16 : .pcm16
    }

    public func sendAudio(_ chunk: Data, seq: UInt32) {
        guard canTransmit, onDesktop else { return }
        if let take = retryAudio, take.id == nil {
            if live != nil || !chunk.count.isMultiple(of: 2) || chunk.count > MacSpeech.limit - take.pcm.count {
                retryAudio = nil  // never recognize a truncated instruction
            } else { take.pcm.append(chunk) }
        }
        let payload = live != nil && speakLive ? voice.microphone(chunk) : chunk
        connection.send(media: MediaFrame(kind: microphoneKind, ts: clock.now(), seq: seq, payload: payload))
    }

    final class AudioRetry {
        var id: String?
        var pcm = Data()
        var job: Task<Void, Never>?
        deinit { job?.cancel() }
    }
    private(set) var retryAudio: AudioRetry?

    public func beginAudio() {
        discardAudioRetry()
        clearPendingInput()
        beginDriveRequest(recording: true)
        centerScroll = true
        if brainVerified, !stopped, live == nil, config.ownerToken != nil, config.localRetry != nil {
            retryAudio = AudioRetry()
        }
    }

    private func discardAudioRetry() {
        let old = retryAudio
        retryAudio = nil
        if let id = old?.id, old?.job != nil {
            send(EventType.speechResult, ["request_id": id, "text": ""])
        }
    }

    private func localSpeech(_ request: SpeechLocal) {
        let id = request.request_id
        guard let take = retryAudio, take.id == id else {
            if request.retry { send(EventType.speechResult, ["request_id": id, "text": ""]) }
            return
        }
        guard request.retry else { retryAudio = nil; return }
        guard take.job == nil, let recognize = config.localRetry else { return }
        if let model = overlay?.model, model.state == .thinking, model.confirm == nil {
            model.set(state: .thinking, text: "Retrying speech on this Mac")
        }
        take.job = Task { @MainActor [weak self, weak take, data = take.pcm] in
            guard !Task.isCancelled else { return }
            let text = await recognize(data) ?? ""
            guard let self, let take, retryAudio === take, !Task.isCancelled, !stopped, live == nil else { return }
            retryAudio = nil
            send(EventType.speechResult, ["request_id": id, "text": text.unicodeScalars.count <= 2000 ? text : ""])
        }
        take.pcm = Data()
    }

    // A toolbar request can scroll the center. A lost shortcut point never can.
    private typealias Pin = (point: CGPoint, mapping: Mapping, window: AppWindow, owner: ProcessIdentity)
    private var pin: Pin?
    var windowRevision: Int? {
        didSet {
            if windowRevision != oldValue, pin != nil || submitted?.pin != nil { clearPendingInput() }
        }
    }
    private var centerScroll = false
    private typealias SubmittedPoint = (id: String, pin: Pin?, until: ContinuousClock.Instant, seq: UInt32, reading: Bool)
    private var submitted: SubmittedPoint?
    var windowAt: (CGPoint) -> AppWindow? = { AppWindow.at($0) }
    lazy var pointWindows: () -> [AppWindow] = { [includeSelf = config.capture.includeOwnWindows] in
        AppWindow.visible(panels: true).filter { includeSelf || $0.pid != getpid() }
    }

    public func beginPointing(at p: CGPoint = Displays.pointer) {
        clearPendingInput()
        guard !stopped, framesHeld == nil, let map = latest, map.toShot(p.x, p.y) != nil,
              let w = windowAt(p), let owner = ProcessIdentity.of(w.pid) else { return }
        if !canPoint(to: owner) { return }
        pin = (p, map, w, owner)
        overlay?.model.anchor = p
    }

    private func clearPendingInput() {
        answerRequestID = nil
        passwordReview = nil
        cancelFirstText()
        pin = nil
        centerScroll = false
        generationLock.withLock { submitted = nil }
        overlay?.model.anchor = nil
    }

    private func canPoint(to owner: ProcessIdentity) -> Bool {
        (executor.boundTarget == nil && config.targetApp == nil) || executor.keyTarget() == owner
    }

    private var canCancelAudio = false

    /// Discard a partial utterance without asking the service to transcribe it.
    public func cancelAudio() {
        if privateDrive { generationLock.withLock { driveFocus.cancel() } }
        discardAudioRetry()
        pendingLookup = nil
        clearPendingInput()
        if canCancelAudio {
            send(EventType.inputAudioCancel, [String: String]())
        } else {
            // Legacy servers clear their recording on a user interruption.
            send(EventType.inputNack, InputNack(scope: .userInput, cmdIDs: [], released: []))
        }
    }

    public func endAudio(bytes: Int? = nil) {
        struct AudioEnd: Encodable {
            let audio_bytes: Int?
            var pointer: ClientState.Point?
        }
        if capturer != nil { publishState() }
        driveFocus.request?.recording = false
        let id = Envelope.newID()
        var data = AudioEnd(audio_bytes: bytes)
        if let pin, pin.mapping == latest, framesHeld == nil, canPoint(to: pin.owner),
           executor.targetAlive(pin.owner), windowAt(pin.point) == pin.window {
            data.pointer = ClientState.Point(x: pin.point.x, y: pin.point.y)
        }
        let accepted = centerScroll || data.pointer != nil, saved = pin
        clearPendingInput()
        if accepted {
            let seq = history.latest.flatMap { (0...1.5).contains(clock.now() - $0.ts) ? $0.seq : nil } ?? 0
            generationLock.withLock { submitted = (id, saved, .now + .seconds(30), seq, false) }
        }
        send(EventType.inputAudioEnd, data, lookup: true, id: id)
    }

    /// A preview reserves the point for a read. No command can consume it afterwards.
    private func checkPoint(_ q: PointCheck) -> PointResult {
        var reply = PointResult(q.query_id)
        guard var take = generationLock.withLock({ submitted }), take.id == q.point_id else { return reply }
        generationLock.withLock { submitted = nil }
        guard .now < take.until, q.final || !take.reading, q.frame_seq > 0, q.frame_seq == take.seq,
              acceptsFrame(q.frame_seq), history.contains(q.frame_seq), let current = history.latest,
              current.seq == lastFrameSeq, (0...1.5).contains(clock.now() - current.ts),
              let pin = take.pin, let map = latest, map == pin.mapping, let p = map.toShot(pin.point.x, pin.point.y),
              canPoint(to: pin.owner), executor.targetAlive(pin.owner) else { return reply }
        let stack = pointWindows()
        guard stack.first(where: { $0.frame.contains(pin.point) }) == pin.window,
              let box = pin.window.readRegion(at: p, mapping: map, stack: stack) else { return reply }
        if !q.final {
            take.reading = true
            generationLock.withLock { submitted = take }
        }
        reply.pixel = [p.x, p.y]
        reply.region = box
        return reply
    }

    /// Check on the input queue, including between moving and pressing.
    private func acceptsPoint(_ id: String, _ command: Command, mapping: Mapping?) -> Bool {
        guard let request = generationLock.withLock({ submitted }), request.id == id, !request.reading,
              .now < request.until, let mapping, let p = command.point else { return false }
        guard let pin = request.pin else {
            return command.verb == "scroll" && p == (mapping.shotW / 2, mapping.shotH / 2)
        }
        return mapping == pin.mapping && mapping.toShot(pin.point.x, pin.point.y).map { $0 == p } == true
            && canPoint(to: pin.owner) && executor.targetAlive(pin.owner)
            && windowAt(mapping.globalPoint(p.x, p.y)) == pin.window
    }

    public private(set) var supportsRoutines = false
    public private(set) var supportsQuery = false

    // Share only the plan just reviewed. A one-time name prevents a stale
    // registration from running if the new plan fails validation.
    public func runReviewed(_ plan: RoutinePlan, query: String? = nil) {
        guard plan.needsQuery ? supportsQuery && plan.queryTemplate && RoutinePlan.validQuery(query) : query == nil else {
            overlay?.model.showError("Review the search term again")
            return
        }
        guard supportsRoutines, brainVerified, !busy, !planning, !stopped, live == nil, liveRequest == nil,
              BuddyModel.liveInjectedReason(executor.injected) == nil, config.isPrivate, config.targetApp == plan.target,
              config.mode != .guide else {
            overlay?.model.showError("Reconnect to the shared app first")
            return
        }
        let entry = NamedRoutine(name: UUID().uuidString, plan: plan)
        var input = InputTextAppend(text: "run " + entry.name)
        input.routine_only = true
        input.search_term = query
        cancelFirstText()
        send(EventType.routinesSet, ["routines": [entry]])
        send(EventType.inputTextAppend, input)
        send(EventType.routinesSet, ["routines": [NamedRoutine]()])
    }

    public func taskAction(_ type: String, id: String) { send(type, ["task_id": id]) }

    /// Planner context from the local memory ("" clears it on the brain).
    public func setMemory(_ snapshot: MemoryStore.Snapshot) {
        guard brainVerified, config.ownerToken != nil else { return }
        send(EventType.memorySet, snapshot)
    }

    public func setMemory(_ text: String) {
        send(EventType.memorySet, ["text": text.prefixScalars(WireLimits.memoryChars)])  // the brain refuses longer
    }

    /// Ask the brain to type `text` into the focused field. It runs as a
    /// `type` command through the safety gate in the session's mode, and
    /// comes back down as a normal command. False when there is nothing to type.
    @discardableResult
    public func insertAnswer(_ text: String) -> Bool {
        guard let t = AnswerText.forInsert(text) else { return false }
        resumeInput()
        insertPending = true
        send(EventType.answerInsert, ["text": t])
        return true
    }

    /// Set while an Insert waits for its `type` line (the brain refuses an
    /// Insert while anything else runs, so the next `type` is the Insert's).
    var insertPending = false

    /// Tests replace this; the app asks macOS which app is frontmost.
    var targetFrontmostCheck: (() -> Bool)?

    func targetFrontmost() -> Bool {
        if let check = targetFrontmostCheck { return check() }
        guard let pid = executor.appPID else { return false }
        return Apps.frontmost?.processIdentifier == pid
    }

    /// Private mode: Insert types only into the shared app. Background mode
    /// already types into that app's process alone; Drive types into the
    /// frontmost app, so there the shared app must be frontmost. Nil = allowed.
    static func insertRefusal(mode: InputMode, targetApp: String?, targetFrontmost: Bool) -> String? {
        guard let app = targetApp, !app.isEmpty, mode == .drive, !targetFrontmost else { return nil }
        return "off_target_app: Private mode inserts only into \(app); switch to it and try again"
    }

    /// Start the always-on live session (voice + screen). Audio then goes to
    /// the live model continuously via `sendAudio`; no `endAudio` needed.
    public func startLive(provider: String? = nil) {
        guard liveRequest == nil else { return }
        resumeInput()
        send(EventType.liveStart, LiveStart(provider: provider, speak: speakLive))
    }

    public func stopLive() {
        liveRequest = nil
        live = nil
        send(EventType.liveStop, [String: String]())
        resetLiveCaption()
    }

    private func clearControls() {
        tables.removeAll()
        pendingElements = nil
        submittedSearch = nil
        noteDocument(nil)
        lastFocus = nil
        lastPassword = nil
        lastFocusAfter = nil
    }

    // Secure Input can start or end while an AX read is on a worker. A known
    // background target in Private mode cannot own the foreground secret.
    private func hideControls() -> Bool {
        guard secureInput() else { return false }
        guard config.isPrivate, let pid = executor.capturedApp?.pid, let front = executor.frontmostPID(), front > 0 else { return true }
        return front == pid
    }

    @discardableResult private func sharesControls(announce: Bool = true) -> Bool {
        let hidden = hideControls()
        if hidden != controlsHidden {
            controlsHidden = hidden
            generationLock.withLock { viewRevision &+= 1 }
            clearControls()
            if announce, !stopped, canTransmit, desktop?.available() != false { reportState(share: !hidden) }
        }
        return !hidden
    }

    func answerAX(_ q: AXQuery) {
        // A session with a target app answers about that target only (in
        // Private mode, the process the capture is bound to); the query's own
        // `app` is ignored.
        let target = config.targetApp ?? q.app
        let bound = executor.capturedApp
        let mapping = latest
        let t0 = Date()
        let empty = AXResult(queryID: q.query_id, app: nil, elements: [])
        if stopped || framesHeld != nil || capturer?.failure != nil || !sharesControls() || config.captureMode == .app && (bound == nil || mapping == nil) {
            send(EventType.axResult, empty)
            events.axQuery(q, 0, 0)
            return
        }
        let revision = viewRevision
        axWork.async { [weak self] in
            let app = AXSearch.app(target: target, bound: bound)
            let (name, els) = AXSearch.elements(of: app, mapping: mapping)
            let wins = AXSearch.windowRects(of: app, mapping: mapping)
            DispatchQueue.main.async {
                guard let self else { return }
                let answer = self.sharesControls() && self.viewRevision == revision && !self.stopped
                    && self.capturer?.failure == nil && self.executor.capturedApp == bound
                    ? AXResult(queryID: q.query_id, app: name, elements: els, windows: wins,
                               frame: mapping.map { [$0.shotW, $0.shotH] })
                    : empty
                self.send(EventType.axResult, answer)
                self.events.axQuery(q, answer.elements.count, Date().timeIntervalSince(t0) * 1000)
            }
        }
    }

    var blankTimer: Timer?

    /// Gray frames shaped like the main display (no pixels from the screen).
    /// With no active display (screen locked and asleep, or a headless
    /// machine) they take a fixed 1440 x 900 point shape instead.
    func startBlankFrames() {
        let display = Displays.all().first
            ?? DisplayGeometry(id: CGMainDisplayID(), x: 0, y: 0, widthPt: 1440, heightPt: 900, scale: 2)
        let map = Displays.mapping(for: display)
        guard let jpeg = Self.grayJPEG(width: map.shotW, height: map.shotH) else { return }
        var seq: UInt32 = 0
        let tick = { [weak self] in
            guard let self, !self.stopped else { return }
            seq &+= 1
            self.sendFrame(CapturedFrame(jpeg: jpeg, seq: seq, ts: self.clock.now(), width: map.shotW, height: map.shotH,
                                         display: display))
        }
        tick()
        blankTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { _ in tick() }
    }

    static func grayJPEG(width: Int, height: Int) -> Data? {
        guard width > 0, height > 0,
              let ctx = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        ctx.setFillColor(CGColor(gray: 0.85, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
        guard let img = ctx.makeImage() else { return nil }
        return NSBitmapImageRep(cgImage: img).representation(using: .jpeg, properties: [.compressionFactor: 0.7])
    }

    func sendFrame(_ f: CapturedFrame) {
        guard capturer?.stopped != true else { cancelFirstText(); return }
        guard connection.isOpen, brainVerified, !stopped, f.seq > lastFrameSeq,
              (f.captured ?? f.ts) >= resumedAt, onDesktop else { return }
        lastCaptureFailure = nil
        lastFrameSeq = f.seq
        // A frame goes out: whatever held frames before (even a capture that
        // was restarted while holding) is over.
        if framesHeld != nil { heldFrames(nil, since: 0) }
        guard !stopped else { return }
        connection.send(media: MediaFrame(kind: .jpeg, ts: f.ts, seq: f.seq, payload: f.jpeg))
        captureAttempt = 0
        sendChecked(EventType.mediaFrameMeta, f.meta)
        rememberFrame(f)
        events.frame(f)
        refreshElements(seq: f.seq, mapping: f.mapping)
        if config.targetApp == nil { sendFirstText() }
    }

    func rememberFrame(_ f: CapturedFrame) {
        windowRevision = f.windowRevision
        latest = f.mapping
        let pid = privateDrive ? executor.frontmostPID() : nil
        generationLock.withLock {
            if privateDrive {
                driveFocus.observe(pid, now: clock.now())
                driveFocus.record(f)
            }
            history.record(seq: f.seq, ts: f.ts, changedRect: f.changedRect)
        }
    }

    // MARK: element tables (ax.elements)

    var tables = ElementTableStore<AXNode>()
    var submittedSearch: (id: String, ref: WireCommand.ElementRef)?
    var readingElements = false
    var pendingElements: (seq: UInt32, mapping: Mapping)?
    public private(set) var elementReads: [Double] = []  // ms per table read, for logs and benches

    /// After each frame, read the target app's element table for it and send
    /// it when it changed (else a short `unchanged` note, so the brain knows
    /// the table it has still holds for this frame). Only with a target app:
    /// the table holds that app's elements and nothing else (in Private mode,
    /// of the process instance the capture is bound to). One read at a time;
    /// the newest frame waiting goes next.
    func refreshElements(seq: UInt32, mapping: Mapping) {
        guard config.targetApp != nil, !stopped else { return }
        let bound = executor.capturedApp
        if config.isPrivate && bound == nil { return }
        guard sharesControls() else { return publishTable(seq: seq, mapping: mapping, entries: [], truncated: true) }
        if readingElements {
            pendingElements = (seq, mapping)
            return
        }
        readingElements = true
        let target = config.targetApp, revision = viewRevision
        let verifyButtons = config.isPrivate && config.ownerToken?.isEmpty == false
        axWork.async { [weak self] in
            let t0 = Date()
            let app = AXSearch.app(target: target, bound: bound)
            let (entries, truncated) = ElementReader.table(of: app, mapping: mapping, verifyButtons: verifyButtons)
            let ms = Date().timeIntervalSince(t0) * 1000
            DispatchQueue.main.async {
                guard let self else { return }
                self.readingElements = false
                self.elementReads.append(ms)
                if self.elementReads.count > 200 { self.elementReads.removeFirst(100) }
                if self.executor.capturedApp == bound {
                    self.publishTable(seq: seq, mapping: mapping, entries: entries, truncated: truncated, revision: revision)
                }
                if let next = self.pendingElements {
                    self.pendingElements = nil
                    self.refreshElements(seq: next.seq, mapping: next.mapping)
                }
            }
        }
    }

    func publishTable(seq: UInt32, mapping: Mapping, entries: [ElementEntry<AXNode>], truncated: Bool, revision: Int? = nil) {
        guard connection.isOpen, !stopped, mapping == latest, acceptsFrame(seq), history.contains(seq) else { return }
        defer { if seq == lastFrameSeq { sendFirstText() } }
        let size = [mapping.shotW, mapping.shotH]
        if !sharesControls() || revision.map({ $0 != viewRevision }) == true {
            let id = tables.add([], truncated: true)
            send(EventType.axElements, AXElements(table: id, frameSeq: seq, frame: size, elements: [], truncated: true))
            return
        }
        if let search = submittedSearch, !tables.followsSearch(search.ref, in: entries, sameRef: ==) {
            // Revoke the previous receipt even when every visible row still matches.
            submittedSearch = nil
        } else if let id = tables.matching(entries, truncated: truncated, sameRef: ==) {
            send(EventType.axElements, AXElements(table: id, frameSeq: seq, frame: size, elements: nil, unchanged: true))
            return
        }
        let id = tables.add(entries, truncated: truncated)
        var data = AXElements(table: id, frameSeq: seq, frame: size, elements: entries.map(\.info),
                              truncated: truncated ? true : nil)
        data.after_search = submittedSearch?.id
        send(EventType.axElements, data)
    }

    /// The frontmost app name the brain may see (it goes into the planner's
    /// context): in Private mode only the target's own name, never another
    /// app's; on the whole screen, whichever app is in front.
    static func reportedFrontmost(name: String?, pid: pid_t?, hasTarget: Bool, targetPID: pid_t?) -> String? {
        guard hasTarget else { return name }
        guard let pid, let targetPID, pid == targetPID else { return nil }
        return name
    }

    /// The front app's bundle id for client.state, only while a key line
    /// would go to that same app (`keysPID`: `Executor.targetPID(at: nil)`).
    /// In Background mode keys go to the app last acted on, which need not be
    /// in front: a Return for a chat window behind must not borrow the
    /// exemption of the editor in front. Unknown or over 255 characters: nil.
    static func reportedBundle(_ bundle: String?, frontPID: pid_t?, keysPID: pid_t?) -> String? {
        guard let bundle, bundle.count <= 255, let frontPID, let keysPID, frontPID == keysPID else { return nil }
        return bundle
    }

    /// A shared screen is unavailable until a new frame goes out.
    var framesHeld: (why: SecureFieldMask.Hold, since: Double)?
    /// The last frame seq sent this session, across capture restarts.
    var lastFrameSeq: UInt32 = 0
    private var heldThrough: UInt32?

    /// Frames are numbered monotonically in this session, including restarts.
    func acceptsFrame(_ seq: UInt32?) -> Bool {
        guard capturer?.failure == nil else { return false }
        guard let heldThrough else { return true }
        guard framesHeld == nil, let seq else { return false }
        return seq > heldThrough && seq <= lastFrameSeq
    }

    private func pauseCapture() {
        cancelFirstText()
        // Before the first frame, the selected app may still need to launch.
        if lastFrameSeq > 0 { heldFrames(.captureStopped, since: clock.now()) }
    }

    func heldFrames(_ why: SecureFieldMask.Hold?, since: Double) {
        guard why != framesHeld?.why else { return }
        if why != nil && framesHeld == nil {
            discardAudioRetry()
            heldThrough = lastFrameSeq
            latest = nil
            if inputUnfinished { halt(nack: .userInput) }
        }
        framesHeld = why.map { ($0, since) }
        lastState = nil
        publishState(force: true)  // revoke the screen before any confirmation reply
        if let why {
            events.log("frames held for \(Int(clock.now() - since)) s: \(why.rawValue)")
            overlay?.model.answerConfirm(false)
            if !stopped && why != .movingDisplay { overlay?.model.showError(why.overlayText) }
        } else {
            events.log("frames flow again")
        }
    }

    private var trackBackgroundKeys: Bool {
        config.mode == .background && config.captureMode == .screen && config.targetApp == nil
    }

    private var offersSettings: Bool {
        config.ownerToken?.isEmpty == false && live == nil && liveRequest == nil && config.targetApp == nil && config.captureMode == .screen
            && (config.mode == .dryRun || config.mode == .background || config.mode == .drive && config.driveConsent)
    }

    private var offersMenus: Bool { offersSettings && config.mode != .dryRun }
    private var canReviewSite: Bool { brainVerified && offersSettings && canPreviewAnswers && sharesControls() }

    private func beginDriveRequest(recording: Bool) {
        work.async { [executor] in executor.clearTextTarget() }
        guard privateDrive else { return }
        generationLock.withLock { driveFocus.cancel() }
        guard brainVerified, !stopped, framesHeld == nil, let target = executor.capturedApp,
              let pid = executor.frontmostPID(), pid != target.pid, let origin = identity(pid) else { return }
        let now = clock.now()
        generationLock.withLock { driveFocus.observe(pid, now: now) }
        driveFocus.request = (origin, target, now + 30, recording)
    }

    func noteFront(_ pid: pid_t?) {
        if privateDrive { generationLock.withLock { driveFocus.observe(pid, now: clock.now()) } }
        let visible = config.captureMode == .app ? executor.capturedApp.flatMap { $0.pid == pid ? $0 : nil }
            : pid.flatMap(ProcessIdentity.of)
        guard lastFront != visible else { return }
        lastFront = visible
        invalidateFront()
    }

    private func invalidateFront() {
        lastPassword = nil
        if firstText != nil, config.targetApp == nil || (config.mode == .drive && frontRevision != 0) {
            cancelFirstText()
            overlay?.model.showError("Front app changed. Try again.")
        }
        generationLock.withLock { frontRevision &+= 1 }
        frontDocument = nil
        if config.targetApp == nil {
            lastFocus = nil
            lastFocusAfter = nil
        }
    }

    func noteDocument(_ document: DocumentWindow?) {
        if let old = frontDocument, document != old { invalidateFront() }
        frontDocument = document
    }

    func publishState(force: Bool = false) {
        guard canTransmit, onDesktop, force || (!busy && !stopped) else { return }
        reportState()
    }

    private func reportState(share known: Bool? = nil) {
        if let until = passwordReview?.approvedUntil, clock.now() > until { passwordReview = nil }
        let share = known ?? sharesControls(announce: false), controls = viewRevision
        noteFront(framesHeld == nil ? executor.frontmostPID() : nil)
        let front = lastFront.flatMap { NSRunningApplication(processIdentifier: $0.pid) }
        let p = framesHeld == nil ? Displays.pointer : .zero
        let bound = executor.capturedApp
        let restricted = config.captureMode == .app
        let keysPID = restricted ? bound?.pid : executor.targetPID(at: nil)
        let keysFront: Bool? = trackBackgroundKeys ? lastFront != nil && lastFront?.pid == keysPID : nil
        if let prior = lastState?.keys_front, prior != keysFront { invalidateFront() }
        let canRead = keysFront != false && (!restricted || (bound != nil && latest != nil))
        let frontName = Self.reportedFrontmost(name: front?.localizedName, pid: front?.processIdentifier,
                                               hasTarget: restricted, targetPID: bound?.pid)
        // What Space or Return would press, for the brain's safety gate: read
        // only from the app AX may read (the target, else the frontmost app),
        // off the main thread so an app that hangs cannot stall the client;
        // the next report carries it.
        // Each read carries the last command that had run when it started
        // (`after_cmd`): the brain discards a read that a later focus-moving
        // command may have made stale, however late the read arrives.
        if canRead, !readingFocus, framesHeld == nil, AXPermission.trusted {
            readingFocus = true
            let app = config.targetApp == nil ? (front?.processIdentifier == executor.ownPID ? nil : front)
                : AXSearch.app(target: config.targetApp, bound: bound)
            let after = lastRanCmd, seq = lastFrameSeq, revision = frontRevision
            let checkMenu = offersMenus
            DispatchQueue.global(qos: .utility).async { [weak self] in
                let document = checkMenu && DocumentMenu.apps.contains(app?.bundleURL?.path ?? "")
                let f = AXSearch.focus(of: app, document: document, passwordOnly: !share)
                DispatchQueue.main.async {
                    guard let self else { return }
                    self.readingFocus = false
                    guard self.sharesControls() == share, self.viewRevision == controls else { return }
                    guard self.acceptsFrame(seq), self.history.contains(seq), self.executor.capturedApp == bound,
                          self.config.targetApp != nil || revision == self.frontRevision else { return }
                    self.noteDocument(f?.window)
                    self.lastFocus = f?.info
                    self.lastPassword = f?.password
                    self.lastFocusAfter = after
                }
            }
        }
        let focus = canRead ? lastFocus : nil
        var s = ClientState(held: executor.held.names, frontmostApp: frontName, pointerX: p.x.rounded(), pointerY: p.y.rounded(),
                            axFocus: focus.map { ($0.role, $0.title) }, focusContext: focus?.context,
                            focusAfterCmd: canRead ? lastFocusAfter : nil)
        // Its bundle id under the same rule, and only while keys go to it:
        // the safety gate lets Return in a text area run only in a short list
        // of editor apps it names.
        s.frontmost_bundle = Self.reportedBundle(
            Self.reportedFrontmost(name: front?.bundleIdentifier, pid: front?.processIdentifier,
                                   hasTarget: restricted, targetPID: bound?.pid),
            frontPID: front?.processIdentifier, keysPID: keysPID)
        s.keys_front = keysFront
        if !share { s.controls_hidden = true }
        s.drive_consent = config.driveConsent
        if let frontDocument, offersMenus, share, canRead, lastFront != nil {
            s.find_menu = true
            if frontDocument.file != nil { s.save_menu = true }
        }
        s.frames_held = framesHeld?.why.rawValue
        if config.mode == .drive || trackBackgroundKeys, lastFront != nil { s.front_revision = frontRevision }
        s.frames_held_since = framesHeld?.since
        // Only on change, and the pointer only coarsely, to keep traffic low.
        var coarse = s
        coarse.pointer = .init(x: (p.x / 50).rounded() * 50, y: (p.y / 50).rounded() * 50)
        guard coarse != lastState else { return }
        lastState = coarse
        sendChecked(EventType.clientState, s)
    }

    // MARK: - Incoming

    /// The public raw-event hook and in-process clients use the same validation.
    func handle(_ env: Envelope) {
        if let message = try? JSONDecoder().decode(BrainEvent.self, from: JSONEncoder().encode(env)) { handle(message) }
    }

    private func handle(_ env: BrainEvent) {
        if let c = env.payload as? SessionCreated {
            guard !stopped, !brainVerified, !c.session.isEmpty, env.session == c.session,
                  onDesktop, created(c) else { return }
            sessionID = c.session
            seenCmds.reset()
            events.connected(c)
            return
        }
        // A late event must not reserve a command ID or update another task.
        guard canTransmit, env.session == sessionID else { return }
        // Commands check the desktop again in pump(), including delayed lines from the same batch.
        guard (env.type == EventType.commands && inFlight == nil) || onDesktop else { return }
        switch env.payload {
        case let q as PointCheck:
            if !stopped, config.ownerToken?.isEmpty == false, live == nil, sessionID != nil { send(EventType.pointResult, checkPoint(q)) }
        case let message as SpeechLocal:
            if !stopped, config.ownerToken != nil, config.localRetry != nil, live == nil { localSpeech(message) }
        case let l as LabelUpdated:
            // The first response can take seconds. A confirmation
            // is waiting for the user to click or type.
            if planning, l.label == "Paused" || l.label == "Listening" { answerRequestID = nil }
            planning = l.label == "Thinking" || l.label == "Working"
            if l.label == "Paused" { cancelFirstText() }
            if l.label == "Paused" || l.label == "Listening" {
                takeoverPending = false
                halt(nack: nil)
            }
            // Keep the protocol label above for cleanup and below for observers.
            let idle = l.label == AgentLabel.listening.rawValue && !microphoneOpen()
            // Release input immediately, even while the summary or error stays visible.
            if idle, let detail = l.detail, !detail.isEmpty {
                overlay?.model.set(state: .done, text: CompanionNotice.fit(detail, limit: 28))
            } else if !idle || overlay?.model.state != .error {
                overlay?.model.setLabel(idle ? AgentLabel.idle.rawValue : l.label, detail: l.detail)
            }
            events.label(l)
        case let c as CommandsEvent:
            guard !takeoverPending else { return }
            for var cmd in c.cmds {
                guard seenCmds.take(cmd.cmd_id) else { events.log("cmd \(cmd.cmd_id): delivered again, not run"); continue }
                if cmd.frame_seq == nil { cmd.frame_seq = c.frame_seq }
                queue.append(cmd)
            }
            pump()
        case let s as SafetyEvent:
            if env.type == EventType.safetyStarted { preview(s) }
            events.safety(s, env.type == EventType.safetyFinished)
            // Blocked, or allowed and then not sent after all (stale target,
            // repeat guard): no click comes, so the pointer goes back now.
            if s.outcome == "block" || s.withdrawn == true { overlay?.model.finishPreview(s.cmd_id, ok: false) }
            if s.outcome == "block" { overlay?.model.showError(s.reason ?? "Blocked for safety") }  // showError fits it in 40
        case let r as ConfirmRequest:
            if !takeoverPending { confirm(r) }
        case let i as InkDraw: if !stopped { ink(i) }
        case is MemoryLookup, is MemoryReview:
            guard !stopped, config.ownerToken != nil, live == nil, let pending = pendingLookup, .now < pending.until else { return }
            if let review = env.payload as? MemoryReview, review.request_id == pending.id,
               MemoryStore.isNameStatement(review.statement) {
                pendingLookup = nil
                events.memoryReview?(review.statement)
            } else if let lookup = env.payload as? MemoryLookup, lookup.request_id == pending.id {
                pendingLookup = nil
                events.memoryLookup?(lookup.slot)
            }
        case let p as AnswerPreview:
            guard planning, !stopped, !takeoverPending, live == nil, liveRequest == nil, !microphoneOpen(),
                  p.request_id == answerRequestID, (1...192).contains(p.text.unicodeScalars.count) else { return }
            overlay?.model.previewAnswer(p.text)
        case let s as SayEvent where env.type == EventType.selectionAnswer:
            guard !stopped, config.ownerToken?.isEmpty == false, sessionID != nil, live == nil, liveRequest == nil else { return }
            answerRequestID = nil
            overlay?.model.say(s.text)
            events.selectionAnswer(s.text)
        case let s as SayEvent: say(s.text)
        case let t as TaskUpdated:
            if t.state == "stopped" || t.state == "done" {
                submittedSearch = nil
                work.async { [executor] in executor.clearTextTarget() }
            }
            if t.runState == "done", let m = overlay?.model, m.state != .error, m.labelText == m.state.word {
                m.set(state: .done)
            }
            events.task(t)
        case let q as AXQuery: answerAX(q)
        case let l as LiveState:
            if let id = l.request_id, id != liveRequest { return }
            if l.on && (stopped || live != nil) { return }  // never reset the microphone mid-stream
            if !l.on { liveRequest = nil }
            live = l.on ? l : nil
            if !l.on { resetLiveCaption() }
            if let model = overlay?.model, model.confirm == nil {
                if let e = l.error { model.showError(e) }
                else if l.on || model.state != .error { model.set(state: l.on && microphoneOpen() ? .listening : .idle) }
            }
            events.liveState(l)
        case let t as LiveTranscript: transcript(t)
        case let a as LiveActivity:
            guard live != nil, !stopped else { return }
            if a.interrupted == true || (a.who == "user" && a.active) { resetLiveCaption() }
            if a.who == "user", a.active, !busy, microphoneOpen(), overlay?.model.confirm == nil {
                overlay?.model.set(state: .listening)
            }
            events.liveActivity(a)
        case let c as ClockReport: events.clock(c)
        case let e as ErrorEvent:
            answerRequestID = nil
            if e.code == "insert" || e.code == "bad_event" { insertPending = false }  // that Insert will not come down
            // A plain line that fits; the app puts the whole reason in the answer card.
            overlay?.model.showError(CompanionNotice.error(code: e.code, message: e.message).short)
            events.error(e)
        default: events.log("unhandled event \(env.type)")
        }
    }

    /// Preview only a point we could still act on. A repeated safety event
    /// must not restart a command's flight or undo its acknowledgement.
    func preview(_ s: SafetyEvent) {
        guard !takeoverPending, !stopped, config.flyToTargets, let o = overlay, let t = s.target, let m = latest,
              t.x >= 0, t.y >= 0, t.x < Double(m.shotW), t.y < Double(m.shotH),
              t.display == nil || t.display == m.display.id, !seenCmds.contains(s.cmd_id), acceptsFrame(s.frame_seq),
              !history.isStale(seq: s.frame_seq, now: clock.now(), point: (Int(t.x), Int(t.y))) else { return }
        let g = m.toGlobal(t.x, t.y)
        o.model.preview(to: CGPoint(x: g.x, y: g.y), id: s.cmd_id)
    }

    /// The pill waits the shorter of the brain's countdown and Settings.
    /// A missing or nonsense value falls back to the 10 s cap.
    static func confirmWait(requested: Double, limit: Double) -> Double {
        let cap = limit.isFinite && limit > 0 ? limit : 10
        let asked = requested.isFinite && requested > 0 ? requested : cap
        return min(asked, cap)
    }

    // Never show or announce password text. A single review cannot span fields
    // or hold down a key that could keep typing after the field changes.
    static func passwordPrompt(_ line: String) -> String? {
        switch CommandParser.parse(line)?.command {
        case .type(let text) where text.rangeOfCharacter(from: .controlCharacters.union(.newlines)) == nil:
            return "Type \(text.count) characters into this password field"
        case .press(let keys):
            if keys == ["return"] { return "Press Return in this password field (may submit)" }
            if keys == ["space"] { return "Type a space into this password field" }
            if keys.count == 1 && keys[0].count == 1 { return "Type one key into this password field" }
            if keys.count == 2 && keys.contains("v") && Keys.flags(for: keys) == Keys.flags(for: ["cmd"]) {
                return "Paste into this password field"
            }
            return nil
        default: return nil
        }
    }

    func confirm(_ r: ConfirmRequest) {
        if live != nil { resetLiveCaption() }
        passwordReview = nil
        if r.password_line != nil { sharesControls() }
        let prompt = r.password_line.flatMap(Self.passwordPrompt)
        let site = r.search_host != nil
        guard framesHeld == nil, !stopped,
              !site || (r.cmd_id == nil && r.password_line == nil && canReviewSite
                  && ["www.google.com", "www.youtube.com", "github.com", "en.wikipedia.org", "zh.wikipedia.org"].contains(r.search_host ?? "")),
              r.password_line == nil || (prompt != nil && lastPassword != nil && r.cmd_id != nil && overlay != nil) else {
            send(EventType.confirmReply, ConfirmReply(confirmID: r.confirm_id, approved: false))
            return
        }
        if let o = overlay {
            if r.password_line != nil, let field = lastPassword { passwordReview = (r, field, nil) }
            o.model.onConfirm = { [weak self, expected = r.confirm_id, password = r.password_line != nil] id, ok in
                guard let self, id == expected else { return }
                if password { self.sharesControls() }
                let approved = ok && (!password || self.passwordReview?.request.confirm_id == id)
                    && (!site || self.canReviewSite)
                if approved { self.passwordReview?.approvedUntil = self.clock.now() + 3 }
                else { self.passwordReview = nil }
                self.send(EventType.confirmReply, ConfirmReply(confirmID: id, approved: approved))
            }
            let editable = r.cmd_id == nil && brainVerified && (site || capabilities.contains("search.edit"))
            o.model.onSearchEdit = { [weak self, expected = r.confirm_id] id, term in
                guard let self, editable, !self.stopped, id == expected else { return }
                let correction = site && !self.canReviewSite ? nil : term
                self.send(EventType.confirmReply, ConfirmReply(confirmID: id, approved: false, correction: correction))
            }
            o.model.requestConfirm(id: r.confirm_id, summary: prompt ?? r.summary,
                                   countdown: Self.confirmWait(requested: r.countdown_s, limit: confirmCountdown),
                                   searchTerm: editable ? r.search_term : nil)
        } else {
            let ok = config.autoConfirm ?? false
            events.log("confirmation \(ok ? "approved" : "denied") by --confirm policy")
            send(EventType.confirmReply, ConfirmReply(confirmID: r.confirm_id, approved: ok))
        }
    }

    func ink(_ i: InkDraw) {
        guard let o = overlay, let m = latest else { return }
        let x = i.params["x"]?.double ?? 0, y = i.params["y"]?.double ?? 0
        let w = i.params["w"]?.double ?? i.params["r"].map { ($0.double ?? 10) * 2 } ?? 40
        let h = i.params["h"]?.double ?? w
        let a = m.toGlobal(x, y), b = m.toGlobal(x + w, y + h)
        let color = Theme.Palette.canopy
        o.model.draw(.init(shape: i.shape, rect: CGRect(x: a.x, y: a.y, width: b.x - a.x, height: b.y - a.y), color: color,
                           until: BuddyModel.now + Double(i.ttl_ms ?? 1200) / 1000, text: i.params["text"]?.string,
                           clip: inkClip(m)))
    }

    /// A `say` line: the bubble, and the voice unless Live is talking itself.
    func say(_ text: String) {
        guard !stopped else { return }
        answerRequestID = nil
        captionTick = nil
        if live == nil, let speaker {
            speaker.speak(text)
        } else {
            overlay?.model.say(text)
        }
        events.say(text)
    }

    /// Where ink may land: the target app's windows (the process the capture
    /// is bound to), else the frame's area. Global points.
    func inkClip(_ m: Mapping?) -> [CGRect]? {
        if config.captureMode == .app {
            guard let pid = executor.appPID else { return [] }
            return ScreenCapturer.windowBounds(pid: pid).map { CGRect(x: $0.x, y: $0.y, width: $0.w, height: $0.h) }
        }
        return m.map { [Self.area($0)] }
    }

    static func area(_ m: Mapping) -> CGRect { m.display.bounds }

    /// Point and draw lines: what they show, in global points (pure, testable).
    /// `area`: the element's frame for `#N` lines; `bounds`: its display.
    static func mark(for c: Command, mapping m: Mapping?, area: CGRect? = nil, at center: CGPoint? = nil,
                     bounds: CGRect? = nil) -> GuideMark? {
        switch c {
        case .pointAt(let x, let y, let label):
            guard let p = m?.globalPoint(x, y) else { return nil }
            return GuideMark(kind: "point", point: p, rect: CGRect(origin: p, size: .zero), label: label)
        case .pointElement(_, let label):
            guard let p = center else { return nil }
            return GuideMark(kind: "point", point: p, rect: area ?? CGRect(origin: p, size: .zero), label: label)
        case .draw(let d):
            guard let place = DrawGeometry.place(d, mapping: m, element: d.element != nil ? area : nil, bounds: bounds) else {
                return d.shape == .answer || d.shape == .erase ? GuideMark(kind: d.shape.rawValue, label: d.text ?? d.id) : nil
            }
            let point = d.shape == .arrow || d.shape == .line ? place.points.last : place.anchor
            return GuideMark(kind: d.shape.rawValue, point: point, rect: place.rect, label: d.text)
        case .clearInk:
            return GuideMark(kind: "clear")
        default:
            return nil
        }
    }

    /// Show a point or `clear`. The overlay flies, the real pointer never moves.
    /// Draw lines go through `runDraw`, which can refuse them.
    func show(_ c: Command, mapping: Mapping?, outcome out: ExecOutcome) {
        guard let mark = Self.mark(for: c, mapping: mapping, area: out.area, at: out.cursor) else { return }
        events.guide(mark)
        guard let o = overlay else { return }
        let store = o.drawing.store
        let now = BuddyModel.now
        switch mark.kind {
        case "clear":
            o.model.clearInk()
            store.clear(byUser: false)
        case "point":
            guard let p = mark.point else { return }
            o.model.point(to: p)
            var below = p.y + 34  // under the companion, which lands on the point
            if let r = mark.rect, r.width > 2, r.height > 2 {  // an element: outline it too
                try? store.add(DrawItem(spec: DrawSpec(shape: .box), place: DrawPlacement(rect: r.insetBy(dx: -4, dy: -4)), start: now))
                below = max(below, r.maxY + 8)
            }
            if let label = mark.label, !label.isEmpty {
                try? store.add(DrawItem(spec: DrawSpec(shape: .label, text: label),
                                        place: DrawPlacement(rect: CGRect(origin: p, size: .zero), anchor: CGPoint(x: p.x, y: below)),
                                        start: now))
            }
        default:
            break
        }
    }

    /// A draw line: place it, check it (drawing paused, password fields,
    /// limits), show it, then acknowledge. A refusal is an ordinary error
    /// (draw_secure_field, draw_limit, draw_paused); the brain only tells the
    /// model, the run goes on.
    func runDraw(_ cmd: WireCommand, _ spec: DrawSpec, mapping: Mapping?, element: (node: AXNode, frame: CGRect)?, ticket: UUID) {
        func done(_ out: ExecOutcome) { if generation == ticket { finish(cmd, out) } }
        guard let o = overlay else {
            return done(ExecOutcome(ok: true, via: "overlay", postedAt: clock.now()))
        }
        let store = o.drawing.store
        if spec.shape == .erase {
            if let name = spec.id {
                store.erase(name: name)
            } else if let place = DrawGeometry.place(spec, mapping: mapping) {
                store.erase(touching: place.rect)
            }
            events.guide(GuideMark(kind: "erase", label: spec.id))
            return done(ExecOutcome(ok: true, via: "overlay", postedAt: clock.now()))
        }
        let pointer = Displays.pointer
        let displays = Displays.all()
        var guess = pointer
        if let e = element {
            guess = CGPoint(x: e.frame.midX, y: e.frame.midY)
        } else if let m = mapping, spec.nums.count >= 2 {
            guess = m.globalPoint(spec.nums[0], spec.nums[1])
        }
        let bounds = OverlayGeometry.display(for: guess, in: displays).map(OverlayGeometry.frame(of:))
        let placed = DrawGeometry.place(spec, mapping: mapping, element: element?.frame, bounds: bounds)
            ?? (spec.shape == .answer ? DrawPlacement(rect: CGRect(origin: pointer, size: .zero), anchor: pointer) : nil)
        guard let place = placed else {
            return done(.refused("no_frame_mapping"))
        }
        if store.paused {
            return done(.refused("draw_paused: the user turned drawing off"))
        }
        let free = spec.shape == .answer && spec.nums.isEmpty && element == nil
        let revision = viewRevision
        let bound = executor.capturedApp
        if config.captureMode == .app && bound == nil { done(.staleTarget); return }
        let center = CGPoint(x: place.rect.midX, y: place.rect.midY)
        axWork.async { [weak self] in
            // The window it sits on (it follows that window), and that app's
            // password fields: frames only, never values, never sent.
            guard let self else { return }
            let pid = bound?.pid ?? self.executor.appPID ?? element?.node.pid
            let found = free ? (window: nil, fields: []) : self.drawLookup(center, pid, element == nil)
            let win = found.window
            let covers = SecureFields.covers(place, shape: spec.shape, fields: found.fields)
            DispatchQueue.main.async {
                guard self.generation == ticket else { return }
                if (!free && revision != self.viewRevision) || bound != self.executor.capturedApp { done(.staleTarget); return }
                if covers {
                    return done(.refused("draw_secure_field: never drawn over a password field"))
                }
                var start = BuddyModel.now
                var drawTime = 0.45
                if spec.shape.isInk || spec.shape == .stroke {
                    let speed = Double(spec.speed ?? (spec.shape == .marker ? 900 : spec.shape == .stroke ? 1400 : 700))
                    drawTime = Polyline.duration(place.points, speed: speed)
                    if spec.shape.isInk { start += o.model.trace(place.points, duration: drawTime) }
                }
                let item = DrawItem(spec: spec, place: place, start: start, drawTime: drawTime, window: win?.id,
                                    onElement: element != nil)
                do {
                    try store.add(item, element: element?.node, window: win)
                } catch DrawError.limit(let why) {
                    return done(.refused(why))
                } catch {
                    return done(.refused("draw_limit"))
                }
                self.events.guide(GuideMark(kind: spec.shape.rawValue,
                                            point: spec.shape == .arrow || spec.shape == .line ? place.points.last : place.anchor,
                                            rect: place.rect, label: spec.text))
                done(ExecOutcome(ok: true, via: "overlay", postedAt: self.clock.now(), cursor: place.anchor))
            }
        }
    }

    // MARK: - Commands

    /// Run queued commands one at a time; acknowledge each.
    func pump() {
        guard inFlight == nil, !queue.isEmpty, onDesktop else { return }
        let share = sharesControls()
        let cmd = queue.removeFirst()
        let review = passwordReview
        passwordReview = nil
        submittedSearch = nil
        inFlight = cmd
        busy = true
        let ticket = generation
        var password: (field: InputFocus, until: Double)?
        if cmd.password_field == true || review?.request.cmd_id == cmd.cmd_id {
            guard cmd.password_field == true, let review, review.request.cmd_id == cmd.cmd_id,
                  let until = review.approvedUntil, clock.now() <= until,
                  review.request.password_line?.utf8.elementsEqual(cmd.line.utf8) == true else {
                return finish(cmd, .refused("input_focus_changed"))
            }
            password = (review.field, until)
        }
        let mapping = history.contains(cmd.frame_seq) ? latest : nil
        let parsed = CommandParser.parse(cmd.line, width: mapping?.shotW, height: mapping?.shotH)
        guard let command = parsed?.command else {
            var reason = "unparsed"
            if case .rejected(let r)? = parsed?.result { reason = r }
            return finish(cmd, .refused("bad_command: \(reason)"))
        }
        if cmd.point_id != nil, !["click", "double", "scroll", "release"].contains(command.verb) {
            return finish(cmd, .staleTarget)
        }
        if let empty = cmd.element?.empty {
            guard empty, case .typeElement = command, cmd.element?.search == nil, cmd.ax_only == true,
                  cmd.password_field != true, cmd.frame_seq != nil else { return finish(cmd, .staleTarget) }
        }
        if let action = cmd.tab_action, TabAction(rawValue: action)?.command != command
            || (action == "new") != (cmd.browser_only == true)
            || (cmd.mode != "dry-run" && (config.mode == .drive || trackBackgroundKeys) && cmd.front_revision == nil) {
            return finish(cmd, .staleTarget)
        }
        var menu: (DocumentMenu, DocumentWindow)?
        let find = cmd.find_menu == true, save = cmd.save_menu == true
        if let settings = cmd.settings_pane {
            guard settings, brainVerified, offersSettings, share, mapping != nil, cmd.frame_seq != nil,
                  cmd.mode == config.mode.rawValue || cmd.mode == "dry-run", case .open(let name) = command,
                  cmd.line == "open \"\(name)\"", cmd.password_field != true,
                  !find, !save, cmd.json_edit == nil, cmd.browser_only != true, cmd.front_revision == nil,
                  cmd.target == nil, cmd.element == nil, cmd.image == nil, cmd.edit_only != true, cmd.ax_only != true
            else { return finish(cmd, .staleTarget) }
        }
        if find || save || cmd.json_edit != nil {
            guard share, offersMenus, cmd.browser_only != true, let frontDocument,
                  cmd.front_revision != nil, cmd.frame_seq != nil, mapping != nil, cmd.mode == config.mode.rawValue,
                  (find ? lastState?.find_menu : lastState?.save_menu) == true else { return finish(cmd, .staleTarget) }
            if let json = cmd.json_edit {
                guard !find, json.matches(file: frontDocument.file) else { return finish(cmd, .staleTarget) }
                if !save, case .press(let keys) = command, keys.contains("s"), keys.contains("cmd") || keys.contains("rightcmd") {
                    return finish(cmd, .staleTarget)
                }
            }
            if find || save {
                let action: DocumentMenu = save ? .save : .find
                guard find != save, command == action.command else { return finish(cmd, .staleTarget) }
                menu = (action, frontDocument)
            }
        }
        // An Insert's `type` line, checked before any backend is picked.
        if insertPending, case .type = command {
            insertPending = false
            let mode = cmd.mode.flatMap(InputMode.init(rawValue:)) ?? config.mode
            if let refusal = Self.insertRefusal(mode: mode, targetApp: config.targetApp, targetFrontmost: targetFrontmost()) {
                return finish(cmd, .refused(refusal))
            }
        }
        guard let backend = backend(for: cmd) else {
            return finish(cmd, .refused("mode_unavailable"))
        }
        let bound = backend.capturedApp
        if !acceptsFrame(cmd.frame_seq) || (config.captureMode == .app && (mapping == nil || bound == nil)) {
            switch command {
            case .release, .releaseMouse: break
            // Allow launching the selected app before its first window exists.
            case .open where config.isPrivate && lastFrameSeq == 0 && framesHeld == nil && cmd.frame_seq == nil && capturer?.failure == nil: break
            default:
                return finish(cmd, .refused("capture_paused"))
            }
        }
        if let n = command.element {
            guard share, let ref = cmd.element, ref.n == n,
                  let entry = tables.lookup(table: ref.table, n: n, axOnly: cmd.ax_only == true, empty: ref.empty == true) else {
                return finish(cmd, .staleTarget)
            }
            let field = ref.search == nil ? nil : tables.searchField(ref, button: entry, sameRef: ==)
            if ref.search != nil && (field == nil || command != .pressElement(n: n)) {
                return finish(cmd, .staleTarget)
            }
            if field != nil { submittedSearch = (cmd.cmd_id, ref) }
            return execute(cmd, command, backend: backend, mapping: latest, ticket: ticket, bound: bound, entry: entry, field: field)
        }
        if case .copyRegion = command {
            // No screen point to act on, so no stale check: the picture is the
            // frame region the model chose, cut by the brain.
            return finish(cmd, backend.copyPicture(cmd.image.flatMap { Data(base64Encoded: $0.png) }))
        }
        // The brain already cropped inspect from its own frame.
        if case .inspect = command {
            return execute(cmd, command, backend: backend, mapping: nil, ticket: ticket, bound: bound)
        }
        if let pt = command.point, history.isStale(seq: cmd.frame_seq, now: clock.now(), point: pt) {
            return finish(cmd, .staleTarget)
        }
        // Never block the serial input queue (and therefore Stop) on a wait.
        if case .wait(let ms) = command {
            DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(ms)) { [weak self] in
                guard let self, self.generation == ticket else { return }
                self.finish(cmd, ExecOutcome(ok: true, via: "noop", postedAt: self.clock.now()))
            }
            return
        }
        if command.isShow {
            // Point and ink: the executor checks the mode (and posts nothing),
            // then the overlay shows it; the ack does not wait for the flight.
            let out = backend.execute(command, mapping: mapping)
            if out.ok, case .draw(let d) = command {
                return runDraw(cmd, d, mapping: mapping, element: nil, ticket: ticket)
            }
            if out.ok { show(command, mapping: mapping, outcome: out) }
            return finish(cmd, out)
        }
        execute(cmd, command, backend: backend, mapping: mapping, ticket: ticket, bound: bound, password: password, menu: menu)
    }

    /// Run pixel and accessibility actions on one serial queue. A move while
    /// waiting invalidates the target even if the window has since moved back.
    private func execute(_ cmd: WireCommand, _ command: Command, backend: Executor, mapping: Mapping?,
                         ticket: UUID, bound: ProcessIdentity?, entry: ElementEntry<AXNode>? = nil, field: ElementEntry<AXNode>? = nil,
                         password: (field: InputFocus, until: Double)? = nil, menu: (DocumentMenu, DocumentWindow)? = nil) {
        let target = entry?.snapshot.center.map { CGPoint(x: $0.x, y: $0.y) }
            ?? command.point.flatMap { mapping?.globalPoint($0.x, $0.y) }
        let tab = cmd.tab_action.flatMap(TabAction.init)
        let save = menu?.0 == .save
        let editing = cmd.json_edit != nil && !save ? frontDocument : nil
        let checking = tab != nil || menu != nil || cmd.browser_only == true && command == .press(keys: ["cmd", "f"])
        let revision = viewRevision, hidden = controlsHidden
        let keys = ["type", "press", "hold"].contains(command.verb)
        if keys, hidden, password == nil { return finish(cmd, .refused("input_focus_changed")) }
        let sensitive = entry != nil || keys || cmd.settings_pane == true
        let positioned = sensitive || target != nil || bound != nil
        let expected = command.isMutating || command.verb == "move" ? cmd.front_revision : nil
        let pointID = command.isMutating ? cmd.point_id : nil
        let pointPID = pointID == nil ? nil : submitted?.pin?.owner.pid
        let recipient = lastFront, desktop = desktop, source = capturer
        let click = privateDrive && backend.mode == .drive && (command.verb == "click" || command.verb == "double")
        let focusRevision = click ? driveFocus.revision : nil
        let activation = click && expected == nil ? bound.flatMap { app in
            target.flatMap { driveFocus.take(cmd.frame_seq, at: $0, target: app, now: clock.now()) }
        } : nil
        let action = DispatchWorkItem { [weak self] in
            guard let self, self.generation == ticket else { return }
            var activating = false
            backend.interruption = { [unowned self] in
                if source?.failure != nil { return .stopping }
                let change: Executor.Interruption? = self.generationLock.withLock {
                    if self._generation != ticket { return .stopping }
                    if let expected, expected != self.frontRevision { return .moved }
                    if let focusRevision, focusRevision != self.driveFocus.revision,
                       !(activating && self.driveFocus.revision == focusRevision &+ 1 && self.driveFocus.front == bound?.pid) { return .moved }
                    if let activation {
                        let now = self.clock.now()
                        if now > activation.until || self.history.isStale(seq: cmd.frame_seq, now: now, point: command.point, checkRecent: true) { return .moved }
                    }
                    return positioned && self.viewRevision != revision ? .moved : nil
                }
                if let change { return change }
                if sensitive, self.hideControls() != hidden { return .moved }
                if let desktop, !desktop.available() {
                    DispatchQueue.main.async { [weak self] in
                        if self?.desktop === desktop { desktop.leave() }
                    }
                    return .stopping
                }
                if let pointID, backend.held.button == nil, !self.acceptsPoint(pointID, command, mapping: mapping) {
                    return .moved
                }
                if expected != nil {
                    guard let recipient, backend.frontmostPID() == recipient.pid, backend.targetAlive(recipient) else { return .moved }
                    if backend.mode == .background, backend.targetPID(at: nil) != recipient.pid { return .moved }
                }
                return bound != nil && bound != backend.capturedApp ? .moved : nil
            }
            if let activation {
                backend.requestFront = { [unowned self] app, top in
                    let doc = activation.document
                    guard app == bound, doc.id == top.id, doc.frame == CGRect(x: top.x, y: top.y, width: top.w, height: top.h),
                          backend.targetAlive(activation.from), backend.frontmostPID() == activation.from.pid, !backend.interrupted else { return false }
                    activating = true
                    return self.activateDocument(activation.from, app)
                }
            }
            backend.pointPID = pointPID
            backend.approvedPassword = password?.field
            backend.editOnly = cmd.edit_only == true
            var proof: ShortcutCheck?
            if checking {
                backend.beforeShortcut = { pid in
                    do {
                        if save {
                            proof = menu?.1.saveCheck(json: cmd.json_edit)
                            return proof != nil
                        }
                        proof = try self.readShortcut(pid, menu?.1.window, tab) { backend.interrupted }
                        return true
                    } catch { return false }
                }
            }
            defer {
                backend.interruption = { nil }
                backend.requestFront = nil
                backend.pointPID = nil
                backend.approvedPassword = nil
                backend.editOnly = false
                backend.beforeShortcut = nil
            }
            let out: ExecOutcome
            if let password, self.clock.now() > password.until {
                out = .refused("input_focus_changed")
            } else if backend.interrupted || (pointID != nil && !backend.held.isEmpty) || editing?.current(in: recipient?.pid) == false {
                out = .staleTarget
            } else if let entry {
                out = backend.executeElement(command, node: entry.ref, expected: entry.snapshot, mapping: mapping,
                                             axOnly: cmd.ax_only == true, searchField: field, window: entry.window,
                                             empty: cmd.element?.empty == true)
            } else {
                out = backend.execute(command, mapping: mapping, browserOnly: cmd.browser_only == true && command.verb == "press",
                                      menu: menu, settings: cmd.settings_pane == true)
            }
            let destination = out.via == "workspace" && (out.observed["open"] == "url" || out.observed["open"] == "settings")
            if destination, case .open(let name) = command {
                proof = backend.destinationApp.flatMap { self.readDestination(name, $0) }
                backend.destinationApp = nil
            }
            if out.ok, let proof {
                // Stop synchronizes with the input queue. Never wait for the UI on it.
                DispatchQueue.global(qos: .userInitiated).async {
                    let verified = proof.wait(milliseconds: destination || save ? 1200 : 360) {
                        self.generation == ticket && desktop?.available() != false && backend.targetAlive(proof.app)
                            && self.generationLock.withLock { self.viewRevision == revision }
                    }
                    DispatchQueue.main.async {
                        guard self.generation == ticket else { return }
                        var result = destination ? ExecOutcome.interrupted : out
                        let pid = backend.mode == .drive ? backend.frontmostPID() : backend.targetPID(at: nil)
                        // Opening a reviewed link may itself activate the verified browser once.
                        let activated = destination && backend.mode == .drive && recipient != proof.app
                            && self.lastFront == proof.app && expected.map { self.frontRevision == $0 &+ 1 } == true
                        if verified, self.sharesControls(), self.viewRevision == revision, pid == proof.app.pid,
                           cmd.settings_pane != true || self.offersSettings,
                           backend.targetAlive(proof.app), bound == backend.capturedApp,
                           expected == nil || expected == self.frontRevision || activated {
                            if destination {
                                result = out
                                result.observed["destination"] = "matched"
                            } else if let tab { result.observed["tab"] = tab.rawValue }
                            else if save {
                                result.observed["save"] = "clean"
                                if cmd.json_edit != nil { result.observed["json"] = "matched" }
                            }
                            else { result.observed["find"] = "focused" }
                        }
                        self.finish(cmd, result)
                    }
                }
                return
            }
            DispatchQueue.main.async {
                guard self.generation == ticket else { return }
                if destination { return self.finish(cmd, .interrupted) }
                if self.viewRevision != revision, out.via == "ax-read" || command.isShow || (entry != nil && out.via == "dry-run") {
                    return self.finish(cmd, .staleTarget)
                }
                if out.ok, let entry, case .draw(let d) = command, let area = out.area {
                    self.runDraw(cmd, d, mapping: mapping, element: (entry.ref, area), ticket: ticket)
                    return
                }
                if out.ok, command.isShow { self.show(command, mapping: mapping, outcome: out) }
                if out.ok, case .typeElement = command, out.via.hasPrefix("ax-"),
                   let when = out.postedAt, let capture = self.capturer {
                    capture.queue.async { capture.requestSnapshot(afterWrite: when) }
                }
                self.finish(cmd, out)
            }
        }
        let submit = { [weak self] (ready: Bool) in
            guard let self, self.generation == ticket, self.inFlight?.cmd_id == cmd.cmd_id else { return }
            guard ready else { self.finish(cmd, .staleTarget); return }
            if let target, self.config.flyToTargets, !command.isShow {
                self.overlay?.model.preview(to: target, id: cmd.cmd_id, acting: true)
            }
            self.work.async(execute: action)
        }
        if let target, let overlay, entry == nil, backend.mode == .drive, config.isPrivate {
            var drop: CGPoint?
            if case .drag(_, _, let x, let y) = command { drop = mapping?.globalPoint(x, y) }
            overlay.makeRoom(at: target, drop: drop, ready: submit)
        } else { submit(true) }
    }

    /// Send only observations and errors. A local note can name another app.
    func commandResult(_ cmd: WireCommand, _ out: ExecOutcome) -> CommandResult {
        var obs = out.observedJSON
        if !sharesControls() {
            var receipt = ["via": JSONValue.string(out.via)]
            if out.via == "workspace", let kind = out.observed["open"], ["app", "folder", "draft", "url"].contains(kind) {
                receipt["open"] = .string(kind)
            }
            obs = .object(receipt)
        } else if case .object(var o) = obs, !out.planned.isEmpty, config.mode == .dryRun, cmd.password_field != true {
            o["planned"] = .array(out.planned.prefix(12).map { .string($0.describe) })
            obs = .object(o)
        }
        return CommandResult(cmdID: cmd.cmd_id, ok: out.ok, at: out.postedAt ?? clock.now(), error: out.error, observed: obs)
    }

    func finish(_ cmd: WireCommand, _ out: ExecOutcome) {
        guard inFlight?.cmd_id == cmd.cmd_id, onDesktop else { return }  // NACKed meanwhile
        if !out.ok { overlay?.endPress() }
        overlay?.model.finishPreview(cmd.cmd_id, ok: out.ok)
        if let id = cmd.point_id, submitted?.id == id { generationLock.withLock { submitted = nil } }
        inFlight = nil
        busy = !queue.isEmpty
        lastRanCmd = cmd.cmd_id
        // An open or click can redirect keys even when the front app stays put.
        if config.mode == .drive || trackBackgroundKeys, brainVerified, lastState != nil { reportState() }
        sendChecked(EventType.commandResults, CommandResults(results: [commandResult(cmd, out)]))
        // The local note may name another app: log and show it, never send it.
        // While the model may see Let it Cook the pill can land in a frame, so
        // it then shows the error without the name.
        if let note = out.localNote {
            events.log("cmd \(cmd.cmd_id): \(note)")
            if let o = overlay { o.model.showError(o.visibleToCapture ? "Blocked by another app" : note) }
        }
        events.commandDone(cmd, out)
        if !queue.isEmpty {
            DispatchQueue.main.async { [weak self] in self?.pump() }
        }
    }

    // MARK: - Stop paths

    func userInput(_ d: InputArbiter.Decision) {
        switch d {
        case .ignore: return
        case .interrupt: halt(nack: .userInput)
        case .killAll:
            userStop()
            overlay?.model.set(state: .paused, text: "Stopped")
        }
    }

    public func userStop() {
        if captureAttempt > 0 || capturer?.failure != nil { terminate(Self.sharingStopped); return }
        if !brainVerified, connection.task != nil {
            close()
            events.disconnected(Self.startCancelled)
            return
        }
        stopped = true
        halt(nack: .escape)
        pauseCapture()
    }

    /// Cancel pending work, release held input, tell the brain.
    func halt(nack scope: NackScope?) {
        lastPassword = nil
        if scope != nil || driveFocus.request?.recording != true { driveFocus.request = nil }
        generation = UUID()
        if scope != nil { clearPendingInput() }  // an earlier task can finish while the user is speaking
        let interruptPlan = scope == .userInput && config.interruptsOnInput && planning && !takeoverPending
        planning = false
        overlay?.endPress()
        overlay?.model.cancelPreview()  // nothing previewed runs after a stop
        let ids = [inFlight?.cmd_id].compactMap { $0 } + queue.map(\.cmd_id)
        queue.removeAll()
        insertPending = false
        if scope == .escape {
            liveRequest = nil
            live = nil
            events.stopMicrophone()
            escapePressed()
        }
        inFlight = nil
        busy = false
        let released = work.sync {
            simulation.releaseAll()
            return executor.releaseAll()
        }
        guard let scope else { return }
        if interruptPlan || !ids.isEmpty || scope == .escape || !released.isEmpty {
            if scope == .userInput { takeoverPending = true }
            send(EventType.inputNack, InputNack(scope: scope, cmdIDs: ids, released: released))
            events.log("nack \(scope.rawValue) cmds=\(ids) released=\(released)")
        }
    }

    /// Release held keys and buttons if the process dies with them down.
    func installCrashRelease() {
        ClientSession.current = self
        atexit { ClientSession.current?.executor.releaseAll() }
        for sig in [SIGINT, SIGTERM, SIGHUP] {
            signal(sig) { s in
                ClientSession.current?.executor.releaseAll()
                signal(s, SIG_DFL)
                raise(s)
            }
        }
    }

    nonisolated(unsafe) static weak var current: ClientSession?
}
