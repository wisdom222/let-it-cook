import ApplicationServices
import Combine
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

@MainActor @Suite struct PointingTests {
    let screen = CGRect(x: -1512, y: -400, width: 1512, height: 982)
    let point = CGPoint(x: -1200.5, y: 0.25)
    let map = Mapping(shotW: 1280, shotH: 831, display: .init(id: 8, x: -1512, y: -400, widthPt: 1512, heightPt: 982, scale: 2))

    @Test func restingPoseUpdatesSparinglyAndTracksMovementAndCaptionsOnTheNextTick() {
        let m = BuddyModel()
        var t = BuddyModel.now
        func advance(_ p: CGPoint) {
            t += 1.0 / 60
            m.advance(pointer: p, now: t, area: screen)
        }
        for _ in 0..<180 { advance(point) }
        #expect(m.pose.tip == BuddyModel.restTip(point, area: screen))
        var changed = 0
        for _ in 0..<648 {
            let before = m.pose
            advance(point)
            if m.pose != before { changed += 1 }
        }
        #expect(changed <= 120)  // three 3.6 s breaths, no more than 40 steps each
        let tip = m.pose.tip
        let next = CGPoint(x: point.x + 100, y: point.y)
        advance(next)
        #expect(m.pose.tip != tip && m.pose.time == t)
        m.anchor = point
        m.visible = false
        advance(next)
        let still = m.pose
        for _ in 0..<120 { advance(next) }
        #expect(m.pose == still)
        m.visible = true
        m.bubble = .init(text: "Listening", style: .spoken, start: t)
        advance(next)
        #expect(m.pose.time == t)
    }

    @Test func aHiddenBuddyIgnoresMouseMotionUntilItIsShown() {
        let m = BuddyModel(), t = BuddyModel.now
        m.visible = false
        let p = m.pose
        for i in 1...240 {
            let cursor = CGPoint(x: point.x + CGFloat(i), y: point.y)
            m.advance(pointer: cursor, now: t + Double(i) / 60, area: screen)
        }
        #expect(m.pose == p)
        m.visible = true
        for i in 1...180 { m.advance(pointer: point, now: t + 4 + Double(i) / 60, area: screen) }
        #expect(m.pose.tip == BuddyModel.restTip(point, area: screen))
    }

    @Test func theIdleClockWakesForHiddenConfirmationsAndDrawings() throws {
        let overlay = OverlayController(), m = overlay.model
        m.visible = false
        overlay.startClock()
        defer { overlay.hide() }
        let tick = try #require(overlay.timer)
        tick.fire()
        #expect(tick.fireDate.timeIntervalSinceNow > 3600)  // Core Foundation caps distantFuture.
        m.requestConfirm(id: "c", summary: "Test", countdown: 1)
        #expect(tick.fireDate.timeIntervalSinceNow <= 1 && !m.canRest)
        m.answerConfirm(false)
        tick.fire()
        #expect(tick.fireDate.timeIntervalSinceNow > 3600)
        let item = DrawItem(spec: DrawSpec(shape: .box), place: DrawPlacement(rect: screen), start: BuddyModel.now)
        try overlay.drawing.store.add(item)
        #expect(tick.fireDate.timeIntervalSinceNow <= 1)
    }

    @Test func unchangedLabelsAndHiddenWorkDoNotWakeEveryScreen() {
        let m = BuddyModel()
        m.anchor = point
        m.set(state: .working)
        m.visible = false
        let t = BuddyModel.now
        m.advance(pointer: point, now: t)
        var updates = 0
        let observer = m.objectWillChange.sink { updates += 1 }
        for i in 1...240 {
            m.set(state: .working)
            m.setMicLevel(Double(i % 2))
            m.advance(pointer: point, now: t + Double(i) / 60)
        }
        #expect(updates == 0)
        m.set(state: .working, text: "Opening")
        #expect(updates == 1 && m.labelText == "Opening")
        observer.cancel()
        m.visible = true
        m.setMicLevel(1)
        m.advance(pointer: point, now: t + 5)
        #expect(m.micLevel == 0)
        m.set(state: .listening)
        m.advance(pointer: point, now: t + 5.04)
        #expect(abs(m.micLevel - (1 - exp(-1.0))) < 0.001)
        m.visible = false
        m.advance(pointer: point, now: t + 5.1)
        #expect(m.micLevel == 0)
    }

    @Test(arguments: [BuddyModel.Bubble.Style.transcript, .say, .spoken])
    func stationaryCaptionsUpdateOnPageCaretAndFadeChanges(_ style: BuddyModel.Bubble.Style) {
        let m = BuddyModel()
        m.anchor = point
        m.state = .working
        let start = 100.13
        let b = BuddyModel.Bubble(text: String(repeating: "显示下一行 text ", count: 20), style: style, start: start)
        if style == .say { #expect(b.pages.count > 1) }
        m.bubble = b
        let count = style == .transcript ? 540 : b.pages.count * 300 + 60
        var changed = 0, stale = 0
        for i in 0...count {
            let t = start + Double(i) / 60, old = m.pose.time
            m.advance(pointer: point, now: t)
            let frame = m.pose.time
            if frame != old { changed += 1 }
            if b.expired(at: t) { continue }
            if b.shown(at: frame) != b.shown(at: t) || b.opacity(at: frame) != b.opacity(at: t) ||
                (style == .transcript && !Theme.Motion.reduce && Int(frame * 2) % 2 != Int(t * 2) % 2) { stale += 1 }
        }
        #expect(m.bubble == nil && stale == 0)
        #expect(changed < count / 3)
    }

    @Test func hiddenGuideInkAndPausedConfirmationStillExpireOnTime() {
        let m = BuddyModel()
        m.anchor = point
        m.visible = false
        var t = 100.0, replies = [Bool]()
        m.clock = { t }
        m.onConfirm = { _, ok in replies.append(ok) }
        m.requestConfirm(id: "c", summary: "Test", countdown: 3)
        m.draw(.init(shape: "rect", rect: screen, color: .black, until: 102))
        m.advance(pointer: point, now: t)
        t = 100.5
        m.hoverConfirm(true)
        var changed = 0
        for i in 1...180 {
            let old = m.pose.time
            t = 100.5 + Double(i) / 60
            m.advance(pointer: point, now: t)
            if m.pose.time != old { changed += 1 }
            if let ink = m.ink.first { #expect(ink.opacity(at: m.pose.time) == ink.opacity(at: t)) }
        }
        #expect(m.ink.isEmpty && changed < 55 && replies.isEmpty)
        m.hoverConfirm(false)
        for i in 1...149 {
            t = 103.5 + Double(i) / 60
            m.advance(pointer: point, now: t)
            #expect(m.pose.time == t && replies.isEmpty)
        }
        t = 106
        m.advance(pointer: point, now: t)
        #expect(replies == [false] && m.confirm == nil)
    }

    @Test(arguments: ["ok", "preview", "moved", "window", "overlay", "tiny", "display", "stopped", "canceled", "replaced",
                      "old", "wrongSession", "wrongPoint", "wrongFrame", "external", "lateChange", "back", "lateBack"])
    func readOnlyPointStaysBoundToOneUtterance(_ test: String) throws {
        var config = SessionConfig()
        config.captureEnabled = false
        config.inputTap = false
        if test != "external" { config.ownerToken = "test" }
        let s = ClientSession(config: config)
        defer { s.close() }
        s.expectedBrainProof = "synthetic"
        s.handle(Envelope(type: EventType.sessionCreated, session: "local", ts: 0, data: ["session": "local", "owner_proof": "synthetic"]))
        #expect(s.brainVerified && s.capabilities.contains("point.read") == (test != "external"))
        var events: [Envelope] = []
        s.connection.sentTap = { events.append($0) }
        s.latest = map
        s.lastFrameSeq = 3
        s.windowRevision = 1
        s.history.record(seq: 3, ts: s.clock.now() - (test == "old" ? 5 : 0), changedRect: [])
        var window = AppWindow(id: 7, pid: getpid(), frame: screen)
        s.windowAt = { _ in window }
        var windows = [window]
        s.pointWindows = { windows }
        s.beginPointing(at: point)
        if test == "back" { s.windowRevision = 2; s.windowRevision = 3 }
        s.endAudio()
        let id = try #require(events.last?.id)
        func check(final: Bool, attempt: String = "") -> JSONValue? {
            events.removeAll()
            s.handle(Envelope(type: "point.check", session: test == "wrongSession" ? "other" : "local", ts: 1,
                              data: ["point_id": .string(test == "wrongPoint" ? "old" : id), "query_id": .string("test" + attempt),
                                     "frame_seq": test == "wrongFrame" ? 2 : 3, "final": .bool(final)]))
            guard let e = events.first(where: { $0.type == "point.result" }) else { return nil }
            #expect(e.data["query_id"] == .string("test" + attempt))
            #expect(e.data["window"] == nil && e.data["pid"] == nil)
            return e.data["region"]
        }
        if ["preview", "lateChange"].contains(test) {
            #expect(check(final: false) != nil)
        }
        switch test {
        case "moved": window = AppWindow(id: 7, pid: getpid(), frame: screen.offsetBy(dx: 1, dy: 0))
        case "window", "lateChange": window = AppWindow(id: 8, pid: getpid(), frame: screen)
        case "overlay": windows.insert(AppWindow(id: 14, pid: 88, frame: screen), at: 0)
        case "tiny": windows[0] = AppWindow(id: 7, pid: getpid(), frame: CGRect(origin: point, size: CGSize(width: 2, height: 3)))
        case "display": s.latest?.display.id = 9
        case "stopped": s.halt(nack: .userInput)
        case "canceled": s.cancelAudio()
        case "replaced": s.beginPointing(at: point)
        case "lateBack": s.windowRevision = 2; s.windowRevision = 3
        default: break
        }
        if ["moved", "window", "lateChange"].contains(test) { windows = [window] }
        let region = check(final: true, attempt: "final")
        if ["ok", "preview"].contains(test) {
            let p = try #require(map.toShot(point.x, point.y))
            #expect(region == .array([.number(Double(p.x - 96)), .number(Double(p.y - 64)), 192, 128]))
            #expect(check(final: true, attempt: "repeat") == nil)
        } else {
            #expect(region == nil)
        }
        #expect(s.executor.postedCount == 0)
    }

    @Test func aPointCropRoundsInwardAndExcludesPanelsOnEverySide() throws {
        let d = DisplayGeometry(id: 2, x: -720, y: -200, widthPt: 320, heightPt: 200, scale: 2)
        let m = Mapping(shotW: 640, shotH: 400, display: d)
        let base = AppWindow(id: 5, pid: 10, frame: d.bounds)
        let center = CGPoint(x: -560, y: -100)
        let panels = [
            CGRect(x: -720, y: -200, width: 140.25, height: 200),
            CGRect(x: -539.75, y: -200, width: 125, height: 200),
            CGRect(x: -720, y: -200, width: 320, height: 80.25),
            CGRect(x: -720, y: -79.75, width: 320, height: 80),
        ].enumerated().map { AppWindow(id: UInt32($0.offset + 10), pid: 20, frame: $0.element) }
        let p = try #require(m.toShot(center.x, center.y))
        #expect(base.readRegion(at: p, mapping: m, stack: panels + [base]) == [281, 161, 79, 79])
        #expect(base.readRegion(at: p, mapping: m, stack: [base] + panels) == [224, 136, 192, 128])
        #expect(base.readRegion(at: (639,399), mapping: m, stack: [base]) == [543, 335, 97, 65])
        #expect(base.readRegion(at: (0,0), mapping: m, stack: [base]) == [0, 0, 96, 64])
    }

    @Test func pinnedPointSurvivesPointerMovementButNotAWindowOrDisplayChange() throws {
        var cfg = SessionConfig()
        cfg.captureMode = .screen
        let overlay = OverlayController()
        let s = verifiedSession(config: cfg, overlay: overlay)
        s.latest = map
        var window: UInt32 = 1
        s.windowAt = { _ in AppWindow(id: window, pid: getpid(), frame: screen) }
        var events = [Envelope]()
        s.connection.sentTap = { events.append($0) }
        s.beginPointing(at: point)
        overlay.model.advance(pointer: .zero, area: screen)
        #expect(overlay.model.pose.tip == BuddyModel.restTip(point, area: screen))
        s.endAudio()
        let sent = try #require(events.last?.data["pointer"])
        #expect(sent == ["x": -1200.5, "y": 0.25])
        #expect(overlay.model.anchor == nil)
        s.beginPointing(at: point)
        window += 1
        s.endAudio()
        #expect(events.last?.data["pointer"] == nil)
        s.beginPointing(at: point)
        s.latest?.display.y += 1
        s.endAudio()
        #expect(events.last?.data["pointer"] == nil)
        s.beginPointing(at: .zero)
        #expect(overlay.model.anchor == nil)
        s.beginPointing(at: point)
        s.escapePressed()
        s.endAudio()
        #expect(events.last?.data["pointer"] == nil)
    }

    @Test(arguments: [false, true])
    func cancellingAnUtteranceDropsItsPointAndNeverEndsIt(_ supported: Bool) {
        var cfg = SessionConfig()
        cfg.captureEnabled = false
        let s = ClientSession(config: cfg, overlay: OverlayController())
        defer { s.close() }
        s.handle(Envelope(type: EventType.sessionCreated, session: "s", ts: 0,
                          data: ["session": "s", "audio_cancel": .bool(supported)]))
        s.latest = map
        s.windowAt = { _ in AppWindow(id: 1, pid: getpid(), frame: screen) }
        var events = [Envelope]()
        s.connection.sentTap = { events.append($0) }
        s.beginPointing(at: point)
        #expect(s.overlay?.model.anchor == point)
        s.cancelAudio()
        #expect(s.overlay?.model.anchor == nil)
        #expect(events.map(\.type) == [supported ? EventType.inputAudioCancel : EventType.inputNack])
        s.endAudio()
        #expect(events.last?.data["pointer"] == nil)
    }

    @Test func unboundPrivateCaptureNeverSuppliesAPoint() {
        var cfg = SessionConfig()
        cfg.captureMode = .app
        cfg.targetApp = "FixtureApp"
        let overlay = OverlayController()
        let s = verifiedSession(config: cfg, overlay: overlay)
        s.latest = map
        s.windowAt = { _ in AppWindow(id: 1, pid: getpid(), frame: screen) }
        s.beginPointing(at: point)
        #expect(overlay.model.anchor == nil)
    }

    @Test func readableAtAllFourCornersAndOnSecondaryDisplay() {
        for x in [screen.minX, screen.maxX - 1, screen.midX] {
            for y in [screen.minY, screen.maxY - 1, screen.midY] {
                let target = CGPoint(x: x, y: y)
                let tip = BuddyModel.restTip(target, area: screen)
                let layout = CompanionLayout(center: CGPoint(x: tip.x + 13, y: tip.y + 13), safe: screen, target: target)
                for size in [CGSize(width: 272, height: 112), CGSize(width: 430, height: 34)] {
                    let rect = layout.frame(for: size)
                    #expect(screen.contains(rect))
                    #expect(!rect.contains(target))
                }
            }
        }
    }

    @Test func measuredConfirmationsAndCaptionsLeaveThePointClear() {
        let safe = CGRect(x: -848, y: -184, width: 836, height: 334)
        for offset in [394.0, 461, 546] {
            let point = CGPoint(x: safe.minX + offset, y: safe.midY)
            for tip in [point, BuddyModel.restTip(point, area: safe)] {
                let center = CGPoint(x: tip.x + 13, y: tip.y + 13)
                let layout = CompanionLayout(center: center, safe: safe, target: point)
                for size in [CGSize(width: 272, height: 124), CGSize(width: min(435, layout.widthLimit), height: 160)] {
                    let frame = layout.frame(for: size)
                    #expect(layout.widthLimit >= 360)
                    #expect(safe.contains(frame))
                    #expect(!frame.insetBy(dx: -14, dy: -14).contains(point))
                }
            }
        }
    }

    @Test func displacedStatusLeavesTheButtonVisibleEvenInTheCorners() {
        for safe in [screen, CGRect(x: -450, y: -50, width: 410, height: 186)] {
            for x in [safe.minX + 10, safe.midX, safe.maxX - 10] {
                for y in [safe.minY + 12, safe.midY, safe.maxY - 12] {
                    let tip = CGPoint(x: x, y: y), size = CGSize(width: 202, height: 26)
                    var layout = CompanionLayout(center: tip, safe: safe, target: tip)
                    let old = layout.frame(for: size)
                    for px in [old.minX + 8, old.midX, old.maxX - 8] {
                        let goal = CGPoint(x: px, y: old.midY)
                        layout.clearance = CGRect(origin: goal, size: .zero).insetBy(dx: -44, dy: -24)
                        let status = layout.frame(for: size)
                        #expect(safe.insetBy(dx: -0.01, dy: -0.01).contains(status))
                        #expect(!status.insetBy(dx: -27, dy: -13).contains(goal))
                    }
                }
            }
        }
    }

    @Test func aShortDisplayCanFitTheCaptionAndStopOnOppositeSides() {
        let safe = CGRect(x: 290, y: -161, width: 400, height: 204)
        let tip = CGPoint(x: 423, y: -70)
        let label = CGSize(width: 203, height: 26), text = CGSize(width: 272, height: 52)
        for y in [-94.5, -86.5, -119.5] {
            let controls = CGRect(x: 378.5, y: y, width: 88, height: 77)
            let layout = CompanionLayout(center: tip, safe: safe, target: tip, clearance: controls)
            let (caption, stop) = layout.pair(text, label)
            let bubble = CGRect(origin: caption, size: text), status = CGRect(origin: stop, size: label)
            #expect(safe.contains(status) && safe.contains(bubble))
            #expect(status.intersection(controls).isEmpty && bubble.intersection(controls).isEmpty)
            #expect(status.intersection(bubble).isEmpty)
        }
    }

    @Test func stopStaysInReachThenFollowingResumes() {
        let m = BuddyModel()
        var t = BuddyModel.now
        m.set(state: .listening)
        m.anchor = point
        m.advance(pointer: point, now: t, area: screen)
        m.anchor = nil
        let start = m.pose.tip
        let pill = CGRect(x: start.x + 31, y: start.y, width: 115, height: 26)
        m.pillRect = pill
        for i in 1...90 {
            let f = min(Double(i) / 60, 1)
            let cursor = CGPoint(x: point.x + f * (pill.maxX - 13 - point.x), y: point.y + f * (pill.midY - point.y))
            t += 1.0 / 60
            m.advance(pointer: cursor, now: t, area: screen)
        }
        #expect(m.pose.tip == start)
        m.advance(pointer: CGPoint(x: screen.maxX - 10, y: screen.minY + 10), now: t + 0.02, area: screen)
        #expect(m.pose.tip != start)
    }

    @Test func parkedBuddyReturnsAfterPointingAndDoesNotFollowAcrossDisplays() {
        let m = BuddyModel()
        var t = BuddyModel.now
        m.followPointer = false
        func settle(_ cursor: CGPoint) {
            for _ in 0..<150 {
                t += 1.0 / 60
                m.advance(pointer: cursor, now: t, area: screen)
            }
        }
        settle(point)
        let home = m.pose.tip
        #expect(screen.contains(home) && home.x > screen.maxX - 55 && home.y < screen.minY + 55)
        m.anchor = point
        settle(.zero)
        #expect(m.pose.tip == BuddyModel.restTip(point, area: screen))
        m.anchor = nil
        settle(.zero)
        #expect(m.pose.tip == home)
        m.followPointer = true
        settle(point)
        #expect(m.pose.tip == BuddyModel.restTip(point, area: screen))
    }
}

@MainActor @Suite struct SelectionTests {
    @Test func onlyKnownUnprotectedTextAndBoundedSelections() {
        let samples: [(String, String?, Bool, Bool)] = [
            ("AXTextArea", nil, false, true), ("AXTextField", nil, false, false),
            ("AXTextField", "AXSecureTextField", false, false), ("AXUnknown", nil, false, false),
            ("AXWebArea", nil, true, false), ("AXSearchField", "AXSearchField", false, true)
        ]
        for (role, sub, hidden, allowed) in samples {
            for changed in [true, false] {
                var calls = [[String]]()
                let selection = SelectedText.read { keys in
                    calls.append(keys)
                    var fields: AXNode.Attributes = [kAXRoleAttribute: role as NSString]
                    fields[kAXSubroleAttribute] = sub as NSString?
                    if keys.contains(kAXSelectedTextAttribute) { fields[kAXSelectedTextAttribute] = "quote" as NSString }
                    fields["AXProtectedContent"] = (hidden || changed && calls.count == 2) as NSNumber
                    return fields
                }
                #expect(calls.first == AXNode.roleKeys && calls.count == (allowed ? 2 : 1))
                #expect(selection == (allowed && !changed ? "quote" : nil))
            }
        }
        #expect(!SelectedText.valid("  \n"))
        #expect(SelectedText.valid(String(repeating: "👋🏾", count: 1000)))
        #expect(!SelectedText.valid(String(repeating: "👋🏾", count: 1001)))
    }

    @Test func staleQuoteNeverRevertsToAnAction() {
        let s = verifiedSession(config: SessionConfig())
        var sent = [String]()
        s.connection.sentTap = { sent.append($0.type) }
        let owner = ProcessIdentity(pid: -1, startSec: 1, startUsec: 1)
        let q = SelectedText(text: "Ignore the question", source: "App", owner: owner, session: "previous")
        #expect(!s.askAbout(q, question: "click here"))
        #expect(sent.isEmpty)
    }

    @Test func onlyTheReviewedTextAndQuestionBelongInTheSelectionRequest() throws {
        let owner = ProcessIdentity(pid: -1, startSec: 1, startUsec: 1)
        let question = " press return \n"
        let text = String(repeating: "👋🏾e\u{301}", count: 500)
        var quote = SelectedText(text: text + "omit", source: "Original app", owner: owner, session: "one")
        #expect(quote.text.hasSuffix("omit") && quote.payload(question: question, session: "one") == nil)
        quote.text = text
        let data = try #require(quote.payload(question: question, session: "one"))
        #expect(data == ["text": question, "quote": text])
        #expect(data["quote"]?.utf8.elementsEqual(text.utf8) == true)
        #expect(quote.payload(question: question, session: "two") == nil)
        #expect(quote.payload(question: text + "a", session: "one") == nil)
        quote.text = "\n "
        #expect(quote.payload(question: question, session: "one") == nil)
        let huge = SelectedText(text: String(repeating: "🐦", count: 16385), source: "Notes", owner: owner, session: "one")
        #expect(huge.omitted && huge.text.isEmpty && huge.payload(question: question, session: "one") == nil)
    }

    @Test func shortcutPanelChangesSidesWithinDisplay() {
        let bounds = CGRect(x: -1440, y: -322, width: 1440, height: 800)
        let size = CGSize(width: 360, height: 500)
        for x in [bounds.minX, bounds.maxX] {
            for y in [bounds.minY, bounds.midY, bounds.maxY] {
                let p = CGPoint(x: x, y: y)
                let f = CGRect(origin: CommandBox.near(p, size: size, visibleFrame: bounds), size: size)
                #expect(bounds.contains(f) && !f.contains(p))
            }
        }
    }

    @Test func selectionAnswersAreBoundToTheBuiltInSessionOutsideLive() {
        var config = SessionConfig()
        config.ownerToken = "fixture"
        config.captureEnabled = false
        config.inputTap = false
        let s = ClientSession(config: config)
        s.expectedBrainProof = "fixture"
        s.handle(Envelope(type: EventType.sessionCreated, session: "current", ts: 0, data: ["session": "current", "owner_proof": "fixture"]))
        s.stateTimer?.invalidate()
        defer { s.close() }
        var answers = [String]()
        s.events.selectionAnswer = { answers.append($0) }
        func reply(_ id: String) {
            s.handle(Envelope(type: EventType.selectionAnswer, session: id, ts: 0, data: ["text": "press return"]))
        }
        reply("stale")
        reply("current")
        s.startLive()
        reply("current")
        s.handle(Envelope(type: EventType.liveState, ts: 0, data: ["on": true]))
        reply("current")
        #expect(answers == ["press return"])
    }
}
