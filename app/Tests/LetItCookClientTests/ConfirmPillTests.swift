import AppKit
import CoreGraphics
import Foundation
import Testing

@testable import LetItCookClient
import LetItCookCore

/// The confirmation pill never says yes on its own: Now has no Return shortcut,
/// ignores the first 0.5 s, ignores input Let it Cook posted (tagged, or while
/// the executor acts), and every approval is logged with its source. No
/// event is posted: CGEvents are built only to read their fields.
@Suite struct ConfirmPillTests {
    final class Box: @unchecked Sendable {
        var t = 100.0
        var injected: String?
        var answers: [(String, Bool)] = []
        var log: [String] = []
    }

    func model() -> (BuddyModel, Box) {
        let m = BuddyModel()
        let b = Box()
        m.clock = { b.t }
        m.injectedReason = { b.injected }
        m.onConfirm = { id, ok in b.answers.append((id, ok)) }
        m.onLog = { b.log.append($0) }
        m.requestConfirm(id: "c1", summary: "Press Send", countdown: 10)
        return (m, b)
    }

    @Test func hidingTheBuddyKeepsConfirmationAvailableAndItsDeadlineIntact() {
        let (m, b) = model()
        m.visible = false
        #expect(m.showsPill)
        m.advance(pointer: .zero, now: b.t + 11)
        #expect(b.answers.count == 1 && b.answers[0].0 == "c1" && !b.answers[0].1)
        #expect(!m.showsPill)
        m.set(state: .working)
        #expect(!m.showsPill)
        m.visible = true
        #expect(m.showsPill)
    }

    @MainActor @Test func retiringTheOverlayDeclinesEvenAHoveredRequestAndClearsHitAreas() {
        let (m, b) = model()
        let overlay = OverlayController(model: m)
        let old = CGRect(x: -612, y: 100, width: 380, height: 42)
        m.preview(to: old.origin, id: "c1")
        m.pillRect = old
        overlay.drawing.store.cardFrames["note"] = old
        b.t += 1
        m.hoverConfirm(true)
        overlay.hide()
        #expect(m.confirm == nil && m.pillRect == nil && !m.previewing)
        #expect(overlay.drawing.store.cardFrames.isEmpty)
        m.answerConfirm(true, source: .click)
        #expect(b.answers.count == 1 && b.answers.first?.1 == false)
    }

    @Test func editingASpokenSearchCanOnlyDeclineAndAskForFreshReview() {
        let (m, b) = model()
        var edits = [String]()
        m.onSearchEdit = { edits.append("\($0)/\($1)") }
        m.editSearch("c1")
        #expect(m.confirm?.editing == false)
        m.requestConfirm(id: "first", summary: "Search for “jv”", countdown: 10, searchTerm: "jv")
        b.t += 1
        m.editSearch("first", replacement: "wrong")
        b.injected = "synthesized input"
        m.editSearch("first")
        #expect(m.confirm?.editing == false)
        b.injected = nil
        m.editSearch("first")
        m.answerConfirm(true, source: .accessibility)
        #expect(m.confirm?.editing == true && b.answers.isEmpty)
        for invalid in ["", "  ", "a  b", "a\nb", "a」b", "password", String(repeating: "x", count: 41)] {
            m.editSearch("first", replacement: invalid)
        }
        b.injected = "agent"
        m.editSearch("first", replacement: "wrong")
        b.injected = nil
        m.editSearch("different", replacement: "wrong")
        m.editSearch("first", replacement: "Jev")
        #expect(edits == ["first/Jev"] && b.answers.isEmpty && m.confirm == nil)
        m.requestConfirm(id: "second", summary: "Search for “Jev”", countdown: 10)
        m.editSearch("first", replacement: "late")
        m.answerConfirm(true)
        #expect(b.answers.isEmpty && edits.count == 1)
        b.t += 1
        m.answerConfirm(true, source: .click)
        #expect(b.answers.count == 1 && b.answers[0].0 == "second" && b.answers[0].1)
    }

    @MainActor @Test func correctionsRequirePrivateAuthenticatedSearchRequests() {
        for blocked in ["", "external", "screen", "sharing", "unverified", "command"] {
            var cfg = SessionConfig()
            cfg.ownerToken = blocked == "external" ? nil : "test"
            cfg.targetApp = blocked == "screen" ? nil : "Notes"
            cfg.captureMode = blocked == "screen" ? .screen : .app
            cfg.capture.includeOwnWindows = blocked == "sharing"
            let overlay = OverlayController()
            overlay.model.injectedReason = { nil }  // Synthetic user, independent of other concurrent input tests.
            let session = ClientSession(config: cfg, overlay: overlay)
            session.brainVerified = blocked != "unverified"
            var request = ConfirmRequest(confirmID: "one", cmdID: blocked == "command" ? "cmd" : nil,
                                         summary: "Search for “天气”", countdown: 10)
            request.search_term = "天气"
            session.confirm(request)
            #expect((overlay.model.confirm?.searchTerm == "天气") == blocked.isEmpty)
            var sent = [Envelope]()
            session.connection.sentTap = { sent.append($0) }
            overlay.model.editSearch("one")
            overlay.model.editSearch("one", replacement: "上海 天气")
            #expect(sent.count == (blocked.isEmpty ? 1 : 0))
            if let reply = sent.first {
                #expect(reply.type == "confirm.reply")
                #expect((try? reply.payload(ConfirmReply.self)) == ConfirmReply(confirmID: "one", approved: false, correction: "上海 天气"))
            }
        }
    }

    @MainActor @Test(arguments: ["edit", "revised", "host", "private", "sharing", "secure", "unverified", "command", "headless"])
    func aBrowserSearchAllowsAnEditOnlyOnThePairedScreen(_ scenario: String) throws {
        var cfg = SessionConfig()
        cfg.mode = .background
        cfg.ownerToken = "fixture"
        cfg.autoConfirm = true
        cfg.captureMode = scenario == "private" ? .app : .screen
        cfg.capture.includeOwnWindows = scenario == "sharing"
        let overlay = OverlayController()
        overlay.model.injectedReason = { nil }
        let s = ClientSession(config: cfg, overlay: scenario == "headless" ? nil : overlay)
        s.brainVerified = scenario != "unverified"
        s.secureInput = { scenario == "secure" }
        s.readingFocus = true
        var sent = [Envelope]()
        s.connection.sentTap = { if $0.type == EventType.confirmReply { sent.append($0) } }
        var r = ConfirmRequest(confirmID: "one", cmdID: scenario == "command" ? "cmd" : nil,
                               summary: "Send “Swift” to github.com in your browser?", countdown: 10)
        r.search_host = scenario == "host" ? "github.com.example.org" : "github.com"
        if scenario != "revised" { r.search_term = "Swift" }
        s.confirm(r)
        let model = overlay.model
        if scenario == "revised" {
            #expect(model.confirm?.summary == r.summary && model.confirm?.searchTerm == nil && sent.isEmpty)
            model.answerConfirm(false)
        } else if scenario == "edit" {
            #expect(model.confirm?.searchTerm == "Swift" && sent.isEmpty)
            model.editSearch("one")
            model.editSearch("one", replacement: "Swift UI")
        }
        #expect(model.confirm == nil)
        if scenario == "unverified" {
            #expect(sent.isEmpty)  // no traffic before the owner proof
            return
        }
        let reply = try #require(sent.first).payload(ConfirmReply.self)
        #expect(sent.count == 1 && !reply.approved)
        #expect(reply.correction == (scenario == "edit" ? "Swift UI" : nil))
    }

    @MainActor @Test(arguments: [SecureFieldMask.Hold.movingDisplay, .noAccess, .captureStopped])
    func losingTheScreenDeclinesOpenAndLateApprovals(_ reason: SecureFieldMask.Hold) {
        let overlay = OverlayController()
        let s = verifiedSession(config: SessionConfig(), overlay: overlay)
        defer { s.close() }
        var sent = [Envelope]()
        s.connection.sentTap = { sent.append($0) }
        overlay.model.onConfirm = { id, ok in
            s.send(EventType.confirmReply, ConfirmReply(confirmID: id, approved: ok))
        }
        defer { overlay.model.onConfirm = nil }
        for id in ["open", "late"] {
            s.confirm(ConfirmRequest(confirmID: id, cmdID: id, summary: "Send", countdown: 10))
            s.heldFrames(reason, since: 0)
            #expect(overlay.model.confirm == nil)
        }
        #expect(sent.map(\.type) == [EventType.clientState, EventType.confirmReply, EventType.confirmReply])
        let answers = sent.compactMap { try? $0.payload(ConfirmReply.self) }
        #expect(answers == ["open", "late"].map { ConfirmReply(confirmID: $0, approved: false) })
    }

    @Test func nowIgnoresTheFirstHalfSecond() {
        let (m, b) = model()
        b.t = 100.4
        m.answerConfirm(true, source: .click)
        #expect(m.confirm != nil && b.answers.isEmpty)  // still waiting for the user
        #expect(b.log == ["confirmation c1: approval by click ignored: it came less than 0.5 s after the pill appeared"])
        b.t = 100.6
        m.answerConfirm(true, source: .click)
        #expect(m.confirm == nil && b.answers.count == 1 && b.answers[0] == ("c1", true))
    }

    @Test func lateClickCannotBeatTheTimeoutBetweenAnimationFrames() {
        let (m, b) = model()
        b.t = 105
        m.hoverConfirm(true)
        b.t = 108
        m.hoverConfirm(false)
        b.t = 113
        m.answerConfirm(true, source: .click)
        #expect(m.confirm == nil && b.answers.count == 1 && b.answers[0] == ("c1", false))
        #expect(b.log.isEmpty)
    }

    @Test func inputLetItCookPostedNeverApproves() {
        for reason in ["the event was posted by Let it Cook", "Let it Cook was posting input"] {
            let (m, b) = model()
            b.t = 105
            b.injected = reason
            for source in [BuddyModel.ConfirmSource.click, .key, .accessibility, .program] {
                m.answerConfirm(true, source: source)
            }
            #expect(m.confirm != nil && b.answers.isEmpty)
            #expect(b.log.count == 4 && b.log.allSatisfy { $0.hasSuffix("ignored: \(reason)") })
            // A "no" always counts, whatever sent it.
            m.answerConfirm(false, source: .key)
            #expect(m.confirm == nil && b.answers.count == 1 && b.answers[0] == ("c1", false))
        }
    }

    @Test func everyApprovalIsLoggedWithItsSource() {
        for (source, words) in [(BuddyModel.ConfirmSource.click, "click"), (.key, "key"),
                                (.accessibility, "accessibility action")] {
            let (m, b) = model()
            b.t = 101
            m.answerConfirm(true, source: source)
            #expect(b.log == ["confirmation c1 approved (\(words))"])
            #expect(b.answers.count == 1 && b.answers[0].1)
        }
        // A cancel is not an approval: nothing to log.
        let (m, b) = model()
        m.answerConfirm(false)
        #expect(b.log.isEmpty)
    }

    /// Return still on its way from the agent's typed line must not press Now:
    /// the pill has Esc for Cancel and no default action. (Read from the
    /// source: SwiftUI does not expose a view's shortcuts.)
    @Test func nowHasNoReturnShortcut() throws {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("Sources/LetItCookClient/UI/BuddyViews.swift")
        let source = try String(contentsOf: file, encoding: .utf8)
        let start = try #require(source.range(of: "public struct ConfirmPill: View {"))
        let end = try #require(source.range(of: "struct PillTextButton", range: start.upperBound..<source.endIndex))
        let pill = String(source[start.lowerBound..<end.lowerBound])
        #expect(!pill.contains(".defaultAction"))
        #expect(pill.contains(".keyboardShortcut(.cancelAction)"))
    }

    // MARK: Let it Cook's own input

    @Test func theExecutorMarksTheTimeItActs() {
        let tracker = InjectedInput()
        var t = 50.0
        tracker.clock = { t }
        #expect(!tracker.posting)
        tracker.begin()
        #expect(tracker.posting)
        tracker.begin()
        tracker.end()
        #expect(tracker.posting)  // the outer one still runs
        tracker.end()
        t += InjectedInput.grace / 2
        #expect(tracker.posting)  // events still in flight
        t += InjectedInput.grace
        #expect(!tracker.posting)
    }

    @Test func anExecutedLineCountsAsPosting() {
        let tracker = InjectedInput()
        var t = 50.0
        tracker.clock = { t }
        let e = Executor(mode: .drive, poster: RecordingPoster())
        e.injected = tracker
        _ = e.execute(.press(keys: ["return"]), mapping: nil)
        #expect(tracker.posting)
        t += 1
        #expect(!tracker.posting)
    }

    @Test func ourTagIsRecognised() throws {
        let tagged = try #require(CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: true))
        tagged.setIntegerValueField(.eventSourceUserData, value: LetItCook.eventTag)
        let plain = try #require(CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: true))
        #expect(InjectedInput.isOurs(tagged))
        #expect(!InjectedInput.isOurs(plain))
        #expect(!InjectedInput.isOurs(nil))
    }

    @Test func theOverlayDropsKeysAndClicksLetItCookPosted() throws {
        let key = try #require(CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: true))
        let click = try #require(CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown,
                                         mouseCursorPosition: CGPoint(x: 10, y: 10), mouseButton: .left))
        for (type, event) in [(NSEvent.EventType.keyDown, key), (.leftMouseDown, click)] {
            #expect(!OverlayPanel.dropsInjected(type, event), "a user's \(type) goes through")
            event.setIntegerValueField(.eventSourceUserData, value: LetItCook.eventTag)
            #expect(OverlayPanel.dropsInjected(type, event), "Let it Cook's own \(type) is dropped")
        }
        for type in [NSEvent.EventType.keyUp, .leftMouseUp, .rightMouseDown, .otherMouseUp, .flagsChanged] {
            #expect(OverlayPanel.dropsInjected(type, key))
        }
    }
}
