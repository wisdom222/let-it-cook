import AppKit
import SwiftUI
import Testing
@testable import LetItCookApp
@testable import LetItCookClient
@testable import LetItCookCore

/// Public #854, #1007: the real SwiftUI command box, laid out off screen with
/// the height limit of a 1920x1080 display (CommandBox.maxHeight). It has its
/// width before AppKit places it, grows to fit, then scrolls a long task inside
/// the limit with the footer still in place, and shrinks back when it ends.
/// After the test in public PR #854.
@MainActor
@Test func commandBoxGrowsToFitThenScrollsWithinTheScreenAndShrinks() async throws {
    _ = NSApplication.shared
    let suite = "ai.letitcook.popover-layout-tests"
    let store = try #require(UserDefaults(suiteName: suite))
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    state.keyIsSaved = { _ in true }
    state.chatgptSignIn = .missing
    state.status = .connected
    state.tasks = []
    let limit: CGFloat = 937  // CommandBox.maxHeight on a 1920x1080 display with the Dock
    let host = PopoverView(state: state, maximumHeight: limit).makeController()
    // AppKit places the popover from this size, before the first window layout.
    #expect(host.preferredContentSize.width == 360)
    #expect(host.view.frame.width == 360)
    let window = NSWindow(contentViewController: host)
    defer { window.orderOut(nil) }

    func scrollView(in view: NSView) -> NSScrollView? {
        if let scroll = view as? NSScrollView { return scroll }
        for child in view.subviews {
            if let scroll = scrollView(in: child) { return scroll }
        }
        return nil
    }

    // SwiftUI reports the measured activity height on a later layout pass.
    func settle(overflow: Bool) async throws -> CGSize {
        for _ in 0..<200 {
            host.view.layoutSubtreeIfNeeded()
            let size = host.sizeThatFits(in: CGSize(width: 360, height: limit))
            if let scroll = scrollView(in: host.view), let doc = scroll.documentView,
               scroll.contentSize.height > 0, doc.frame.height >= scroll.contentSize.height,
               (doc.frame.height > scroll.contentSize.height) == overflow,
               (size.height == limit) == overflow {
                return size
            }
            try await Task.sleep(for: .milliseconds(10))
        }
        Issue.record("the command box did not settle with overflow = \(overflow)")
        return host.sizeThatFits(in: CGSize(width: 360, height: limit))
    }

    let idle = try await settle(overflow: false)
    #expect(idle.width == 360 && idle.height < limit)
    var task = TaskRecord(id: "1", title: "Test", state: "active", started: Date(), mode: "background")
    task.steps = (1...60).map { Step(id: String($0), line: "test", text: "Step \($0)", status: .done) }
    state.tasks = [task]
    let tall = try await settle(overflow: true)
    #expect(tall.height == limit, "never taller than the screen allows")
    let scroll = try #require(scrollView(in: host.view))
    let document = try #require(scroll.documentView)
    document.scrollToVisible(CGRect(x: 0, y: document.frame.maxY - 1, width: 1, height: 1))
    #expect(scroll.documentVisibleRect.maxY >= document.frame.maxY - 1, "the last step is reachable")
    state.tasks = []
    #expect(try await settle(overflow: false) == idle)

    let reply = (1...100).map { "Line \($0) · 如何打开文件？" }.joined(separator: "\n")
    state.showAnswer(reply)
    _ = try await settle(overflow: true)
    #expect(document.frame.height > 1_400)
    document.scrollToVisible(CGRect(x: 0, y: document.frame.maxY - 1, width: 1, height: 1))
    #expect(scroll.documentVisibleRect.maxY >= document.frame.maxY - 1)
    state.dismissAnswer()
    #expect(try await settle(overflow: false) == idle)

    var config = SessionConfig()
    config.ownerToken = "fixture"
    config.captureEnabled = false
    config.inputTap = false
    let s = ClientSession(config: config)
    state.session = s
    state.wire(s)
    state.live = true  // simulated events only
    s.events.liveTranscript(.init(role: "agent", text: reply, final: true, offset: 0))
    #expect(state.latestLiveReply == reply && state.answer == nil)
    state.readLatestLiveReply()
    _ = try await settle(overflow: true)
    let reader = try #require(scrollView(in: host.view))
    let page = try #require(reader.documentView)
    page.scrollToVisible(CGRect(x: 0, y: page.frame.midY, width: 1, height: 1))
    let position = reader.documentVisibleRect.minY
    #expect(position > 0)
    s.events.say("Tool message")
    s.events.liveTranscript(.init(role: "agent", text: "Next answer", final: true, offset: 0))
    _ = try await settle(overflow: true)
    #expect(scrollView(in: host.view) === reader && reader.documentVisibleRect.minY == position)
    #expect(state.answer == reply && state.answerKind == .live)
    state.insertAnswer()
    #expect(!state.insertPending && state.answerNote == nil)
    state.readLatestLiveReply()
    #expect(state.answer == "Next answer" && state.latestLiveReply == nil)
    state.session = nil
    state.live = false
    #expect(state.answer == nil)
}

@MainActor
@Test func liveReaderOnlyAcceptsAssembledRepliesFromTheCurrentPrivateConnection() {
    let state = onboardingState()
    var config = SessionConfig()
    config.ownerToken = "test"
    config.captureEnabled = false
    config.inputTap = false
    state.live = true
    state.status = .connected
    func attach() -> ClientSession {
        let s = ClientSession(config: config)
        state.session = s
        state.wire(s)
        return s
    }
    let original = attach()
    for event in [
        LiveTranscript(role: "user", text: "Question", final: true, offset: 0),
        LiveTranscript(role: "agent", text: "Draft", final: false, offset: 0),
        LiveTranscript(role: "agent", text: "Older service tail", final: true),
    ] { original.events.liveTranscript(event) }
    #expect(state.latestLiveReply == nil)
    let answer = LiveTranscript(role: "agent", text: "click 10 20", final: true, offset: 0)
    original.events.liveTranscript(answer)
    #expect(state.latestLiveReply == answer.text)
    config.capture.includeOwnWindows = true
    let sharing = attach()
    sharing.events.liveTranscript(answer)
    original.events.liveTranscript(answer)
    #expect(state.latestLiveReply == nil)
    config.capture.includeOwnWindows = false
    config.ownerToken = nil
    attach().events.liveTranscript(answer)
    state.readLatestLiveReply()
    #expect(state.latestLiveReply == nil && state.answer == nil && !state.insertPending)
}
