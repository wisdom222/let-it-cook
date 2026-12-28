import AppKit
import SwiftUI
import Testing
@testable import LetItCookApp
@testable import LetItCookClient
@testable import LetItCookCore

@MainActor
@Test func webSearchNeedsFreshApprovalAndDropsLateResults() async throws {
    let state = onboardingState()
    let prompt = try #require(WebLookup(.wikipedia, query: "Swift"))
    let request = try #require(WebLookup(.web, query: prompt.query))
    let data = Data(#"{"status":"completed","output":[{"type":"web_search_call","status":"completed"},{"type":"message","role":"assistant","content":[{"type":"output_text","text":"Swift[1]","annotations":[{"type":"url_citation","url":"https://example.org/one","start_index":5,"end_index":8}]}]}]}"#.utf8)
    var sent = [WebLookup]()
    @MainActor func send(_ q: WebLookup) async throws -> WebLookup.Report {
        sent.append(q)
        return try q.review(data)
    }
    state.search(request, send: send)
    #expect(state.web.task == nil)
    state.web.prompt = prompt
    #expect(state.web.confirming)
    state.draft = "/search Swift"
    state.search(request, send: send)
    state.search(request, send: send)
    await state.web.task?.value
    #expect(sent == [request] && state.web.reports.count == 1 && state.draft.isEmpty)
    let next = try #require(state.web.reports.first?.next)
    state.search(next, send: send)
    #expect(state.web.task == nil)
    state.draft = "New text"
    state.web.prompt = next
    state.web.confirming = false  // a dialog can dismiss before the action
    state.search(next, send: send)
    await state.web.task?.value
    state.web.prompt = next
    state.search(next, send: send)
    #expect(sent == [request, next] && state.web.task == nil && state.draft == "New text")
    #expect(state.web.reports.count == 2 && state.web.reports.last?.next == nil)

    state.web.clear()
    state.web.prompt = prompt
    state.search(request, send: send)
    let stopped = try #require(state.web.task)
    state.stop()
    await stopped.value
    #expect(sent.count == 2 && state.web.reports.isEmpty && state.web.lookup == nil)

    state.web.prompt = prompt
    state.search(request) { q in
        await MainActor.run { state.web.clear() }
        return try q.review(data) // the transport ignored cancellation
    }
    let late = try #require(state.web.task)
    await late.value
    #expect(state.web.reports.isEmpty && state.web.lookup == nil && !state.web.failed)
    state.web.prompt = prompt
    state.leaveDesktop()
    state.search(request, send: send)
    #expect(state.web.task == nil && state.web.prompt == nil && !state.web.confirming)
}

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

// AppKit shares the active text editor between command boxes. Only one window can own keyboard input.
@Suite(.serialized) @MainActor struct RequestEditorTests {
    @Test func openingTheCommandBoxFocusesTheEditorAndPreservesLineBreaks() async throws {
        _ = NSApplication.shared
        let state = onboardingState()
        state.status = .connected
        var config = SessionConfig()
        config.ownerToken = "fixture"
        config.captureEnabled = false
        config.inputTap = false
        let session = ClientSession(config: config, poster: RecordingPoster())
        session.brainVerified = true
        state.session = session
        state.wire(session)
        var sent = [String]()
        session.connection.sentTap = { event in
            if event.type == EventType.inputTextAppend, case .string(let t) = event.data["text"] { sent.append(t) }
        }
        let host = PopoverView(state: state, maximumHeight: 800).makeController()
        let window = NSWindow(contentViewController: host)
        defer { window.orderOut(nil) }
        let deadline = ContinuousClock.now + .seconds(2)
        PopoverView.focusRequest(in: window)
        let editor = try #require(window.firstResponder as? NSTextView)
        let field = try #require(editor.delegate as? NSTextField)
        let inactive = NSWindow(contentViewController: PopoverView(state: onboardingState()).makeController())
        defer { inactive.orderOut(nil) }
        let height = field.frame.height
        let list = "任务清单：\n1、打开日历\n2、查看日程\n3、打开备忘录"
        editor.insertText(list, replacementRange: NSRange(location: 0, length: 0))
        while field.frame.height <= height && .now < deadline {
            host.view.layoutSubtreeIfNeeded()
            try await Task.sleep(for: .milliseconds(10))
        }
        #expect(field.frame.height > height && host.preferredContentSize.width == 360)
        #expect(field.currentEditor() === editor && inactive.firstResponder !== editor)
        #expect(state.draft == list && sent.isEmpty)
        editor.doCommand(by: #selector(NSResponder.insertNewlineIgnoringFieldEditor(_:)))
        #expect(state.draft == list + "\n" && sent.isEmpty)
        let more = (4...20).map { "\($0)、查看日程" }.joined(separator: "\n")
        editor.insertText(more, replacementRange: editor.selectedRange())
        let full = list + "\n" + more
        editor.scrollRangeToVisible(NSRange(location: full.utf16.count, length: 0))
        #expect(editor.visibleRect.minY > 0 && editor.visibleRect.maxY >= editor.bounds.maxY - 1)
        let selection = editor.selectedRange()
        PopoverView.focusRequest(in: window)
        #expect(editor.selectedRange() == selection && state.draft == full)
        editor.doCommand(by: #selector(NSResponder.insertNewline(_:)))
        #expect(state.draft.isEmpty && sent == [full])
    }

    @Test func selectionEditorReachesTheLastLineAndEditsOnlyTheQuote() async throws {
        _ = NSApplication.shared
        let state = onboardingState()
        state.keyIsSaved = { _ in true }
        state.status = .connected
        state.attachSelection = true
        state.tasks = []
        let original = (1...90).map { "第\($0)行 · e\u{301} 👋🏾" }.joined(separator: "\n")
        let owner = ProcessIdentity(pid: -1, startSec: 0, startUsec: 0)
        state.quote = SelectedText(text: original, source: "Notes", owner: owner, session: "test")
        state.draft = "Summarize this."
        let height: CGFloat = 496
        let host = PopoverView(state: state, maximumHeight: height).makeController()
        let window = NSWindow(contentViewController: host)
        defer { window.orderOut(nil) }
        func editor(in view: NSView) -> NSTextView? {
            if let text = view as? NSTextView, text.isEditable, !text.isFieldEditor { return text }
            return view.subviews.lazy.compactMap { editor(in: $0) }.first
        }
        for _ in 0..<50 {
            host.view.layoutSubtreeIfNeeded()
            if editor(in: host.view)?.string == original { break }
            try await Task.sleep(for: .milliseconds(10))
        }
        let text = try #require(editor(in: host.view))
        PopoverView.focusRequest(in: window)
        let question = try #require(window.firstResponder as? NSTextView)
        #expect(question !== text && question.string == state.draft)
        #expect(text.string.utf8.elementsEqual(original.utf8))
        #expect(host.preferredContentSize.width == 360 && host.preferredContentSize.height <= height)
        let scroll = try #require(text.enclosingScrollView)
        let end = NSRange(location: original.utf16.count, length: 0)
        text.scrollRangeToVisible(end)
        #expect(scroll.documentVisibleRect.minY > 0)
        text.insertText(" 完", replacementRange: end)
        try await Task.sleep(for: .milliseconds(20))
        #expect(state.quote?.text == original + " 完" && state.quote?.owner == owner)
        #expect(state.draft == "Summarize this.")
        #expect(state.selectionProblem == nil)
        for invalid in [" /SEARCH a private question", " \n", String(repeating: "a", count: 2001)] {
            state.draft = invalid
            #expect(state.selectionProblem != nil)
            state.submitSelection()
            #expect(state.draft == invalid && state.quote != nil && state.pendingText.isEmpty)
        }
        state.discardQuote()
        try await Task.sleep(for: .milliseconds(20))
        #expect(state.quote == nil && state.draft.isEmpty)
        state.draft = "press return"
        state.submitSelection()  // a delayed submit after removal cannot become a command
        #expect(state.pendingText.isEmpty && state.draft == "press return")
    }
}
