import Foundation
import Testing
@testable import LetItCookApp
@testable import LetItCookClient
import LetItCookCore

@MainActor @Test func preferenceCardIsReadOnlyAndWithdrawnWithItsSource() throws {
    final class Board: PasteboardWriting {
        func write(_ text: String) -> Bool { Issue.record("Unexpected copy"); return false }
    }
    let suite = "io.github.wisdom222.let-it-cook.question-test.\(UUID())"
    let defaults = try #require(UserDefaults(suiteName: suite))
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent(suite)
    defer {
        defaults.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: dir)
    }
    let state = AppState(store: defaults, memory: MemoryStore(directory: dir))
    state.pasteboard = Board()
    state.captureMode = .app
    state.privateApp = "Mail"
    func attach(target: String? = "Mail", visible: Bool = false) -> ClientSession {
        var config = SessionConfig()
        config.ownerToken = "test"
        config.captureMode = .app
        config.targetApp = target
        config.capture.includeOwnWindows = visible
        config.inputTap = false
        config.captureEnabled = false
        let s = ClientSession(config: config)
        state.session = s
        state.status = .connected
        state.wire(s)
        return s
    }
    let session = attach()
    state.attachSelection = true
    state.consent = Disclosure.Consent(accepted: Set(state.recipients(includeLive: false)))
    #expect(state.canPreviewSelection)
    let before = state.tasks
    session.events.memoryLookup?(.name)
    #expect(state.answer?.contains("off") == true)
    state.companion.memoryEnabled = true
    #expect(state.answer == nil)
    try state.memory.addPreference("Call me Chris")
    session.events.memoryLookup?(.name)
    #expect(state.answer?.contains("No current") == true)
    try state.addPreference("请叫我林", scope: "Mail")
    session.events.memoryLookup?(.name)
    #expect(state.answerKind == .memory && state.answer == "请叫我林")
    let note = try #require(state.answerNote)
    #expect(note.contains("Mail") && note.contains("Saved"))
    #expect(!state.overlay.model.labelText.contains("林"))
    state.copyAnswer()
    state.insertAnswer()
    #expect(state.answerNote == note && !state.insertPending && state.tasks == before)
    try state.addPreference("Call me Lin", scope: "Mail")
    #expect(state.answer == nil)
    session.events.memoryLookup?(.name)
    #expect(state.answer == "Call me Lin")
    let shared = attach(visible: true)
    #expect(state.answer == nil)
    session.events.memoryLookup?(.name)
    let label = state.label
    session.events.label(LabelUpdated(label: "Working"))
    session.events.error(ErrorEvent(code: "audio", message: String(repeating: "old error ", count: 10)))
    #expect(state.label == label)
    session.events.say("Late reply from a closed session")
    session.events.task(TaskUpdated(taskID: "1", state: "active", title: "Call me someone else", origin: "user"))
    #expect(state.answer == nil && state.tasks == before)
    #expect(state.memory.preference(.name, scope: "Mail")?.text == "Call me Lin")
    shared.events.memoryLookup?(.name)
    #expect(state.answer?.contains("hidden") == true)
    let stale = attach(target: nil)
    stale.events.memoryLookup?(.name)
    #expect(state.answer?.contains("Connect") == true)
    let current = attach()
    state.live = true
    current.events.memoryLookup?(.name)
    #expect(state.answer == nil)
    state.live = false
    state.quote = SelectedText(text: "selection", source: "Mail",
                               owner: ProcessIdentity(pid: 1, startSec: 2, startUsec: 3), session: "test")
    state.draft = "Review this"
    state.overlay.model.set(state: .thinking)
    current.events.memoryLookup?(.name)
    #expect(state.answer == nil && state.quote?.text == "selection" && state.draft == "Review this")
    #expect(state.overlay.model.state == .error && state.overlay.model.labelText.contains("selection"))
    #expect(!state.overlay.model.labelText.contains("Lin"))
    state.discardQuote()
    current.events.memoryLookup?(.name)
    #expect(state.answer == "Call me Lin")

    // A new transcription does not displace a reviewed spelling.
    state.remember(task: "Remember that my name is Lynn")
    #expect(state.memory.preference(.name, scope: "Mail")?.text == "Call me Lin")
    current.events.memoryReview?("Call me Lynn")
    let old = try #require(state.nameReview)
    #expect(state.answer == "Call me Lynn" && old.scope == "Mail")
    #expect(!state.canPreviewSelection)
    #expect(state.tasks == before && !state.overlay.model.labelText.contains("Lynn"))
    state.copyAnswer()
    state.dismissAnswer()
    #expect(state.nameReview == nil && state.canPreviewSelection)
    current.events.memoryReview?("Call me Lynn")
    let draft = try #require(state.nameReview)
    #expect(throws: MemoryError.invalidPreference) { try state.addPreference("Call me Other", scope: "Mail", review: old) }
    for text in ["Open Calendar", "Reply in Italian", "Call me Secret", "Call me Friday"] {
        #expect(throws: MemoryError.invalidPreference) { try state.addPreference(text, scope: "Mail", review: draft) }
    }
    #expect(throws: MemoryError.invalidPreference) { try state.addPreference("Call me Lin", scope: nil, review: draft) }
    #expect(state.memory.preference(.name, scope: "Mail")?.text == "Call me Lin")
    try state.addPreference("Call me Xin", scope: "Mail", review: draft)
    #expect(state.nameReview == nil && state.answer == "Call me Xin")
    #expect(state.memory.preference(.name, scope: "Mail")?.text == state.answer)
    #expect(state.memory.preference(.name, scope: nil)?.text == "Call me Chris")
    #expect(throws: MemoryError.invalidPreference) { try state.addPreference("Call me Lee", scope: "Mail", review: draft) }
    current.events.memoryReview?("Call me Lynn")
    let disconnected = try #require(state.nameReview)
    let visible = attach(visible: true)
    #expect(state.nameReview == nil)
    #expect(throws: MemoryError.invalidPreference) { try state.addPreference("Call me Lee", scope: "Mail", review: disconnected) }
    #expect(state.sharesOwnWindows && !state.canPreviewSelection)
    #expect(throws: MemoryError.invalidPreference) { try state.addPreference("Call me Other", scope: "Mail") }
    visible.events.memoryReview?("Call me Lynn")
    #expect(state.nameReview == nil && state.answer?.contains("hidden") == true)
    state.clearMemory()
    #expect(state.answer == nil && state.answerNote == nil)
    state.showAnswer("New reply")
    state.discardMemoryCard()
    #expect(state.answer == "New reply")

    state.session = nil
    state.companion.memoryEnabled = false
    state.suggestRoutines = true
    state.tasks = try ["a", "b"].map {
        var item = try WorkflowTests().task($0, target: "Mail")
        item.ended = Date()
        return item
    }
    let history = attach()
    history.events.memoryLookup?(.routines)
    #expect(state.answer?.contains("2 matching runs") == true && state.answer?.contains("Jev") == false)
    #expect(state.answerNote?.contains("Mail") == true)
    #expect(state.memory.contents.isEmpty && !state.companion.memoryEnabled)
    #expect(!state.canPreviewSelection)
    // No disclosure for a replacement connection. Changing capture must still
    // close the old session and remove its local answer immediately.
    state.consent = Disclosure.Consent()
    state.letModelSeeLetItCook = true
    #expect(state.session == nil && state.status == .off && state.answer == nil && state.answerNote == nil)
    #expect(!state.sharesOwnWindows)
    state.status = .connecting
    #expect(state.sharesOwnWindows)
    let included = attach(visible: true)
    state.consent = Disclosure.Consent(accepted: Set(state.recipients(includeLive: false)))
    #expect(!state.canPreviewSelection)
    state.consent = Disclosure.Consent()
    included.events.disconnected("Offline")
    #expect(!state.sharesOwnWindows && !state.canPreviewSelection)
    state.letModelSeeLetItCook = false
    #expect(state.session == nil && state.status == .off)
    included.events.memoryLookup?(.name)
    #expect(state.answer == nil)
}
