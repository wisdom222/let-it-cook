import Combine
import CoreGraphics
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

/// An approved pointer action runs as soon as its target checks out; the
/// companion flies alongside instead of holding the action until it lands (#70).
/// Offline: dry-run records the click and posts nothing, and the overlay is never shown.
@Suite(.serialized) struct FlightDispatchTests {
    static let display = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1512, heightPt: 982, scale: 1)

    func waitUntil(_ timeout: Double = 2, _ cond: () -> Bool) async {
        let end = Date().addingTimeInterval(timeout)
        while !cond() && Date() < end { try? await Task.sleep(nanoseconds: 5_000_000) }
    }

    func session() -> (ClientSession, OverlayController) {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        cfg.captureEnabled = false
        let overlay = OverlayController()
        let s = verifiedSession(config: cfg, overlay: overlay)
        let m = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.latest = m
        s.history.record(seq: 1, ts: 0, changedRect: nil)
        return (s, overlay)
    }

    @MainActor func foregroundSession(_ poster: RecordingPoster) -> ClientSession {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureMode = .screen
        cfg.captureEnabled = false
        let s = verifiedSession(config: cfg, poster: poster)
        s.readingFocus = true  // keep the test independent of the user's accessibility tree
        s.executor.frontmostPID = { getpid() }
        s.publishState()
        return s
    }

    @MainActor @Test(arguments: ["front", "other", "left", "scroll", "noConsent", "simulation"])
    func privateDriveNeverReportsAnUnfocusedPress(scenario: String) async throws {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = scenario != "noConsent"
        cfg.captureMode = .app
        cfg.targetApp = "Example"
        cfg.captureEnabled = false
        let poster = RecordingPoster(), s = verifiedSession(config: cfg, poster: poster)
        let app = ProcessIdentity(pid: 502, startSec: 200, startUsec: 0)
        s.executor.boundTarget = { app }
        s.executor.targetAlive = { _ in true }
        s.simulation.boundTarget = s.executor.boundTarget
        s.simulation.targetAlive = s.executor.targetAlive
        s.executor.windowStack = { _ in [StackedWindow(x: 0, y: 0, w: 1512, h: 982, isTarget: true, id: 18)] }
        s.executor.frontmostPID = { scenario == "front" || scenario == "left" && poster.log.isEmpty ? app.pid : 503 }
        s.latest = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.history.record(seq: 1, ts: s.clock.now(), changedRect: nil)
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.queue = [WireCommand(cmdID: "one", line: scenario == "scroll" ? "scroll 70 60 0 120" : "click 70 60",
                               frameSeq: 1, mode: scenario == "simulation" ? "dry-run" : "drive")]
        s.pump()
        await waitUntil { result != nil }
        let out = try #require(result)
        #expect(out.ok == ["front", "scroll", "simulation"].contains(scenario))
        switch scenario {
        case "front": #expect(poster.log.map(\.0.kind) == [.mouseMove, .mouseDown, .mouseUp])
        case "scroll": #expect(poster.log.map(\.0.kind) == [.mouseMove, .scroll])
        case "left": #expect(poster.log.map(\.0.kind) == [.mouseMove])
        default: #expect(poster.log.isEmpty)
        }
    }

    @MainActor @Test(arguments: ["text", "voice", "double", "heartbeat", "noRequest", "recording", "cancel", "waiting",
                                 "denied", "timeout", "window", "moved", "covered", "after", "relaunch", "frontGone", "changed",
                                 "awayBack", "missing", "unknownAge", "old", "unpaired", "once", "noFrame", "drag", "interrupted",
                                 "superseded", "lateCancel", "revision", "untracked", "oldCapture", "newRequest",
                                 "pixels", "latePixels", "unknownPixels", "otherCorner", "unknownLater"])
    func privateFirstPressNeedsTheOriginalRequestAndDocument(scenario: String) async throws {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureMode = .app
        cfg.targetApp = "Example"
        cfg.captureEnabled = false
        if scenario != "unpaired" { cfg.ownerToken = "fixture" }
        let poster = RecordingPoster(), s = verifiedSession(config: cfg, poster: poster)
        let target = ProcessIdentity(pid: 502, startSec: 200, startUsec: 0)
        let origin = ProcessIdentity(pid: 503, startSec: 400, startUsec: 0)
        var front = origin.pid, bound = target, calls = 0
        let rect = Self.display.bounds
        let doc = AppWindow(id: 18, pid: target.pid, frame: rect)
        s.identity = { $0 == origin.pid ? origin : nil }
        s.executor.boundTarget = { bound }
        s.executor.frontmostPID = { front }
        s.executor.targetAlive = { $0 != origin || scenario != "frontGone" }
        s.executor.frontmostWait = 0
        s.executor.windowStack = { _ in
            let id = scenario == "window" || scenario == "after" && calls > 0 ? 19 : doc.id
            return [StackedWindow(x: scenario == "moved" ? 1 : 0, y: 0, w: rect.width, h: rect.height,
                                  isTarget: scenario != "covered", id: id)]
        }
        s.activateDocument = { from, to in
            #expect(from == origin && to == target && poster.log.isEmpty)
            calls += 1
            if scenario == "denied" { return false }
            if scenario != "timeout" { front = target.pid }
            return true
        }
        let now = s.clock.now()
        var f = CapturedFrame(jpeg: Data(), seq: 1, ts: now, width: 1512, height: 982, display: Self.display,
                              changedRect: [], windows: 1, windowRevision: 1, captured: now, documents: [doc])
        if scenario == "missing" { f.documents = [] }
        if scenario == "untracked" { f.windowRevision = nil }
        if scenario == "old" { f.captured = now - 2 }
        if scenario == "unknownAge" { f.captured = nil }
        s.rememberFrame(f)
        switch scenario {
        case "noRequest": break
        case "voice", "cancel", "recording":
            s.beginAudio()
            if scenario == "voice" { s.endAudio() }
            if scenario == "cancel" { s.cancelAudio() }
        default: s.sendText("Choose the item")
        }
        if scenario == "heartbeat" {
            f.seq = 2
            s.rememberFrame(f)
        }
        if scenario == "pixels" || scenario == "otherCorner" {
            f.seq = 2
            f.changedRect = scenario == "pixels" ? [65, 55, 18, 12] : [711, 222, 18, 12]
            s.rememberFrame(f)
        }
        if scenario == "oldCapture" {
            s.noteFront(600)
            s.noteFront(origin.pid)
            f.seq = 2
            s.rememberFrame(f)
            s.sendText("Choose now")
        }
        if scenario == "relaunch" { bound.startSec += 1 }
        if scenario == "changed" { front = 504 }
        if scenario == "awayBack" { s.noteFront(504); s.noteFront(origin.pid) }
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        let line = ["double": "double 70 60", "drag": "drag 70 60 80 90"][scenario] ?? "click 70 60"
        let cmd = WireCommand(cmdID: "first", line: line, frameSeq: scenario == "noFrame" ? nil : 1, mode: "drive")
        s.work.suspend()
        s.queue = [cmd]
        s.pump()
        if scenario == "waiting" { s.noteFront(504); s.noteFront(origin.pid) }
        if scenario == "superseded" { s.sendText("Something else") }
        if scenario == "newRequest" { s.beginAudio() }
        if scenario == "lateCancel" { s.cancelAudio() }
        if ["latePixels", "unknownPixels", "unknownLater"].contains(scenario) {
            f.seq = 2
            if scenario == "unknownLater" { f.captured = nil }
            else { f.changedRect = scenario == "latePixels" ? [65, 55, 18, 12] : nil }
            s.rememberFrame(f)
        }
        if scenario == "revision" {
            f.seq = 2
            f.windowRevision = 3  // the previous document returned at the original location
            s.rememberFrame(f)
        }
        if scenario == "interrupted" {
            f.seq = 2
            f.documents = [AppWindow(id: 23, pid: target.pid, frame: rect)]
            s.rememberFrame(f)
        }
        s.work.resume()
        await waitUntil { result != nil }
        let out = try #require(result)
        let success = ["text", "voice", "double", "heartbeat", "once", "otherCorner"].contains(scenario)
        #expect(out.ok == success)
        #expect(calls == (success || ["denied", "timeout", "after"].contains(scenario) ? 1 : 0))
        #expect(poster.log.count == (success ? scenario == "double" ? 5 : 3 : 0))
        #expect(s.executor.requestFront == nil)
        if scenario == "once" {
            front = origin.pid
            result = nil
            poster.clear()
            s.queue = [WireCommand(cmdID: "later", line: line, frameSeq: 1, mode: "drive")]
            s.pump()
            await waitUntil { result != nil }
            #expect(result?.ok == false && calls == 1 && poster.log.isEmpty)
        }
    }

    @Test func foregroundTransitionDoesNotHideASecondInvalidation() {
        let focus = DriveFocus()
        let app = ProcessIdentity(pid: 12, startSec: 1, startUsec: 2)
        let doc = AppWindow(id: 930, pid: app.pid, frame: Self.display.bounds)
        var f = CapturedFrame(jpeg: Data(), seq: 1, ts: 2, width: 1512, height: 982, display: Self.display,
                              changedRect: [], windowRevision: 1, captured: 2, documents: [doc])
        focus.observe(13, now: 1)
        focus.record(f)
        let expected = focus.revision + 1
        focus.observe(app.pid, now: 3)
        #expect(focus.revision == expected)
        f.seq = 2
        f.ts = 4
        f.captured = nil
        focus.record(f)
        #expect(focus.revision > expected)
    }

    @MainActor @Test(arguments: ["clear", "other", "confirm", "blocked", "stop", "shift", "hover", "retired", "prompt"])
    func aPrivatePressWaitsOnlyForAnOverlappingStatus(_ scenario: String) async throws {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureMode = .app
        cfg.targetApp = "Example"
        cfg.captureEnabled = false
        let poster = RecordingPoster(), overlay = OverlayController()
        let s = verifiedSession(config: cfg, overlay: overlay, poster: poster)
        let app = ProcessIdentity(pid: 502, startSec: 200, startUsec: 0)
        s.executor.boundTarget = { app }
        s.executor.frontmostPID = { app.pid }
        s.executor.targetAlive = { _ in true }
        s.executor.windowStack = { _ in [StackedWindow(x: 0, y: 0, w: 1512, h: 982, isTarget: true, id: 18)] }
        s.latest = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.history.record(seq: 1, ts: s.clock.now(), changedRect: nil)
        var results = [ExecOutcome]()
        s.events.commandDone = { _, out in results.append(out) }
        overlay.model.set(state: .working)
        overlay.pointer = { scenario == "hover" ? CGPoint(x: 138, y: 61) : .zero }
        defer { overlay.hide() }
        overlay.model.pillRect = CGRect(x: scenario == "other" ? 220 : 40, y: 48, width: 120, height: 26)
        if scenario == "confirm" { overlay.model.requestConfirm(id: "review", summary: "Send", countdown: 10) }
        s.queue = [WireCommand(cmdID: "moveAside", line: "click 70 60", frameSeq: 1, mode: "drive")]
        s.pump()
        s.work.sync {}
        if scenario != "other" { #expect(poster.log.isEmpty) }
        if scenario == "stop" { s.halt(nack: .userInput) }
        if scenario == "shift" { s.latest = nil }
        if scenario == "retired" { overlay.hide() }
        if scenario == "prompt" { overlay.model.requestConfirm(id: "review", summary: "Send", countdown: 10) }
        if scenario != "blocked" { overlay.model.pillRect?.origin.x = 210 }
        overlay.routePill(pointer: .zero, now: BuddyModel.now + (scenario == "blocked" ? 1 : 0))
        overlay.routePill(pointer: .zero, now: BuddyModel.now + 2)
        if scenario == "stop" { #expect(!s.busy && results.isEmpty && poster.log.isEmpty) }
        else {
            await waitUntil { !results.isEmpty }
            let ok = scenario == "clear" || scenario == "other"
            #expect(results.count == 1 && results.first?.ok == ok)
            #expect(poster.log.count == (ok ? 3 : 0))
        }
        if scenario == "confirm" || scenario == "prompt" { #expect(overlay.model.confirm?.id == "review") }
        if scenario == "clear" || scenario == "other" {
            #expect(overlay.model.clearance?.contains(CGPoint(x: 70.5, y: 60.5)) == true)
            overlay.model.set(state: .idle)
            overlay.routePill(pointer: .zero, now: BuddyModel.now)
        }
        #expect(overlay.model.clearance == nil)
    }

    @MainActor @Test func clearingTheStartOfADragMustNotCoverItsEnd() {
        let overlay = OverlayController()
        defer { overlay.hide() }
        overlay.model.set(state: .working)
        overlay.pointer = { .zero }
        let start = CGPoint(x: 72, y: 60), end = CGPoint(x: 72, y: 97)
        overlay.model.pillRect = CGRect(x: 40, y: 47, width: 120, height: 26)
        var ready = [Bool]()
        overlay.makeRoom(at: start, drop: end) { ready.append($0) }
        #expect(overlay.model.clearance?.contains(end) == true)
        for y in [84.0, 47.0, 130.0] {
            #expect(ready.isEmpty)
            overlay.model.pillRect?.origin.y = y
            overlay.routePill(pointer: .zero, now: BuddyModel.now)
        }
        #expect(ready == [true])
    }

    @MainActor @Test(arguments: ["current", "process", "replaced", "lost", "return", "release", "type", "hold",
                                 "click", "double", "move", "drag", "scroll"])
    func queuedInputChecksTheForegroundAgainOnTheWorker(change: String) async throws {
        let poster = RecordingPoster()
        let s = foregroundSession(poster)
        let lines = ["type": #"type "draft""#, "hold": "hold shift", "release": "release shift",
                     "move": "move 20 40", "click": "click 20 40", "double": "double 20 40",
                     "drag": "drag 20 40 55 90", "scroll": "scroll 20 40 0 12"]
        s.latest = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.history.record(seq: 1, ts: s.clock.now(), changedRect: nil)
        s.executor.preferAX = false
        var cmd = WireCommand(cmdID: "once", line: lines[change] ?? "press cmd+r", frameSeq: 1, mode: "drive")
        cmd.front_revision = try #require(s.lastState?.front_revision)
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        if change == "release" { #expect(s.executor.execute(.hold(key: "shift"), mapping: nil).ok) }
        s.work.suspend()
        s.queue = [cmd]
        s.pump()
        if change == "process" || (lines[change] != nil && change != "release") { s.executor.frontmostPID = { -1 } }
        if change == "replaced" { s.executor.targetAlive = { _ in false } }
        if change == "return" || change == "lost" || change == "release" {
            s.executor.frontmostPID = { nil }
            s.publishState(force: true)
            if change == "return" {
                s.executor.frontmostPID = { getpid() }
                s.publishState(force: true)
            }
        }
        s.work.resume()
        await waitUntil { result != nil }
        switch change {
        case "current":
            #expect(result?.ok == true && poster.log.filter { $0.0.kind == .keyDown }.compactMap(\.0.key) == ["cmd", "r"])
        case "release":
            #expect(result?.ok == true && poster.log.map(\.0.kind) == [.keyDown, .keyUp])
        default:
            #expect(result?.error == "stale_target" && result?.via == "none" && poster.log.isEmpty)
        }
        #expect(!s.inputUnfinished)
    }

    @MainActor @Test(arguments: [InputMode.drive, .background],
                     ["click", "double", "scroll", "toolbar", "window", "moved", "owner", "lost", "release",
                      "pixel", "stale", "new", "escape", "other", "remapped", "held", "live", "copy", "rebound",
                      "between", "previous"])
    func spokenGesturesUseOnePointAfterTheQueueWait(mode: InputMode, scenario: String) async throws {
        let poster = RecordingPoster()
        var cfg = SessionConfig()
        cfg.mode = mode
        cfg.captureEnabled = false
        cfg.driveConsent = true
        let s = verifiedSession(config: cfg, poster: poster)
        let app = try #require(ProcessIdentity.of(getpid()))
        s.executor.boundTarget = { app }
        s.executor.frontmostPID = { app.pid }
        s.executor.preferAX = false
        s.latest = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.history.record(seq: 1, ts: s.clock.now(), changedRect: nil)
        var win: AppWindow? = AppWindow(id: 1, pid: app.pid, frame: Self.display.bounds)
        s.windowAt = { _ in win }
        var end: Envelope?, result: ExecOutcome?
        s.connection.sentTap = { if $0.type == EventType.inputAudioEnd { end = $0 } }
        s.events.commandDone = { _, out in result = out }
        s.beginAudio()
        if scenario != "toolbar" { s.beginPointing(at: CGPoint(x: 21.4, y: 61.5)) }
        if scenario == "previous" {
            s.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": "Listening"]))
        }
        if scenario == "release" { win = nil }
        s.endAudio()
        let request = try #require(end)
        #expect(s.capabilities.contains("point.window"))
        let lines = ["toolbar": "scroll 756 491 0 120", "release": "scroll 756 491 0 120", "scroll": "scroll 21 61 0 120",
                     "double": "double 21 61", "pixel": "click 22 61", "other": "press a", "copy": "copy 1 2 30 40"]
        var c = WireCommand(cmdID: "voice", line: lines[scenario] ?? "click 21 61", frameSeq: 1, mode: mode.rawValue)
        c.point_id = scenario == "stale" ? "earlier" : request.id
        if scenario == "rebound" {
            s.executor.boundTarget = { ProcessIdentity(pid: app.pid, startSec: app.startSec + 1, startUsec: 0) }
            s.executor.targetAlive = { _ in true }
        }
        s.work.suspend()
        s.queue = [c]
        s.pump()
        switch scenario {
        case "window": win = AppWindow(id: 2, pid: app.pid, frame: Self.display.bounds)
        case "moved": win = AppWindow(id: 1, pid: app.pid, frame: Self.display.bounds.offsetBy(dx: 1, dy: 0))
        case "owner": s.executor.targetAlive = { _ in false }
        case "lost": win = nil
        case "new": s.beginAudio()
        case "live": s.startLive()
        case "between": s.windowAt = { _ in poster.log.isEmpty ? win : nil }
        case "escape": s.escapePressed()
        case "remapped": s.latest?.display.x += 1
        case "held":
            #expect(s.executor.execute(.hold(key: "shift"), mapping: nil).ok)
            poster.clear()
        default: break
        }
        s.work.resume()
        await waitUntil { result != nil }
        if scenario == "between" {
            #expect(result?.error == "action_unverified" && poster.log.map(\.0.kind) == [.mouseMove])
            return
        }
        if let count = ["click": 3, "double": 5, "scroll": 2, "toolbar": 2, "previous": 3][scenario] {
            #expect(result?.ok == true && poster.log.count == count)
            poster.clear()
            result = nil
            c.cmd_id = "again"
            s.queue = [c]
            s.pump()
            await waitUntil { result != nil }
        }
        #expect(result?.error == "stale_target" && poster.log.isEmpty)
        _ = s.executor.releaseAll()
    }

    @MainActor @Test(arguments: [InputMode.drive, .background], ["browser", "other", "explicit", "held", "changed"])
    func browserPhraseChecksTheActualRecipient(mode: InputMode, scenario: String) async throws {
        let poster = RecordingPoster()
        var cfg = SessionConfig()
        cfg.mode = mode
        cfg.captureMode = .screen
        cfg.captureEnabled = false
        cfg.driveConsent = true
        let s = verifiedSession(config: cfg, poster: poster)
        s.readingFocus = true
        let e = s.executor
        e.preferAX = false
        var current = true
        e.frontmostPID = { current ? getppid() : nil }
        if mode == .background {
            e.boundTarget = { ProcessIdentity(pid: .max, startSec: 1, startUsec: 0) }
            e.targetAlive = { _ in current }
        }
        if scenario == "held" {
            #expect(e.execute(.hold(key: "shift"), mapping: nil).ok)
            poster.clear()
        }
        var lookups: [pid_t] = []
        e.browserURL = { pid in
            lookups.append(pid)
            if scenario == "changed" { current = false }
            return scenario == "other" ? nil : URL(fileURLWithPath: "/tmp/Browser.app")
        }
        let marker = scenario == "explicit" ? "" : #", "browser_only": true"#
        let json = #"{"cmd_id":"once","line":"press cmd+r","mode":"\#(mode.rawValue)"\#(marker)}"#
        let cmd = try JSONDecoder().decode(WireCommand.self, from: Data(json.utf8))
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.queue = [cmd]
        s.pump()
        await waitUntil { result != nil }
        let target = mode == .drive ? getppid() : pid_t.max
        #expect(lookups == (["explicit", "held"].contains(scenario) ? [] : [target]))
        if ["other", "held", "changed"].contains(scenario) {
            #expect(result?.error == (scenario == "other" ? "not_browser" : "stale_target"))
            #expect(result?.via == "none" && poster.log.isEmpty)
        } else {
            #expect(result?.ok == true && poster.log.count == 4)
            #expect(poster.log.allSatisfy { $0.1 == (mode == .drive ? .system : .process(target)) })
        }
        _ = e.releaseAll()
    }

    @MainActor @Test(arguments: [true, false])
    func backgroundKeysCannotBorrowTheBrowserInFront(resolved: Bool) async throws {
        var cfg = SessionConfig()
        cfg.mode = .background
        cfg.captureMode = .screen
        cfg.captureEnabled = false
        let poster = RecordingPoster()
        let s = verifiedSession(config: cfg, poster: poster)
        s.readingFocus = true
        s.executor.preferAX = false
        s.executor.frontmostPID = { getppid() }
        s.publishState()
        #expect(s.lastState?.keys_front == true)
        let revision = try #require(s.lastState?.front_revision)
        s.lastFocus = ("AXTextField", "Search", "")
        s.publishState()
        #expect(s.lastState?.ax_focus?.title == "Search")
        var cmd = WireCommand(cmdID: "once", line: "press cmd+r", mode: "background")
        cmd.front_revision = revision
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        s.work.suspend()
        s.queue = [cmd]
        s.pump()
        // A prior open may take the keys while Safari remains in front.
        s.executor.resolveOpen = { _ in .app(path: "/tmp/Fixture.app") }
        s.executor.performOpen = { _, _ in nil }
        s.executor.runningPID = { _ in resolved ? .max : nil }
        s.executor.launchWait = 0
        #expect(s.executor.execute(.open(target: "Fixture"), mapping: nil).ok)
        s.work.resume()
        await waitUntil { result != nil }
        #expect(result?.error == "stale_target" && poster.log.isEmpty)
        #expect(s.lastState?.keys_front == false && s.lastState?.front_revision != revision)
        #expect(s.lastState?.frontmost_bundle == nil && s.lastState?.ax_focus == nil)
        #expect(s.lastFocus == nil)
    }

    @MainActor @Test(arguments: [true, false])
    func activationRefreshesStateBeforeReplyAndDropsThePreviousFocus(success: Bool) {
        let s = foregroundSession(RecordingPoster())
        s.lastFocus = ("AXButton", "Old label", "Old dialog")
        s.lastFocusAfter = "old"
        s.publishState()
        #expect(s.lastState?.ax_focus?.title == "Old label")
        var sent = [String]()
        s.connection.sentTap = { sent.append($0.type) }
        s.executor.frontmostPID = { nil }
        let cmd = WireCommand(cmdID: "open", line: "open \"Mail\"", mode: "drive")
        s.inFlight = cmd
        s.finish(cmd, ExecOutcome(ok: success, error: success ? nil : "action_unverified", via: "workspace"))
        #expect(sent == [EventType.clientState, EventType.commandResults])
        #expect(s.lastState?.frontmost_app == nil && s.lastState?.front_revision == nil)
        #expect(s.lastState?.ax_focus == nil && s.lastFocus == nil && s.lastFocusAfter == nil)
    }

    @MainActor @Test(arguments: [SecureFieldMask.Hold.noBounds, .movingDisplay])
    func holdCancelsQueuedInputAndRejectsLateCommandsAfterResume(_ reason: SecureFieldMask.Hold) async throws {
        let (s, _) = session()
        let mapping = try #require(s.latest)
        s.lastFrameSeq = 1
        let old = s.tables.add([])
        s.pendingElements = (1, mapping)
        var results = [String: ExecOutcome]()
        s.events.commandDone = { cmd, outcome in results[cmd.cmd_id] = outcome }
        func line(_ id: String, _ seq: UInt32?, _ text: String = "press tab") -> WireCommand {
            WireCommand(cmdID: id, line: text, frameSeq: seq, mode: "dry-run")
        }
        s.queue = [line("waiting", 1, "wait 20"), line("queued", 1)]
        s.pump()
        s.heldFrames(reason, since: 0)
        #expect(!s.inputUnfinished && s.tables.latest == nil && s.pendingElements == nil)
        #expect(s.latest == nil && s.history.entries.isEmpty && !s.acceptsFrame(2))
        s.heldFrames(nil, since: 0)
        #expect(!s.acceptsFrame(2))
        s.lastFrameSeq = 2
        s.latest = mapping
        s.history.record(seq: 2, ts: 0, changedRect: nil)
        #expect(s.tables.add([]) != old)
        s.queue = [line("late", 1), line("missing", nil), line("cleanup", 1, "release shift"), line("new", 2)]
        s.pump()
        await waitUntil { results.count == 4 }
        #expect(results["late"]?.error == "capture_paused" && results["missing"]?.error == "capture_paused")
        #expect(results["cleanup"]?.ok == true && results["new"]?.ok == true)
        #expect(results["waiting"] == nil && results["queued"] == nil && s.executor.postedCount == 0)
    }

    @MainActor @Test func clickRunsWhileTheCompanionIsStillFlying() async throws {
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        var done: [(line: String, out: ExecOutcome, flying: Bool, at: Double)] = []
        s.events.commandDone = { c, out in done.append((c.line, out, overlay.model.flight != nil, BuddyModel.now)) }

        let ready = BuddyModel.now
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        // With Reduce Motion on, the companion jumps there and a click used to wait 150 ms.
        let lands = overlay.model.flight.map { $0.startTime + $0.duration } ?? ready + 0.15
        // No frame step runs here, so a click held for the landing would never come.
        await waitUntil { !done.isEmpty }
        let first = try #require(done.first)
        #expect(first.out.ok && first.out.via == "dry-run")
        #expect(first.flying || Theme.Motion.reduce)
        #expect(first.at < lands, "acted \(Int((first.at - ready) * 1000)) ms after ready; the flight lands at \(Int((lands - ready) * 1000)) ms")
        #expect(first.out.planned.filter { $0.kind == .mouseDown }.count == 1)
        #expect(s.executor.postedCount == 0)
        print("flight dispatch: ready 0 ms, done \(Int((first.at - ready) * 1000)) ms, lands \(Int((lands - ready) * 1000)) ms")

        // The landing (and its ripple) runs nothing a second time.
        overlay.model.advance(pointer: .zero, now: lands + 0.2)
        try await Task.sleep(nanoseconds: 50_000_000)
        #expect(overlay.model.flight == nil)
        #expect(done.count == 1 && s.executor.postedCount == 0)
    }

    /// `computer.safety.started` with a target flies the pointer there while the
    /// gate decides, and posts nothing; without a target, or after Stop, it stays put.
    @MainActor @Test func gateStartFliesToTheTargetAndPostsNothing() async throws {
        func started(_ data: [String: JSONValue]) -> Envelope {
            Envelope(type: EventType.safetyStarted, ts: 0, data: .object(data))
        }
        let target: JSONValue = ["x": 900, "y": 500, "display": 1]
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        s.handle(started(["cmd_id": "c1", "target": target, "frame_seq": 1]))
        let g = try #require(s.latest).toGlobal(900, 500)  // frame pixels to global points (pixel centre)
        let want = CGPoint(x: g.x, y: g.y)
        if Theme.Motion.reduce {
            #expect(overlay.model.pose.tip == want)
        } else {
            #expect(overlay.model.flight?.end == want)
        }
        #expect(done == 0 && s.queue.isEmpty && s.executor.postedCount == 0)

        let (quiet, quietOverlay) = session()
        quietOverlay.model.advance(pointer: .zero)
        quiet.handle(started(["cmd_id": "c2"]))
        #expect(quietOverlay.model.flight == nil)
        quiet.userInput(.killAll)
        quiet.handle(started(["cmd_id": "c3", "target": target, "frame_seq": 1]))
        #expect(quietOverlay.model.flight == nil && quietOverlay.model.pose.tip != want)
    }

    static let target: JSONValue = ["x": 900, "y": 500, "display": 1]

    static func safety(_ type: String, _ data: [String: JSONValue]) -> Envelope {
        Envelope(type: type, ts: 0, data: .object(data))
    }

    @MainActor @Test func previewOnlyNamesALivePixelInTheCurrentCapture() {
        let (s, overlay) = session()
        s.history.record(seq: 2, ts: -5, changedRect: nil)
        s.history.record(seq: 3, ts: 0, changedRect: [880, 500, 20, 20])
        func show(_ x: Double, _ y: Double, display: JSONValue = 1, frame: JSONValue = 2) {
            let target: JSONValue = ["x": .number(x), "y": .number(y), "display": display]
            s.handle(Self.safety(EventType.safetyStarted, ["cmd_id": "a", "target": target, "frame_seq": frame]))
        }
        for (x, y) in [(-0.1, 1.0), (10, -1), (1512, 100), (100, 982), (900, 500)] {
            show(x, y)
            #expect(!overlay.model.previewing)
        }
        show(1, 1, display: 2)
        show(1, 1, frame: 0)
        #expect(!overlay.model.previewing)
        show(1511, 981)
        #expect(overlay.model.previewing)  // old frame, change elsewhere
        overlay.model.cancelPreview()
        _ = s.seenCmds.take("a")
        show(900, 500, frame: 3)
        #expect(!overlay.model.previewing)
    }

    @MainActor @Test func newRecordingLeavesOldInkAndKeepsAPendingActionOnItsTarget() throws {
        let m = BuddyModel(), point = CGPoint(x: 100, y: 200), target = CGPoint(x: 910, y: 500)
        m.trace([.zero, target], duration: 4)
        m.anchor = point
        m.advance(pointer: .zero)
        #expect(m.pose.tip == BuddyModel.restTip(point, area: nil))
        #expect(m.flight == nil && m.tracePath == nil && m.holdUntil == nil)
        m.preview(to: target, id: "c1", acting: true)
        land(m)
        #expect(m.pose.tip == target)
        m.finishPreview("c1", ok: true)
        if !Theme.Motion.reduce { #expect(m.ripple?.point == target) }
    }

    /// A session whose pointer is previewing cmd c1 at (900, 500) in frame 1; the global point.
    @MainActor func previewing() throws -> (ClientSession, OverlayController, CGPoint) {
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        s.handle(Self.safety(EventType.safetyStarted, ["cmd_id": "c1", "target": Self.target, "frame_seq": 1]))
        let g = try #require(s.latest).toGlobal(900, 500)
        #expect(overlay.model.previewing)
        return (s, overlay, CGPoint(x: g.x, y: g.y))
    }

    /// Counts click ripples (a ripple can be set and cleared in one frame step).
    final class Ripples {
        var points: [CGPoint] = []
        var watch: AnyCancellable?
        init(_ m: BuddyModel) { watch = m.$ripple.sink { [weak self] r in if let r { self?.points.append(r.point) } } }
    }

    /// Run the frame step well past any flight.
    @MainActor func land(_ m: BuddyModel) {
        let t = BuddyModel.now
        m.advance(pointer: .zero, now: t + 3)
        m.advance(pointer: .zero, now: t + 6)
    }

    @MainActor @Test func aPreviewLandsWithNoClickRipple() async throws {
        let (s, overlay, _) = try previewing()
        let ripples = Ripples(overlay.model)
        land(overlay.model)
        #expect(ripples.points.isEmpty, "nothing was clicked")
        #expect(s.executor.postedCount == 0 && s.queue.isEmpty)
    }

    /// Every way the previewed line ends without running takes the pointer back
    /// from the target, with no ripple, and posts nothing.
    @MainActor @Test func aPreviewThatWillNotRunGoesBack() async throws {
        let cases: [(String, (ClientSession, BuddyModel) -> Void)] = [
            ("blocked", { s, _ in
                s.handle(Self.safety(EventType.safetyFinished, ["cmd_id": "c1", "outcome": "block", "reason": "risky"]))
            }),
            ("withdrawn (stale target, repeat guard)", { s, _ in
                s.handle(Self.safety(EventType.safetyFinished, ["cmd_id": "c1", "withdrawn": true]))
            }),
            ("confirmation declined", { s, m in
                s.handle(Envelope(type: EventType.confirmRequest, ts: 0,
                                  data: ["confirm_id": "k1", "cmd_id": "c1", "summary": "click 900 500", "countdown_s": 10]))
                #expect(m.confirm != nil)
                m.answerConfirm(false)
            }),
            ("confirmation timed out", { s, m in
                s.handle(Envelope(type: EventType.confirmRequest, ts: 0,
                                  data: ["confirm_id": "k1", "cmd_id": "c1", "summary": "click 900 500", "countdown_s": 1]))
                m.advance(pointer: .zero, now: BuddyModel.now + 30)
                #expect(m.confirm == nil)
            }),
            ("Esc twice", { s, _ in s.userInput(.killAll) }),
        ]
        for (name, end) in cases {
            let (s, overlay, want) = try previewing()
            let m = overlay.model
            let ripples = Ripples(m)
            end(s, m)
            #expect(!m.previewing, "\(name)")
            #expect(m.flight?.end != want, "\(name): still flying to the target")
            land(m)
            #expect(ripples.points.isEmpty, "\(name): a ripple on a line that did not run")
            #expect(m.pose.tip != want, "\(name): parked on the target")
            #expect(s.executor.postedCount == 0, "\(name)")
        }
    }

    @MainActor @Test func theLineItselfStillFliesAndRipples() async throws {
        let (s, overlay, want) = try previewing()
        let ripples = Ripples(overlay.model)
        let original = overlay.model.flight
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        #expect(!overlay.model.previewing)
        #expect(overlay.model.flight == original)
        await waitUntil { done == 1 }
        land(overlay.model)
        if !Theme.Motion.reduce { #expect(ripples.points == [want]) }
        #expect(s.executor.postedCount == 0)  // dry-run
    }

    @MainActor @Test(arguments: ["ok", "stale", "early", "withdrawn"])
    func showOneRippleOnlyAfterTheActionSucceeds(_ scenario: String) async throws {
        let (s, overlay, want) = try previewing()
        let model = overlay.model, ripples = Ripples(model)
        if scenario == "withdrawn" {
            s.handle(Self.safety(EventType.safetyFinished, ["cmd_id": "earlier", "withdrawn": true]))
            #expect(model.previewing)
        }
        var result: ExecOutcome?
        s.events.commandDone = { _, out in result = out }
        var line = WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")
        if scenario == "stale" { line.point_id = "revoked" }
        if scenario == "early" { line.frame_seq = 0 }
        s.work.suspend()
        s.queue = [line]
        s.pump()
        land(model)
        #expect(ripples.points.isEmpty)
        s.work.resume()
        await waitUntil { result != nil }
        land(model)
        let accepted = scenario == "ok" || scenario == "withdrawn"
        #expect(result?.ok == accepted && !model.previewing)
        #expect(ripples.points == (accepted && !Theme.Motion.reduce ? [want] : []))
    }

    @MainActor @Test func elementActionRunsWhileTheCompanionIsStillFlying() async throws {
        let (s, overlay) = session()
        let ripples = Ripples(overlay.model)
        var info = AXElementInfo(role: "AXButton", title: "Send", x: 880, y: 490, w: 40, h: 20)
        info.n = 1
        // launchd's pid: with no target app, dry-run refuses it before any AX read.
        let snap = ElementSnapshot(role: "AXButton", name: "Send", frame: [880, 490, 40, 20], enabled: true, pid: 1)
        let table = s.tables.add([ElementEntry(info: info, actionable: true, snapshot: snap, ref: AXNode.application(pid: 1))])
        var done: [(out: ExecOutcome, flying: Bool)] = []
        s.events.commandDone = { _, out in done.append((out, overlay.model.flight != nil)) }
        s.queue = [WireCommand(cmdID: "c1", line: "press #1", frameSeq: 1, mode: "dry-run",
                               element: .init(table: table, n: 1))]
        s.pump()
        await waitUntil { !done.isEmpty }
        let first = try #require(done.first)
        // The executor's answer comes back while the pointer is still on its way.
        #expect(first.out.error == "no_target_app")
        #expect(first.flying || Theme.Motion.reduce)
        #expect(s.executor.postedCount == 0)
        land(overlay.model)
        #expect(ripples.points.isEmpty)
    }

    @MainActor @Test func stopBeforeTheActionReportsCancelsIt() async throws {
        let (s, overlay) = session()
        let ripples = Ripples(overlay.model)
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        s.userStop()  // same main-queue turn: the result can no longer be reported
        overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)
        try await Task.sleep(nanoseconds: 100_000_000)
        #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty)
        #expect(ripples.points.isEmpty)
    }

    /// Events the dry-run executor recorded: what a real run would have posted.
    func recorded(_ s: ClientSession) -> [OSEvent] {
        (s.simulation.poster as? RecordingPoster)?.log.map(\.0) ?? []
    }

    @MainActor @Test func movingTheCropInvalidatesEvenAQueuedClickAndReturningDoesNotRestoreIt() async throws {
        let (s, overlay, _) = try previewing()
        let original = try #require(s.latest)
        let old = s.tables.add([])
        s.pendingElements = (1, original)
        var results = [String: ExecOutcome]()
        s.events.commandDone = { cmd, out in results[cmd.cmd_id] = out }
        let gate = DispatchSemaphore(value: 0)
        s.work.async { gate.wait() }
        s.queue = [WireCommand(cmdID: "waiting", line: "click 90 50", frameSeq: 1, mode: "dry-run")]
        s.pump()
        s.latest?.display.x -= 100
        s.history.record(seq: 2, ts: 0, changedRect: [])
        s.latest = original
        s.history.record(seq: 3, ts: 0, changedRect: [])
        gate.signal()
        await waitUntil { results["waiting"] != nil }
        #expect(results["waiting"]?.error == "stale_target" && recorded(s).isEmpty)
        #expect(s.tables.latest == nil && s.tables.add([]) != old && s.pendingElements == nil)
        for seq in [1, 2, 4] {
            s.handle(Self.safety(EventType.safetyStarted, ["cmd_id": "lost", "target": Self.target, "frame_seq": .number(Double(seq))]))
            #expect(!overlay.model.previewing)
            s.queue.append(WireCommand(cmdID: "old\(seq)", line: "click 90 50", frameSeq: UInt32(seq), mode: "dry-run"))
        }
        s.queue.append(WireCommand(cmdID: "fresh", line: "click 90 50", frameSeq: 3, mode: "dry-run"))
        s.pump()
        await waitUntil { results.count == 5 }
        #expect([1, 2, 4].allSatisfy { results["old\($0)"]?.error == "stale_target" })
        #expect(results["fresh"]?.ok == true && recorded(s).filter { $0.kind == .mouseDown }.count == 1)
    }

    @MainActor @Test func crossDisplayMoveWithdrawsThePreviewAndDropsOldTable() throws {
        let (s, overlay, _) = try previewing()
        let unchanged = s.latest
        s.latest = unchanged
        #expect(overlay.model.previewing && s.history.contains(1))
        s.latest?.display.id = 2
        #expect(!overlay.model.previewing && !s.history.contains(1))
        s.history.record(seq: 2, ts: 0, changedRect: [])
        s.handle(Self.safety(EventType.safetyStarted, ["cmd_id": "wrong", "target": Self.target, "frame_seq": 2]))
        #expect(!overlay.model.previewing)
    }

    /// The user stops while the approved click still waits on the executor
    /// queue: the click itself never runs, not just its result.
    @MainActor @Test func stopWhileTheActionIsQueuedPostsNothing() async throws {
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        // Hold the executor queue so the stop arrives before the click runs.
        let gate = DispatchSemaphore(value: 0)
        s.work.async { gate.wait() }
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(50)) { gate.signal() }
        s.userStop()  // waits on the executor queue, so the queued click runs after the stop
        overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)  // the flight lands
        try await Task.sleep(nanoseconds: 100_000_000)
        #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty)
        #expect(recorded(s).isEmpty)
        #expect(s.executor.postedCount == 0)
    }

    @MainActor @Test(arguments: [true, false]) func interruptAnActiveDrag(takeover: Bool) async throws {
        final class Drag: EventPoster {
            let recording = RecordingPoster()
            let started = DispatchSemaphore(value: 0), resume = DispatchSemaphore(value: 0)
            func post(_ event: OSEvent, to target: PostTarget) throws {
                try recording.post(event, to: target)
                if event.kind == .sleep && event.ms == 50 {
                    started.signal()
                    _ = resume.wait(timeout: .now() + 2)
                }
            }
        }
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureEnabled = false
        let drag = Drag(), s = verifiedSession(config: cfg, poster: drag)
        s.latest = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.history.record(seq: 1, ts: 0, changedRect: nil)
        var result: ExecOutcome?, nack: InputNack?
        s.connection.sentTap = { if $0.type == EventType.inputNack { nack = try? $0.payload(InputNack.self) } }
        s.events.commandDone = { _, out in result = out }
        s.queue = [WireCommand(cmdID: "drag", line: "drag 10 10 300 300", frameSeq: 1, mode: "drive")]
        s.pump()
        var started = false
        await waitUntil { started = drag.started.wait(timeout: .now()) == .success; return started }
        try #require(started)
        if takeover {
            let resume = drag.resume
            DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(50)) { resume.signal() }
            s.userInput(.interrupt)
            #expect(nack == InputNack(scope: .userInput, cmdIDs: ["drag"], released: ["mouse_left"]))
            #expect(result == nil)
        } else {
            s.latest?.display.x += 100
            s.latest?.display.x -= 100
            drag.resume.signal()
            await waitUntil { result != nil }
            #expect(result?.error == "action_unverified" && nack == nil)
        }
        let events = drag.recording.log.map(\.0)
        #expect(events.map(\.kind) == [.mouseMove, .mouseDown, .sleep, .mouseDrag, .mouseUp])
        #expect(events.suffix(2).allSatisfy { $0.x == events.first?.x && $0.y == events.first?.y })
        #expect(!s.inputUnfinished && s.executor.pressedAt == nil)

        s.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": .string("Listening")]))
        result = nil
        s.queue = [WireCommand(cmdID: "next", line: "press tab", frameSeq: nil, mode: "drive")]
        s.pump()
        await waitUntil { result != nil }
        #expect(result?.ok == true && drag.recording.log.suffix(2).map(\.0.kind) == [.keyDown, .keyUp])
    }

    @MainActor @Test func stopWhileResolvingAnAppPreventsTheLaunch() throws {
        var cfg = SessionConfig()
        cfg.captureEnabled = false
        let s = verifiedSession(config: cfg)
        let resolving = DispatchSemaphore(value: 0), gate = DispatchSemaphore(value: 0)
        var launches = 0
        s.executor.resolveOpen = { _ in
            resolving.signal()
            _ = gate.wait(timeout: .now() + 2)
            return .app(path: "/tmp/FixtureApp.app")
        }
        s.executor.performOpen = { _, _ in launches += 1; return "stub" }
        s.queue = [WireCommand(cmdID: "open", line: "open \"FixtureApp\"", frameSeq: nil, mode: "background")]
        s.pump()
        try #require(resolving.wait(timeout: .now() + 2) == .success)
        DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(50)) { gate.signal() }
        s.userStop()
        #expect(launches == 0 && !s.inputUnfinished)
    }

    /// Every stop path drops a click still waiting on the executor queue, not
    /// only the Stop button: Esc twice, a takeover with the mouse or keyboard,
    /// and a spoken "stop" (the brain answers it with the Paused label).
    @MainActor @Test func everyStopPathDropsTheQueuedAction() async throws {
        let paths: [(String, (ClientSession) -> Void)] = [
            ("Esc twice", { $0.userInput(.killAll) }),
            ("takeover", { $0.userInput(.interrupt) }),
            ("spoken stop", {
                $0.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": .string("Paused")]))
            }),
        ]
        for (name, stop) in paths {
            let (s, overlay) = session()
            overlay.model.advance(pointer: .zero)
            var done = 0
            s.events.commandDone = { _, _ in done += 1 }
            let gate = DispatchSemaphore(value: 0)
            s.work.async { gate.wait() }
            s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
            s.pump()
            DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(50)) { gate.signal() }
            stop(s)
            overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)
            try await Task.sleep(nanoseconds: 100_000_000)
            #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty, "\(name)")
            #expect(recorded(s).isEmpty, "\(name)")
            #expect(s.executor.postedCount == 0, "\(name)")
        }
    }
}
