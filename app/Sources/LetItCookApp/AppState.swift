import AppKit
import Combine
import LetItCookClient
import LetItCookCore
import Security
import os

/// One executed line and its six clocks (ms), for the popover and History.
struct Step: Identifiable, Codable, Equatable {
    enum Status: String, Codable { case done, active, waiting, todo, failed }
    var id: String  // cmd_id
    var line: String
    var text: String  // plain words: "Typed \"Jev\""
    var status: Status
    var ok = true
    var via = ""
    var see: Double?, send: Double?, think: Double?, act: Double?, app: Double?, check: Double?
    var waitedMs: Double?  // confirmation wait inside Act
    var totalMs: Double { [see, send, think, act, app, check].compactMap { $0 }.reduce(0, +) }
}

struct TaskRecord: Identifiable, Codable, Equatable {
    /// A UUID the app assigns when it first sees the task. Older history.json
    /// records kept the brain's task id here; they still load.
    var id: String
    /// "<brain session>/<task id>": the brain numbers tasks from 1 in every
    /// session, so the raw task id is not unique. Nil in older records.
    var run: String?
    var title: String
    var state: String  // active | queued | done | needs_input | stopped | unverified
    var started: Date
    var ended: Date?
    var mode: String
    var notes: [String] = []
    var steps: [Step] = []
    var routine: RoutinePlan?
    var routineTarget: String?
    var duration: Double { (ended ?? Date()).timeIntervalSince(started) }
    var landed: Bool { state == "done" }
    var status: Step.Status {
        switch state {
        case "done": .done
        case "needs_input": .waiting
        case "active": .active
        case "queued": .todo
        default: .failed
        }
    }
    var summary: String {
        switch state {
        case "needs_input": "Needs input"
        case "unverified": "Unconfirmed"
        default: formatDuration(duration)
        }
    }
    static let privateTitle = "Private request"
    var visible: Bool { title != Self.privateTitle && !title.isEmpty }
    var canReplay: Bool { visible && title != RoutinePlan.searchTitle }

    /// A later status update cannot undo an earlier decision to hide this run.
    mutating func setDetails(_ name: String, _ details: [String]?) {
        if title == Self.privateTitle || name == Self.privateTitle || MemoryStore.isPrivate(name) {
            title = Self.privateTitle
            notes = []
            routine = nil
        } else {
            title = name
            if let details { notes = details.filter { !MemoryStore.isPrivate($0) } }
        }
    }
}

/// A request waiting for the brain. A string literal is a typed request.
typealias PendingText = InputTextAppend

/// History bookkeeping: brain events land on the record of their own run.
enum TaskBook {
    static func run(session: String?, task: String) -> String { "\(session ?? "")/\(task)" }

    /// Applies a task update; a task first seen gets a new record (fresh
    /// UUID, start time and mode) even when an older run had the same task id.
    @discardableResult
    static func update(_ t: TaskUpdated, session: String?, mode: String, in tasks: inout [TaskRecord], now: Date = Date()) -> Bool {
        let key = run(session: session, task: t.task_id)
        let existing = tasks.firstIndex { $0.run == key }
        if existing == nil {
            tasks.insert(TaskRecord(id: UUID().uuidString, run: key, title: "", state: t.state, started: now, mode: mode), at: 0)
        }
        let i = existing ?? 0
        tasks[i].state = t.runState
        tasks[i].setDetails(t.title, t.notes)
        if !tasks[i].landed { tasks[i].routine = nil }
        if t.state == "active" || t.state == "queued" { tasks[i].ended = nil }
        if t.state == "done" || t.state == "stopped" { tasks[i].ended = tasks[i].ended ?? now }
        let visible = tasks[i].visible
        tasks = retainingHistory(tasks, session: session)
        return visible
    }

    /// Older History records used a word number in the original request.
    struct Search {
        let prefix: String
        let term: String
        var word: Int { prefix == "search for" ? 3 : 2 }

        private static let pattern = try! NSRegularExpression(
            pattern: #"\A((?i:search for )|搜索 ?|搜尋 ?)([a-zA-Z]{2,40}|[一-鿿]{2,40})[.。!！]?\z"#)

        init?(_ request: String) {
            guard request.utf8.count <= 140,
                  let m = Self.pattern.firstMatch(in: request, range: NSRange(request.startIndex..., in: request)),
                  let p = Range(m.range(at: 1), in: request), let t = Range(m.range(at: 2), in: request) else { return nil }
            prefix = request[p].lowercased().trimmingCharacters(in: .whitespaces)
            guard ["search for", "搜索", "搜尋"].contains(prefix) else { return nil }
            term = String(request[t])
        }

        func fits(_ plan: RoutinePlan) -> Bool {
            plan.searchControls && plan.steps[0].word == word && !plan.needsQuery
        }

        func replacing(_ term: String, in plan: RoutinePlan) -> RoutinePlan? {
            guard term.utf8.count <= 120, fits(plan) else { return nil }
            let request = prefix + (word == 3 ? " " : "") + term
            guard let valid = Search(request), valid.term == term, !MemoryStore.isPrivate(request) else { return nil }
            var result = plan
            result.request = request
            return result
        }
    }

    /// Derived from History on demand. No separate profile survives a removed run.
    struct Evidence {
        var sources = [TaskRecord]()
        var search: Search?
        var count: Int { sources.count }
        var ids: Set<String> { Set(sources.map(\.id)) }
    }

    static let evidenceAge: TimeInterval = 30 * 86400

    /// A reactivated task keeps its list position. Use completion time, with
    /// unfinished attempts first so they cannot be skipped over.
    private static func recent(_ tasks: [TaskRecord], _ target: String, _ mode: String) -> [TaskRecord] {
        tasks.filter { $0.mode == mode && ($0.routineTarget ?? $0.routine?.target) == target }
            .sorted { ($0.ended ?? .distantFuture) > ($1.ended ?? .distantFuture) }
    }

    static func evidence(for task: TaskRecord, in tasks: [TaskRecord], now: Date = Date()) -> Evidence {
        guard let plan = task.routine else { return Evidence() }
        return streak(for: task, in: recent(tasks, plan.target, task.mode), now: now)
    }

    /// Only consecutive, independently completed runs with the same controls
    /// are evidence. A later failure or changed sequence breaks the streak.
    private static func streak(for task: TaskRecord, in tasks: [TaskRecord], now: Date) -> Evidence {
        guard let plan = task.routine, task.landed, task.title == plan.request, let run = task.run,
              !plan.needsQuery || plan.queryTemplate else { return Evidence() }
        let query = Search(task.title).flatMap { $0.fits(plan) ? $0 : nil }
        var runs = Set<String>(), result = Evidence(), found = false
        for candidate in tasks {
            let other = candidate.title == task.title ? query : query.flatMap { _ in Search(candidate.title) }
            guard candidate.title == task.title || (other != nil && other?.prefix == query?.prefix) else { continue }
            guard let id = candidate.run, candidate.landed, candidate.routine?.request == candidate.title,
                  candidate.routine?.target == plan.target, candidate.routine?.steps == plan.steps,
                  let ended = candidate.ended, (0..<evidenceAge).contains(now.timeIntervalSince(ended)),
                  candidate.steps.allSatisfy({ $0.ok }) else { break }
            guard runs.insert(id).inserted else { continue }
            result.sources.append(candidate)
            if id == run {
                found = candidate.id == task.id && candidate.routine == plan
            } else if let other, let query, other.term.lowercased() != query.term.lowercased() { result.search = query }
        }
        return found ? result : Evidence()
    }

    /// A read-only answer about this app. Use the same evidence as History.
    /// Include failures and withdrawals in the groups so they can veto older runs.
    static func frequentSteps(in tasks: [TaskRecord], target: String, mode: InputMode, now: Date)
        -> (text: String, until: Date)? {
        guard mode == .background || mode == .drive else { return nil }
        let scoped = recent(tasks, target, mode.rawValue)
        let groups = Dictionary(grouping: scoped) { Search($0.title)?.prefix ?? $0.title }
        var best = Evidence()
        var rank = (0, Date.distantPast, "")
        for group in groups.values where group.count > 1 {
            guard let task = group.first, let date = task.ended, task.routine?.target == target else { continue }
            let proof = streak(for: task, in: group, now: now)
            let score = (proof.count, date, task.id)
            if proof.count >= 2, score > rank { best = proof; rank = score }
        }
        guard let task = best.sources.first, let plan = task.routine, let end = task.ended,
              let oldest = best.sources.last?.ended, (2...12).contains(plan.steps.count) else { return nil }
        var actions = [String]()
        for step in plan.steps {
            guard let label = step.label, !MemoryStore.isPrivate(label),
                  let text = stepText(step, in: plan.request, includeValue: false) else { return nil }
            actions.append(text)
        }
        let preview = actions.prefix(3).joined(separator: " → ") + (actions.count > 3 ? " → …" : "")
        let last = end.formatted(date: .abbreviated, time: .shortened)
        return ("\(best.count) matching runs · Last \(last)\n\(preview)", oldest.addingTimeInterval(evidenceAge))
    }

    /// The confirmation is tied to the exact preview, mode and live connection.
    struct Review: Equatable {
        let plan: RoutinePlan
        let mode: InputMode
        let session: String
        var query: String?
        var sources: Set<String>?
        var until = ContinuousClock.now.advanced(by: .seconds(60))

        func valid(_ task: TaskRecord, in tasks: [TaskRecord], mode: InputMode, session: String?, now: Date = Date()) -> Bool {
            guard .now < until, self.mode == mode, self.session == session, mode == .dryRun || mode.rawValue == task.mode,
                  let original = task.routine else { return false }
            let fresh = evidence(for: task, in: tasks, now: now)
            guard fresh.count >= 2, sources == nil || sources == fresh.ids else { return false }
            if original.needsQuery {
                return original == plan && plan.queryTemplate && sources != nil && RoutinePlan.validQuery(query)
            }
            guard query == nil else { return false }
            if plan == original { return true }
            guard let term = Search(plan.request)?.term else { return false }
            return fresh.search?.replacing(term, in: original) == plan
        }
    }

    static func stepText(_ step: RoutineStep, in request: String, includeValue: Bool = true, query: String? = nil) -> String? {
        guard let label = step.label, !label.isEmpty, step.role?.hasPrefix("AX") == true else { return nil }
        if step.parameter != nil {
            guard step.parameter == "query", step.action == "type", step.word == nil, request == RoutinePlan.searchTitle else { return nil }
            if includeValue, let query { return "Type “\(query)” in “\(label)”" }
            return "Type in “\(label)”"
        }
        switch step.action {
        case "press", "focus": return step.word == nil ? "\(step.action.capitalized) “\(label)”" : nil
        case "type":
            let value: String
            if let search = Search(request) {
                guard search.word == step.word else { return nil }
                value = search.term
            } else {
                let words = request.split(whereSeparator: \.isWhitespace)
                guard let i = step.word, i > 0, i <= words.count else { return nil }
                value = String(words[i - 1])
            }
            return includeValue ? "Type “\(value)” in “\(label)”" : "Type in “\(label)”"
        default: return nil
        }
    }

    static func reviewedPlan(_ t: TaskUpdated, target: String?, mode: InputMode) -> RoutinePlan? {
        guard t.startedByUser, t.runState == "done", mode == .background || mode == .drive,
              !MemoryStore.isPrivate(t.title),
              let plan = t.routine, plan.target == target, plan.request == t.title,
              !plan.needsQuery || (t.outcome == "completed" && plan.queryTemplate),
              (2...12).contains(plan.steps.count),
              plan.steps.allSatisfy({ stepText($0, in: plan.request) != nil && !MemoryStore.isPrivate($0.label ?? "") }) else { return nil }
        return plan
    }

    static func forgetPlans(_ tasks: inout [TaskRecord], ids: Set<String>? = nil) {
        for i in tasks.indices where ids?.contains(tasks[i].id) ?? true {
            // Keep the app boundary for a single dismissal. Older runs must
            // not immediately bring back a suggestion the user just removed.
            let target = tasks[i].routineTarget ?? tasks[i].routine?.target
            tasks[i].routineTarget = ids == nil ? nil : target
            tasks[i].routine = nil
        }
    }

    static func pending(_ tasks: [TaskRecord], session: String?) -> [TaskRecord] {
        guard session != nil else { return [] }
        let prefix = run(session: session, task: "")
        return tasks.filter { ["active", "queued"].contains($0.state) && $0.run?.hasPrefix(prefix) == true }
    }

    /// Keep the newest 200 finished records and this session's unfinished
    /// runs. An unfinished record of an earlier session (the app or the brain
    /// quit mid-task) never finishes, so it counts toward the 200 like a
    /// finished one instead of staying forever.
    static func retainingHistory(_ tasks: [TaskRecord], session: String?) -> [TaskRecord] {
        let prefix = run(session: session, task: "")
        var kept = 0
        return tasks.filter { task in
            if task.state == "active" || task.state == "queued", task.run?.hasPrefix(prefix) ?? false { return true }
            kept += 1
            return kept <= 200
        }
    }

    /// The active task of this session (never a stale record from history).
    static func activeIndex(session: String?, in tasks: [TaskRecord]) -> Int? {
        let prefix = run(session: session, task: "")
        return tasks.firstIndex { $0.state == "active" && ($0.run?.hasPrefix(prefix) ?? false) }
    }

    /// Records a finished command as a step of the active task, matching
    /// command ids within that record only.
    static func record(_ step: Step, session: String?, in tasks: inout [TaskRecord]) {
        guard let i = activeIndex(session: session, in: tasks) else { return }
        if let j = tasks[i].steps.firstIndex(where: { $0.id == step.id }) { tasks[i].steps[j] = step } else { tasks[i].steps.append(step) }
    }

    /// The step a clock report belongs to: command ids restart with each
    /// brain session, so only this session's records are searched.
    static func stepIndex(cmd: String, session: String?, in tasks: [TaskRecord]) -> (Int, Int)? {
        let prefix = run(session: session, task: "")
        for i in tasks.indices where tasks[i].run?.hasPrefix(prefix) ?? false {
            if let j = tasks[i].steps.firstIndex(where: { $0.id == cmd }) { return (i, j) }
        }
        return nil
    }
}

enum ConnectionStatus: Equatable { case off, connecting, connected, unreachable(String) }

/// The brain uses Listening between tasks even when the client microphone is closed.
struct MenuBarActivity {
    let label: BuddyState
    let microphoneOpen: Bool

    var displayLabel: BuddyState {
        guard label == .idle || label == .listening else { return label }
        return microphoneOpen ? .listening : .idle
    }

    var isActive: Bool {
        microphoneOpen || label == .thinking || label == .working || label == .waiting
    }
}

/// App-wide state. Settings persist in UserDefaults, history in Application
/// Support, API keys in the Keychain (never in files).
final class AppState: ObservableObject {
    /// Where settings persist. `--self-test` swaps in a throwaway suite before
    /// `shared` is first touched, so a test never changes the user's settings.
    /// Only the app's entry points set it. Tests pass their own store to
    /// `init(store:)` instead: tests run in parallel, and one that swapped this
    /// global changed the settings another test's AppState read.
    static var store = UserDefaults.standard
    /// Where task memory lives; `--self-test` points it at its own folder.
    static var memoryDirectory = MemoryStore.defaultDirectory
    static let shared = AppState(memory: MemoryStore(directory: memoryDirectory), history: HistoryStore())

    @Published var mode: InputMode {
        didSet {
            defaults.set(mode.rawValue, forKey: "mode")
            guard mode != oldValue else { return }
            withdrawPending()
            // Live must reconnect immediately or the open mic would stream to nothing.
            if live { connect() } else { disconnect() }
        }
    }
    @Published var brainURL: String { didSet { defaults.set(brainURL, forKey: "brainURL") } }
    @Published var provider: String { didSet { defaults.set(provider, forKey: "provider") } }
    @Published var model: String { didSet { defaults.set(model, forKey: "model") } }
    @Published var driveConsent: Bool { didSet { defaults.set(driveConsent, forKey: "driveConsent"); if !driveConsent && mode == .drive { mode = .background } } }
    /// Optional prompts. The built-in service also enforces required reviews.
    @Published var confirmRisky: Bool { didSet { defaults.set(confirmRisky, forKey: "confirmRisky"); captureChanged(oldValue != confirmRisky) } }
    @Published var countdown: Int {
        didSet {
            let clamped = min(10, max(1, countdown))
            if clamped != countdown {
                countdown = clamped
                return
            }
            defaults.set(countdown, forKey: "countdown")
            session?.confirmCountdown = Double(countdown)
        }
    }
    @Published var showBuddy: Bool { didSet { defaults.set(showBuddy, forKey: "showBuddy"); overlay.model.visible = showBuddy } }
    @Published var followCursor: Bool { didSet { defaults.set(followCursor, forKey: "followCursor"); overlay.model.followPointer = followCursor } }
    @Published var speed: Double { didSet { defaults.set(speed, forKey: "speed") } }
    @Published var letModelSeeLetItCook: Bool {
        didSet {
            defaults.set(letModelSeeLetItCook, forKey: "seeLetItCook")
            captureChanged(oldValue != letModelSeeLetItCook)
        }
    }
    /// Drawings (Settings > General): the model may draw on screen, sees its
    /// own drawings in the frames (on by default, so it can check them), and
    /// the companion glides at this speed.
    @Published var drawingOn: Bool {
        didSet { defaults.set(drawingOn, forKey: "drawingOn"); overlay.drawing.store.setPaused(!drawingOn) }
    }
    @Published var drawingsVisible: Bool {
        didSet {
            defaults.set(drawingsVisible, forKey: "drawingsVisible")
            overlay.drawing.setVisibleToModel(drawingsVisible)
            captureChanged(oldValue != drawingsVisible)
        }
    }
    @Published var cursorSpeed: Theme.Buddy.Speed {
        didSet { defaults.set(cursorSpeed.rawValue, forKey: "cursorSpeed"); Theme.Buddy.speed = cursorSpeed }
    }
    @Published var onboarded: Bool { didSet { defaults.set(onboarded, forKey: "onboarded") } }
    /// `screen` (default): the whole display goes to the model. `app`: Private
    /// mode, only `privateApp`'s windows.
    @Published var captureMode: CaptureMode { didSet { defaults.set(captureMode.rawValue, forKey: "captureMode"); captureChanged(oldValue != captureMode) } }
    @Published var privateApp: String { didSet { defaults.set(privateApp, forKey: "privateApp"); captureChanged(oldValue != privateApp && captureMode == .app) } }
    @Published var consent: Disclosure.Consent {
        didSet { defaults.set(consent.stored, forKey: "disclosureGrants") }
    }
    /// Live was asked for, but its company is not accepted yet: the
    /// disclosure names it, and accepting turns Live on.
    @Published var wantsLive = false
    var shownSharing: Disclosure.Sharing { sharing(includeLive: live || wantsLive) }
    var shownRecipients: [String] { shownSharing.recipients }
    var hasCaptureTarget: Bool { captureMode == .screen || sharedApp != nil }
    var disclosureAccepted: Bool { covers(shownSharing) }
    private func covers(_ report: Disclosure.Sharing) -> Bool {
        hasCaptureTarget && consent.covers(report.screen, capture: captureMode, voice: report.voice, replies: report.replies)
    }
    /// Reopening an identical review must not revive a canceled request.
    @Published private var reviewRequest: UUID?
    var needsDisclosure: Bool { reviewRequest != nil }
    /// Shows the disclosure window (set by the app delegate).
    var showDisclosure: () -> Void = {}

    private func requestDisclosure() {
        reviewRequest = UUID()
        showDisclosure()
    }

    @Published var autoStartBrain: Bool {
        didSet {
            defaults.set(autoStartBrain, forKey: "autoStartBrain")
            guard oldValue != autoStartBrain, BrainLaunch.localEndpoint(brainURL) != nil else { return }
            // Changing the owner is not permission to use an existing listener.
            withdrawPending()
            wantsLive = false
            reviewRequest = nil
            abortMicrophone()
            disconnect()
            brain.stop(wait: false)
        }
    }
    /// Settings > Startup: check GitHub for a signed newer release once a day.
    /// Off by default: until it is on, or the user clicks "Check for Updates...",
    /// Let it Cook makes no update request. It only tells; it never downloads by itself.
    @Published var updateDaily: Bool { didSet { defaults.set(updateDaily, forKey: "updateDailyCheck") } }
    /// Set by the update controller: one line in the popover when the daily check found a release.
    @Published var updateNote: String?
    /// Told after each brain start (updates: two failures in a row offer the previous version).
    var brainHealth: (Bool) -> Void = { _ in }
    /// The popover's "Download…" on the update note (set by the app delegate).
    var openUpdate: () -> Void = {}
    /// Spoken language, ISO 639-1 ("" = detect).
    @Published var voiceLanguage: String { didSet { defaults.set(voiceLanguage, forKey: "voiceLanguage") } }
    /// How much pointer motion counts as "you took control" in Drive and Dry-run.
    @Published var pointerTolerance: PointerTolerance {
        didSet {
            defaults.set(pointerTolerance.rawValue, forKey: "pointerTolerance")
            if pointerTolerance != oldValue, session != nil { connect() }  // the input tap reads it at session start
        }
    }

    // Spoken replies (Settings > Voice). Applied to the next session.
    @Published var voiceOn: Bool { didSet { defaults.set(voiceOn, forKey: "voiceOn"); speechChanged() } }
    @Published var voiceEngine: SpeechSettings.Engine { didSet { defaults.set(voiceEngine.rawValue, forKey: "voiceEngine"); speechChanged() } }
    @Published var voiceName: String { didSet { defaults.set(voiceName, forKey: "voiceName"); speechChanged() } }
    @Published var voiceRate: Double { didSet { defaults.set(voiceRate, forKey: "voiceRate"); speechChanged() } }

    /// The Live model's voice plays only with Speak replies on (opt-in, off by
    /// default) and never in a quiet session.
    var liveVoice: Bool { voiceOn && !quietSessions }

    var speechSettings: SpeechSettings {
        SpeechSettings(enabled: voiceOn, engine: voiceEngine, voice: voiceName.isEmpty ? nil : voiceName, rate: voiceRate)
    }

    private var cloudReply: Bool { liveVoice && voiceEngine == .openai && keyIsSaved("OPENAI_API_KEY") }

    private var replyKey: () -> String? {
        guard cloudReply && disclosureAccepted else { return { nil } }
        return { KeychainStore.read(account: "OPENAI_API_KEY") }
    }

    func speechChanged() {
        guard session != nil || status == .connecting else { return }
        if cloudReply && !disclosureAccepted { captureChanged(true); return }
        session?.speakLive = liveVoice
        session?.setSpeech(quietSessions ? nil : speechSettings, key: replyKey)
    }

    /// "Play a test reply" (onboarding and Settings > Voice): one fixed line in
    /// the picked voice. No microphone, no brain. The cloud voice sends only
    /// this line to OpenAI, and only with its key saved; otherwise it plays on this Mac.
    static let testReplyText = "Hi, I'm Let it Cook. Hold the talk keys and tell me what to do."
    var testVoice: SpeechEngine?

    func playTestReply(_ text: String = AppState.testReplyText) {
        testVoice?.stop()
        var s = speechSettings
        s.enabled = true
        testVoice = Speech.make(s, openAIKey: { KeychainStore.read(account: "OPENAI_API_KEY") })
        testVoice?.speak(text)
    }

    /// Opens onboarding again (Settings > General). Set by the app delegate.
    var runOnboarding: () -> Void = {}

    /// Shortcuts, microphone and memory (one JSON value in UserDefaults).
    @Published var companion: CompanionSettings {
        didSet {
            companion.save(to: defaults)
            if companion.talk != oldValue.talk || companion.stop != oldValue.stop || companion.open != oldValue.open {
                shortcutsChanged?()
            }
            if companion.memoryEnabled != oldValue.memoryEnabled { sendMemory() }
        }
    }
    /// Re-evaluate saved positions whenever the keyboard layout changes.
    var shortcutsChanged: (() -> Void)?
    @Published var shortcutLayout = ShortcutLayout.ansi
    @Published var talkAvailable = true
    var talkDisplay: String { shortcutLayout.display(companion.talk) }
    var talkWords: String { shortcutLayout.words(companion.talk) }
    var talkHint: String { talkAvailable ? "Hold \(talkDisplay) to talk." : "Use the microphone button to talk." }
    /// A shortcut another app or macOS already holds, in plain words.
    @Published var shortcutNote: String?
    /// Why the open shortcut does not work on this Mac (set when shortcuts
    /// are registered); nil when it works. Settings and onboarding show it.
    @Published var openShortcutNote: String?
    /// The open shortcut, only when it works on this Mac.
    var workingOpenShortcut: Shortcut? { openShortcutNote == nil ? companion.open : nil }
    /// Set on the launch where a saved ⌃Space was changed to ⌃⇧Space.
    @Published var talkMovedNote: String?
    enum AnswerKind { case reply, quote, live, problem, memory }
    @Published private(set) var answer: String?
    @Published private(set) var latestLiveReply: String?
    @Published private(set) var answerKind = AnswerKind.reply
    @Published private(set) var answerNote: String?
    var answerIsProblem: Bool { answerKind == .problem }
    private var answerExpiry: DispatchWorkItem?
    struct NameReview: Identifiable {
        let id = UUID()
        let until = ContinuousClock.now + .seconds(30)
        let scope: String?
    }
    private(set) var nameReview: NameReview?
    /// Tries the brain again by itself after the connection drops.
    let reconnectPolicy = ReconnectPolicy()
    /// The try in progress after a drop; 0 when connected or not recovering.
    private(set) var reconnectAttempt = 0
    private var reconnectWork: DispatchWorkItem?
    let memory: MemoryStore
    let history: HistoryStore
    let loginItem: LaunchAtLogin
    let microphones: AudioInputListing
    var pasteboard: PasteboardWriting = SystemPasteboard()

    @Published var status: ConnectionStatus = .off
    @Published var label: BuddyState = .idle
    @Published var tasks: [TaskRecord] = []
    @Published var suggestRoutines = false {
        didSet {
            defaults.set(suggestRoutines, forKey: "suggestRoutines")
            if !suggestRoutines {
                TaskBook.forgetPlans(&tasks)
                if !history.save(tasks, session: brainSession) {
                    showProblem("Suggestions are off, but the saved steps could not be removed. Check History permissions.")
                }
            }
            captureChanged(captureMode == .app && suggestRoutines != oldValue)
        }
    }
    @Published var quote: SelectedText?
    @Published var web = WebSearch()
    @Published var attachSelection = false {
        didSet {
            defaults.set(attachSelection, forKey: "attachSelection")
            if !attachSelection { discardQuote() }
        }
    }
    @Published var draft = ""
    @Published var listening = false
    @Published var live = false
    @Published var liveDetail: String?
    @Published var appleSpeechRetry: Bool {
        didSet {
            guard appleSpeechRetry != oldValue else { return }
            defaults.set(appleSpeechRetry, forKey: "appleSpeechRetry")
            if session != nil { connect() }
        }
    }
    /// Empty means automatic. Only a deliberate cloud choice overrides local defaults.
    @Published var speechModel: String {
        didSet {
            guard speechModel != oldValue else { return }
            defaults.set(speechModel, forKey: "speechModel")
            defaults.removeObject(forKey: "voiceLocal")
            if voiceKeptLocal && live { endLive(notify: true) }
            brainSettingsChanged()
        }
    }
    @Published var liveProvider: String { didSet { defaults.set(liveProvider, forKey: "liveProvider") } }
    /// One line about the brain: who runs it, or what went wrong, in plain words.
    @Published var brainNote: String?
    /// "Use my ChatGPT plan": is the user's Codex CLI there and signed in (category only).
    @Published var chatgptSignIn: ChatGPTPlan.SignIn = .unchecked
    /// Onboarding's "Signed in on this Mac": each agent CLI's own status check (category only).
    @Published var agentAccounts: [AgentCLI: AgentAccount] = [:]
    @Published var checkingAgents = Set<AgentCLI>()
    /// The onboarding page a first run left off on (`OnboardingStep.key`), so a
    /// relaunch (macOS asks to quit and reopen after Screen Recording) resumes there.
    var onboardingResumeStep: String? {
        get { defaults.string(forKey: "onboardingStep") }
        set { defaults.set(newValue, forKey: "onboardingStep") }
    }
    /// The first-run dry run: nil = not run, else what happened.
    @Published var demo: DemoState = .idle

    enum DemoState: Equatable { case idle, running, done(planned: Int, said: String), failed(String) }

    let defaults: UserDefaults
    let overlay = OverlayController()
    let brain = BrainProcess()
    /// Keychain read for the brain we start; `--self-test` reads nothing.
    var brainKeys: ([String]) -> [String: String] = { KeychainStore.keys(for: $0) }
    /// Is a key saved for this account (existence only); `--shot` answers without the Keychain.
    var keyIsSaved: (String) -> Bool = { AppState.keyPresence.has($0) }
    /// Remembered for a few seconds: the popover's model card asks on every redraw.
    static let keyPresence = KeyPresence(lookup: { KeychainStore.has(account: $0) })
    /// `--self-test` sessions: no screen capture (plain gray frames instead),
    /// no input tap, no pointer animation and no voice, so its dry run asks for no
    /// permission, records nothing, draws nothing on screen and stays silent.
    var quietSessions = false
    var pendingText: [PendingText] = []
    var forcedMode: InputMode?
    var session: ClientSession? {
        didSet {
            guard session !== oldValue else { return }
            discardLiveReplies()
            discardMemoryCard()
            discardQuote()
            if listening { abortMicrophone() }
            _ = audioTake?.drain(at: audioClock())
        }
    }
    let mic: any MicrophoneStreaming
    var audioTake: MicrophoneTake?
    var audioTimer: Timer?
    var audioClock: () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }
    var audioSeq: UInt32 = 0
    var confirmStarted: [String: Date] = [:]
    /// The brain session task and command ids belong to (set on connect).
    var brainSession: String?

    /// `store`: where settings persist (default: `AppState.store`, read once here).
    init(store: UserDefaults = AppState.store, memory: MemoryStore = MemoryStore(),
         history: HistoryStore = HistoryStore(url: nil),
         loginItem: LaunchAtLogin = LaunchAtLogin(), microphones: AudioInputListing = CoreAudioInputs(),
         mic: any MicrophoneStreaming = MicStreamer()) {
        self.history = history
        self.mic = mic
        self.defaults = store
        self.memory = memory
        self.loginItem = loginItem
        self.microphones = microphones
        let d = store
        // Not ⌃Space on a Mac where macOS switches the input source on it: the
        // default, and a saved ⌃Space once (the popover says so). Sample and
        // self-test settings keep the plain default.
        var talkMoved = false
        if d === UserDefaults.standard {
            let loaded = CompanionSettings.load(from: d, symbolicHotKeys: AppState.symbolicHotKeys,
                                                keyboardSources: AppState.keyboardSources)
            companion = loaded.settings
            talkMoved = loaded.moved
        } else {
            companion = CompanionSettings.load(from: d)
        }
        mode = InputMode(rawValue: d.string(forKey: "mode") ?? "") ?? .background
        brainURL = d.string(forKey: "brainURL") ?? LetItCook.defaultBrainURL
        let selected = BrainLaunch.provider(named: d.string(forKey: "provider") ?? "OpenAI")
        provider = selected.name
        model = selected.modelID(d.string(forKey: "model"))
        driveConsent = d.bool(forKey: "driveConsent")
        confirmRisky = d.object(forKey: "confirmRisky") as? Bool ?? true
        let storedCountdown = d.object(forKey: "countdown") as? Int ?? 3
        countdown = min(10, max(1, storedCountdown))
        showBuddy = d.object(forKey: "showBuddy") as? Bool ?? true
        followCursor = d.object(forKey: "followCursor") as? Bool ?? true
        speed = d.object(forKey: "speed") as? Double ?? 0.5
        letModelSeeLetItCook = d.bool(forKey: "seeLetItCook")
        drawingOn = d.object(forKey: "drawingOn") as? Bool ?? true
        drawingsVisible = d.object(forKey: "drawingsVisible") as? Bool ?? true
        cursorSpeed = Theme.Buddy.Speed(rawValue: d.string(forKey: "cursorSpeed") ?? "") ?? .normal
        onboarded = d.bool(forKey: "onboarded")
        captureMode = CaptureMode(rawValue: d.string(forKey: "captureMode") ?? "") ?? .defaultMode
        privateApp = d.string(forKey: "privateApp") ?? ""
        consent = Disclosure.Consent()
        let savedSpeech = d.string(forKey: "speechModel")
        let legacy = d.bool(forKey: "voiceLocal") ? BrainLaunch.Voice.localSTT : ""
        switch savedSpeech {
        case BrainLaunch.Voice.localSTT, BrainLaunch.Voice.cloudSTT: speechModel = savedSpeech ?? legacy
        default: speechModel = LocalSpeechModel.named(savedSpeech)?.id ?? legacy
        }
        liveProvider = LiveProviders.forApp(d.string(forKey: "liveProvider"))
        autoStartBrain = d.object(forKey: "autoStartBrain") as? Bool ?? true
        updateDaily = d.bool(forKey: "updateDailyCheck")  // off unless turned on
        voiceLanguage = d.string(forKey: "voiceLanguage") ?? ""
        appleSpeechRetry = d.bool(forKey: "appleSpeechRetry")
        // Answers are written on screen; speaking them is opt-in (off until turned on).
        voiceOn = d.object(forKey: "voiceOn") as? Bool ?? false
        voiceEngine = SpeechSettings.Engine(rawValue: d.string(forKey: "voiceEngine") ?? "") ?? .system  // cloud is opt-in
        voiceName = d.string(forKey: "voiceName") ?? ""
        voiceRate = d.object(forKey: "voiceRate") as? Double ?? 0.5
        pointerTolerance = PointerTolerance(rawValue: d.string(forKey: "pointerTolerance") ?? "") ?? .standard
        attachSelection = d.bool(forKey: "attachSelection")
        suggestRoutines = d.bool(forKey: "suggestRoutines")
        tasks = history.load()
        if !suggestRoutines { TaskBook.forgetPlans(&tasks) }
        consent = Disclosure.Consent.load(grants: d.data(forKey: "disclosureGrants"),
                                          stored: d.stringArray(forKey: "disclosureRecipients"),
                                          legacyAccepted: d.bool(forKey: "disclosureAccepted") &&
                                              !(provider == "Local" && Disclosure.cloudTag(model)),
                                          legacyRecipients: { self.recipients(includeLive: false) })
        if d.object(forKey: "disclosureAccepted") != nil || d.object(forKey: "disclosureRecipients") != nil {
            d.set(consent.stored, forKey: "disclosureGrants")
            d.removeObject(forKey: "disclosureRecipients")
            d.removeObject(forKey: "disclosureAccepted")
        }
        if talkMoved { talkMovedNote = SystemShortcuts.movedNote() }
        Theme.Buddy.speed = cursorSpeed  // didSet does not run in init
        overlay.drawing.setVisibleToModel(drawingsVisible)
        if !drawingOn { overlay.drawing.store.setPaused(true) }
    }

    /// macOS's own shortcut table and enabled keyboards (read-only preferences).
    static var symbolicHotKeys: [String: Any]? {
        UserDefaults(suiteName: "com.apple.symbolichotkeys")?.dictionary(forKey: "AppleSymbolicHotKeys")
    }
    static var keyboardSources: Int {
        SystemShortcuts.keyboardSources(
            UserDefaults(suiteName: "com.apple.HIToolbox")?.array(forKey: "AppleEnabledInputSources") as? [[String: Any]])
    }

    var providerSpec: String { BrainLaunch.spec(provider: provider, model: model) }

    /// Voice flags for the brain we start (a brain someone else runs keeps its own).
    /// The voice is set to stay on this Mac: the Whisper server or a speech
    /// model downloaded in Settings > Voice. Live, which streams the mic, stays off.
    var voiceKeptLocal: Bool { !speechModel.isEmpty && speechModel != BrainLaunch.Voice.cloudSTT }
    var brainArguments: [String] { BrainLaunch.Voice(language: voiceLanguage, model: speechModel).serveArguments }

    /// Resolved services from the handshake, retained while reviewing new recipients.
    @Published var voiceSession: SessionCreated?

    /// True only when the connected brain reported that the voice stays on
    /// this Mac: what the disclosure says, and what drops the Live model's
    /// company from the recipients. The setting alone never counts.
    var voiceStaysLocal: Bool { remoteBrain == nil && BrainLaunch.Voice.staysLocal(brainReported: voiceSession?.voice_local) }

    var automaticSpeechNote: String {
        if voiceSession?.ptt_disabled == true {
            return "Push to talk is off. Choose a speech model or type your requests."
        }
        if voiceStaysLocal { return "Speech recognition runs on this Mac. Live is off." }
        return "Follows your service settings. Local planners default to typing. Cloud planners can send audio to OpenAI or DeepSeek."
    }

    // MARK: - What leaves the Mac

    var remoteBrain: String? {
        Disclosure.remoteBrain(session?.config.brainURL ?? BrainLaunch.sessionURL(brainURL))
    }

    func sharing(includeLive: Bool) -> Disclosure.Sharing {
        let stream = includeLive && voiceSession?.voice_local != true ? LiveProviders.forApp(liveProvider) : nil
        if let services = voiceSession?.services {
            return Disclosure.Sharing(services, brain: remoteBrain, live: stream, cloudReply: cloudReply)
        }
        return Disclosure.Sharing(provider: provider, model: model, liveProvider: stream,
                                  openAIKey: keyIsSaved("OPENAI_API_KEY"),
                                  localBaseURL: provider == "Local" ? localBaseURL : nil,
                                  voiceLocal: voiceStaysLocal || voiceKeptLocal, brain: remoteBrain,
                                  unverified: voiceSession != nil, cloudReply: cloudReply)
    }

    func recipients(includeLive: Bool) -> [String] { sharing(includeLive: includeLive).recipients }

    /// Where the Local (Ollama) model runs, as the brain will read it.
    var localBaseURL: String? { brainBaseURL(vendor: "ollama") }

    /// A vendor's custom base URL as the brain will read it (environment, then
    /// its config file); nil for the company's own API. The onboarding key
    /// check sends the key there, as the brain will.
    func brainBaseURL(vendor: String) -> String? {
        let config = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/letitcook/config.toml")
        let info = try? config.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
        let readable = info?.isRegularFile == true && (info?.fileSize ?? .max) <= 1 << 20
        return Disclosure.baseURL(vendor: vendor, env: ProcessInfo.processInfo.environment,
                                  configText: readable ? try? String(contentsOf: config, encoding: .utf8) : nil)
    }

    /// Who receives per-app notes (the planner only), named like the disclosure.
    var notesRecipient: String? {
        if let remoteBrain { return remoteBrain }
        if let services = voiceSession?.services { return services["planner"]?.name }
        if voiceSession != nil { return "an unverified planner" }
        return Disclosure.notesRecipient(provider: provider, model: model, localBaseURL: provider == "Local" ? localBaseURL : nil)
    }

    private var builtInService: Bool {
        if let session { return session.config.ownerToken != nil }
        return autoStartBrain && BrainLaunch.localEndpoint(brainURL) != nil
    }

    var memoryDisclosure: String? {
        guard companion.memoryEnabled else { return nil }
        guard builtInService else { return "Let it Cook keeps saved memory on this Mac and doesn’t send it to this service." }
        return notesRecipient == nil ? Disclosure.memoryLocal : Disclosure.memorySent
    }

    /// One decision for the routes, scope and model that were actually displayed.
    struct SharingReview: Equatable {
        let report: Disclosure.Sharing
        let capture: CaptureMode
        let app, live, memory: String?
        let address: String
        let planner: BrainLaunch.Provider?
        let model: String
        let consent: Disclosure.Consent
        let request: UUID?

        var plannerLabel: String {
            guard let planner else { return "Your connected service chooses the planner." }
            if planner.scripted { return "Demo · Simulated actions" }
            let name = model.range(of: #"^[a-zA-Z0-9._+:/-]{1,120}$"#, options: .regularExpression) != nil
                ? BrainLaunch.redact(model, secrets: []) : "Custom model"
            return "\(planner.name) · \(name)"
        }

        var text: String { report.summary(capture: capture, targetApp: app, memory: memory) }
        var action: String {
            if consent.covers(report.screen, capture: capture) {
                let mic = !consent.covers([], capture: capture, voice: report.voice)
                let text = !consent.covers([], capture: capture, replies: report.replies)
                if mic { return text ? "Allow Audio and Replies" : "Allow Microphone Audio" }
                if text { return "Allow Reply Text" }
            }
            return capture == .app ? "Allow One App" : "Allow Whole Display"
        }

        var change: String? {
            guard consent.accepted != nil, capture == .screen || app != nil else { return nil }
            if let line = Disclosure.newRecipientsLine(consent.unaccepted(report.recipients)) { return line }
            guard !consent.covers(report.screen, capture: capture, voice: report.voice, replies: report.replies) else { return nil }
            return capture == .screen && !consent.covers(report.screen)
                ? "Review access to the whole display." : "Review what each service will receive."
        }
    }

    var sharingReview: SharingReview {
        let planner = builtInService ? BrainLaunch.provider(named: provider) : nil
        return SharingReview(report: shownSharing, capture: captureMode, app: captureMode == .app ? sharedApp : nil,
                             live: live || wantsLive ? liveProvider : nil, memory: memoryDisclosure, address: brainURL,
                             planner: planner, model: planner?.modelID(model) ?? "", consent: consent, request: reviewRequest)
    }

    /// The app Private mode shares, nil when none is picked.
    var sharedApp: String? { privateApp.isEmpty ? nil : privateApp }

    var menuBarActivity: MenuBarActivity {
        MenuBarActivity(label: status == .connected ? label : .idle, microphoneOpen: listening || live)
    }

    /// The streaming indicator line, while connected.
    var sendingText: String {
        sharing(includeLive: live).summary(capture: captureMode, targetApp: sharedApp)
    }

    /// Apps Private mode can share: running apps with a Dock icon, not Let it Cook.
    static func shareableApps() -> [String] {
        let own = ProcessInfo.processInfo.processIdentifier
        let names = NSWorkspace.shared.runningApplications
            .filter { $0.activationPolicy == .regular && $0.processIdentifier != own && !CredentialWindows.hidden($0) }
            .compactMap(\.localizedName)
        return Array(Set(names)).sorted { $0.localizedCaseInsensitiveCompare($1) == .orderedAscending }
    }

    /// A capture change takes effect on a fresh session.
    func captureChanged(_ changed: Bool) {
        guard changed else { return }
        withdrawPending()
        discardMemoryCard()
        if session != nil || status == .connecting { connect() }
    }

    @discardableResult
    func acceptDisclosure(_ shown: SharingReview, injected: String? = BuddyModel.liveInjectedReason()) -> Bool {
        guard injected == nil, hasCaptureTarget, desktop?.check() != false, shown == sharingReview else {
            objectWillChange.send()  // a key or server setting may have changed outside the app
            return false
        }
        let wanted = needsDisclosure  // something tried to connect before
        let liveWanted = wantsLive
        let report = shown.report
        consent.accept(report.screen, capture: shown.capture, voice: report.voice, replies: report.replies)
        reviewRequest = nil
        wantsLive = false
        if liveWanted {
            setLive(true)  // connects too when needed
        } else if wanted || !pendingText.isEmpty || demo == .running {
            connect()
        }
        return !needsDisclosure
    }

    func cancelDisclosure() {
        guard needsDisclosure else { return }
        reviewRequest = nil
        wantsLive = false
        withdrawPending("Sharing canceled.")
        if status != .connected { disconnect() }
    }

    var menuBarTitle: String {
        if let remoteBrain { return "Connected to \(remoteBrain)" }
        let report = sharing(includeLive: live)
        if listening && !report.voice.isEmpty { return "Voice → " + Disclosure.list(report.voice) }
        if report.screen.isEmpty && !report.recipients.isEmpty {
            return "Voice services • " + Disclosure.list(report.recipients)
        }
        return Disclosure.menuBarTitle(capture: captureMode, targetApp: sharedApp, recipients: report.screen,
                                       active: menuBarActivity.isActive)
    }

    /// What the session gets: Demo forces dry run whatever the mode switch says.
    var effectiveMode: InputMode {
        BrainLaunch.effectiveMode(requested: forcedMode ?? mode, provider: provider, driveConsent: driveConsent)
    }

    /// Keychain accounts handed to the brain we start, as environment variables
    /// of that process only: the selected provider's, the Live model's, and
    /// OpenAI's (speech-to-text, safety checker). Read only for our own brain.
    var keyAccountsForBrain: [String] {
        BrainLaunch.brainKeyAccounts(provider: provider, liveProvider: LiveProviders.forApp(liveProvider))
    }

    /// What to say when the app uses a brain it did not start.
    var externalBrainNote: String {
        let account = BrainLaunch.provider(named: provider).keyAccount
        return BrainLaunch.externalBrainNote(brainURL: brainURL, provider: provider,
                                             keySaved: account.map { KeychainStore.has(account: $0) } ?? false)
    }

    /// Plain-words check before a real run: does the picked provider have a key?
    var missingKey: String? {
        let p = BrainLaunch.provider(named: provider)
        guard let account = p.keyAccount, !KeychainStore.has(account: account) else { return nil }
        return "\(p.name) needs a key. Paste it in Settings > Models."
    }

    var current: TaskRecord? { tasks.first { $0.state == "active" } }
    var recent: [TaskRecord] { Array(tasks.filter { $0.state != "active" }.prefix(3)) }

    // MARK: - Session

    private var connectionAttempt = UUID()
    var desktop: MacDesktop?
    var sharingPaused: Bool { defaults.bool(forKey: "sharingPaused") }

    /// Only an explicit click clears a stop from the macOS sharing menu.
    func reconnect(injected: String? = BuddyModel.liveInjectedReason()) {
        guard injected == nil, desktop?.check() != false else { return }
        defaults.removeObject(forKey: "sharingPaused")
        connect()
    }

    private func checkSharing() -> Bool {
        if sharingPaused { overlay.model.showError(ClientSession.sharingStopped); return false }
        return true
    }

    /// A lock can also arrive between retries, during service startup or before Live connects.
    func leaveDesktop(_ reason: String = MacDesktop.unavailable) {
        reviewRequest = nil
        wantsLive = false
        web.clear()
        abortMicrophone()
        disconnect()
        failPending(reason)
        discardQuote()
        dismissAnswer()
        label = .idle
        overlay.model.set(state: .idle)
        overlay.model.clearInk()
        overlay.drawing.store.clear(byUser: false)
        let pending = Set(TaskBook.pending(tasks, session: brainSession).map(\.id))
        if !pending.isEmpty {
            for i in tasks.indices where pending.contains(tasks[i].id) {
                tasks[i].state = "stopped"
                tasks[i].ended = Date()
            }
            history.schedule(tasks, session: brainSession)
        }
        brainSession = nil
        confirmStarted.removeAll()
    }

    private func disconnect(retrying: Bool = false) {
        reconnectWork?.cancel()
        reconnectWork = nil
        if !retrying { reconnectAttempt = 0 }
        connectionAttempt = UUID()
        session?.close()
        session = nil
        voiceSession = nil
        brainNote = nil
        status = .off
    }

    /// Start the local brain if needed (and allowed), then open the session.
    func connect() {
        guard desktop?.check() != false else { return }
        guard !sharingPaused else { failPending(ClientSession.sharingStopped); return }
        disconnect(retrying: true)
        let attempt = connectionAttempt
        // Nothing is captured or sent before the user accepted the disclosure.
        guard !needsDisclosure, disclosureAccepted else {
            pauseForReview()
            return
        }
        guard let url = BrainLaunch.sessionURL(brainURL) else {
            cannotConnect("Enter a valid ws:// or wss:// address in Settings > Brain.")
            return
        }
        status = .connecting
        guard autoStartBrain, BrainLaunch.localEndpoint(url.absoluteString) != nil else {
            brainNote = brain.running ? nil : externalBrainNote  // keys are never pushed to a brain we did not start
            openSession(at: url)
            return
        }
        brainNote = brain.running ? nil : "Starting the brain"
        ensureBrain(url.absoluteString) { [weak self] outcome in
            // A newer connect() owns the session now; this completion is stale.
            guard let self, self.connectionAttempt == attempt else { return }
            switch outcome {
            case .failed(let why):
                self.brainHealth(false)
                self.cannotConnect(why, retry: true)
            case .alreadyRunning where !self.brain.running:
                self.cannotConnect(BrainLaunch.foreignListenerNote(url: url.absoluteString))
            case .started, .alreadyRunning:
                if outcome == .started { self.brainHealth(true) }
                self.brainNote = self.brain.movedNote
                self.openSession(at: url)
            }
        }
    }

    /// Starts the brain we own (or finds one running), then calls `done` on
    /// the main queue; replaced in tests so no real brain starts.
    lazy var ensureBrain: (String, @escaping (BrainProcess.Outcome) -> Void) -> Void = { [unowned self] url, done in
        let accounts = self.keyAccountsForBrain
        let read = self.brainKeys
        self.brain.ensure(brainURL: url, providerSpec: self.providerSpec, arguments: self.brainArguments,
                          allowAlternate: url == LetItCook.defaultBrainURL,
                          keys: { read(accounts) }, done: done)
    }

    private func cannotConnect(_ why: String, retry: Bool = false) {
        brainNote = why
        discardQuote()
        status = .unreachable(why)
        failPending(why)
        if live {
            endLive(notify: false)
            overlay.model.showError("Connection failed. Live is off.")
        }
        if retry && reconnectAttempt > 0 { recover(after: why) }
    }

    private func pauseForReview() {
        status = .off
        reconnectAttempt = 0
        if live { wantsLive = true }
        abortMicrophone()
        requestDisclosure()
    }

    var hasBrainConnection: Bool { session != nil || status == .connecting || brain.running }

    /// Disconnect immediately, including an in-flight launch with the previous settings.
    func brainSettingsChanged() {
        withdrawPending()
        guard hasBrainConnection else { return }
        brain.stop(wait: false)  // serialized with the next ensure, only for our own child
        connect()
    }

    /// Applies a provider or model change; replaced in tests to count calls.
    lazy var applyBrainSettings: () -> Void = { [unowned self] in self.brainSettingsChanged() }

    /// A request queued for one target or mode cannot authorize a different one.
    private func withdrawPending(_ reason: String = "Settings changed. Check the new session and try again.") {
        if draft.isEmpty, demo != .running, let last = pendingText.last, last.replay != true {
            draft = last.text
        }
        failPending(reason)
    }

    func failPending(_ why: String) {
        pendingText.removeAll()
        if demo == .running {
            demo = .failed(why)
            forcedMode = nil  // the next session uses the mode the user picked
        }
    }

    func openSession(at url: URL) {
        session?.close()
        session = nil
        var cfg = SessionConfig()
        if let own = brain.ownerConnection(for: url) {
            // Only the brain this app started, at the address it bound.
            cfg.brainURL = own.url
            cfg.ownerToken = own.token
        } else if autoStartBrain, BrainLaunch.localEndpoint(url.absoluteString) != nil {
            // Auto-start on and a local address, but no brain of ours to prove
            // itself (it exited, or never started): never fall back to a
            // session without the proof.
            cannotConnect(BrainLaunch.ownBrainMissingNote, retry: true)
            return
        } else {
            cfg.brainURL = url
        }
        cfg.mode = effectiveMode
        cfg.driveConsent = driveConsent
        cfg.captureMode = captureMode
        cfg.targetApp = captureMode == .app ? sharedApp : nil  // Private mode: input and capture stay in that app
        cfg.confirmations = confirmRisky
        cfg.confirmCountdown = Double(countdown)
        cfg.captureEnabled = disclosureAccepted
        cfg.pointerTolerance = pointerTolerance
        cfg.capture.includeOwnWindows = letModelSeeLetItCook
        overlay.setVisibleToCapture(letModelSeeLetItCook)
        cfg.drawingsVisible = drawingsVisible
        overlay.drawing.setVisibleToModel(drawingsVisible)
        cfg.suggestRoutines = suggestRoutines && forcedMode == nil
        cfg.speakLive = liveVoice
        cfg.speech = speechSettings
        if appleSpeechRetry, cfg.ownerToken != nil, !quietSessions, forcedMode == nil {
            cfg.localRetry = { [language = voiceLanguage] in await MacSpeech.recognize($0, language: language) }
        }
        // Read only when the cloud voice is picked; it stays in this process.
        cfg.speechKey = replyKey
        if quietSessions {
            cfg.captureEnabled = false
            cfg.blankFrames = true
            cfg.inputTap = false
            cfg.flyToTargets = false
            cfg.speakLive = false
            cfg.speech = nil  // silent: no spoken `say`, no Keychain read for a cloud voice
        }
        let s = ClientSession(config: cfg, overlay: overlay)
        wire(s)
        status = .connecting
        session = s
        s.start()
    }

    /// What the app does with a session's events. Separate from opening it,
    /// so tests can drive a session that never connects anywhere.
    func wire(_ s: ClientSession) {
        s.desktop = desktop
        // A closed session may report late, with task and command IDs reused by the next one.
        let current = { [weak self, weak s] () -> AppState? in
            guard let s, self?.session === s else { return nil }
            return self
        }
        s.microphoneOpen = { current().map { $0.listening || $0.live } ?? false }
        s.events.stopMicrophone = {
            guard let self = current() else { return }
            self.discardMemoryCard()
            self.abortMicrophone()
        }
        s.events.authorize = { created in
            guard let self = current() else { return false }
            guard created.reviewableServices else {
                self.session = nil
                self.withdrawPending()
                self.cannotConnect("The service reported an invalid or unsupported destination. Check the service settings.")
                return false
            }
            self.voiceSession = created.reportingCloudRelays
            if self.disclosureAccepted { return true }
            self.session = nil
            self.withdrawPending()
            self.pauseForReview()
            return false
        }
        s.events.connected = { created in
            guard let self = current() else { return }
            self.status = .connected
            self.brainSession = created.session
            self.rememberedTaskIDs.removeAll()
            self.sendMemory()  // before any queued request, so its plan gets it
            if self.reconnectAttempt > 0 {  // back after a drop: say so
                self.reconnectAttempt = 0
                self.notify(.reconnected, state: .done)
            }
            // A reconnect keeps Live on, unless the voice now stays on this Mac.
            if self.live && !self.voiceKeptLocal && created.voice_local != true {
                self.session?.startLive(provider: LiveProviders.forApp(self.liveProvider))
            } else if self.live {
                self.endLive(notify: false)
            }
            let queued = self.pendingText
            self.pendingText.removeAll()
            self.session?.sendText(queued)
        }
        s.events.disconnected = { why in
            // A session we closed on purpose (reconnect, demo) reports late; ignore it.
            guard let self = current() else { return }
            if why == ClientSession.startCancelled { self.stop(); return }
            if why == ClientSession.sharingStopped || why == ClientSession.sharingFailed {
                self.defaults.set(true, forKey: "sharingPaused")
                self.leaveDesktop(why)
                self.overlay.model.showError(why)
                return
            }
            // Only a connection that was up, or a retry, recovers by itself:
            // a session refused before it opened (Drive without Input
            // Monitoring) would only fail again.
            let lost = self.status == .connected || self.reconnectAttempt > 0
            self.discardLiveReplies()
            self.discardQuote()
            self.discardMemoryCard()
            self.status = .unreachable(why)
            self.failPending(why)
            self.abortMicrophone()
            if why == ClientSession.inputRequired {
                self.reconnectAttempt = 0
                self.overlay.model.showError(why)
            } else if lost { self.recover(after: why) }
        }
        s.events.liveState = { l in
            guard let self = current() else { return }
            if l.on && self.live {
                self.mic.discardBufferedAudio()
                _ = self.audioTake?.drain(at: self.audioClock(), startingLive: true)
            }
            self.liveDetail = l.error ?? l.provider.map { "\($0.split(separator: ":").last ?? "") · \(Int((l.fps ?? 1).rounded())) fps" }
            if !l.on && self.live { self.endLive(notify: false) }
        }
        s.events.say = { text in
            guard let self = current() else { return }
            if self.live { self.offerLiveReply(text); return }
            self.demoSaid = text
            self.showAnswer(text)
        }
        s.events.liveTranscript = { t in
            if t.role == "agent", t.final == true, t.offset == 0 { current()?.offerLiveReply(t.text) }
        }
        s.events.selectionAnswer = { current()?.showAnswer($0, kind: .quote) }
        func memoryCard(_ slot: MemoryTopic, draft: String? = nil) {
            guard let self = current(), let s = self.session, self.status == .connected, s.config.ownerToken != nil,
                  self.forcedMode == nil, !self.live, !self.listening, self.overlay.model.confirm == nil else { return }
            guard self.quote == nil else {
                self.overlay.model.showError("Close the selection and ask again")
                return
            }
            self.showMemoryCard(slot, in: s, draft: draft)
        }
        s.events.memoryLookup = { memoryCard($0) }
        s.events.memoryReview = { memoryCard(.name, draft: $0) }
        s.events.label = { current()?.label = BuddyState(label: $0.label) }
        s.events.task = { current()?.taskUpdated($0) }
        s.events.commandDone = { c, out in
            guard let self = current() else { return }
            if c.line.hasPrefix("type ") { self.insertFinished(ok: out.ok, dryRun: c.mode == InputMode.dryRun.rawValue) }
            self.commandDone(c, out)
        }
        s.events.error = { e in
            guard let self = current() else { return }
            if e.code == "stale_text", self.demo == .running { self.failPending(e.message) }
            if e.code == "insert" || e.code == "bad_event" { self.insertFinished(ok: false, dryRun: false) }
            // The overlay shows the short line (ClientSession); when that
            // line could not say it all, the card has the whole reason.
            let n = CompanionNotice.error(code: e.code, message: e.message)
            if n.full != n.short { self.showProblem(n.full) }
        }
        s.events.clock = { current()?.clock($0) }
        s.events.log = { NSLog("Let it Cook: %@", $0) }
    }

    var sharesOwnWindows: Bool {
        guard status == .connected || status == .connecting else { return false }
        return session?.config.capture.includeOwnWindows ?? letModelSeeLetItCook
    }

    var canPreviewSelection: Bool {
        attachSelection && !sharesOwnWindows && status == .connected && disclosureAccepted &&
            draft.isEmpty && !live && !listening && current == nil && (answer == nil || answerKind != .memory)
    }

    func discardQuote() {
        if quote != nil { draft = ""; quote = nil }
    }

    var selectionProblem: String? {
        guard let quote else { return nil }
        if quote.omitted { return "Selection too large to preview. Select a shorter passage and reopen this box." }
        if !SelectedText.valid(quote.text) { return "Use 1 to 2,000 characters of selected text." }
        if !draft.isEmpty && !SelectedText.valid(draft) { return "Use 1 to 2,000 characters for the question." }
        if draft.trimmingCharacters(in: .whitespacesAndNewlines).lowercased().hasPrefix("/search") {
            return "Remove the selection before starting a web search."
        }
        return nil
    }

    func submitSelection() {
        guard BuddyModel.liveInjectedReason() == nil, let quote, !draft.isEmpty, selectionProblem == nil else { return }
        discardMemoryCard()
        guard attachSelection, !sharesOwnWindows, status == .connected, disclosureAccepted, !live, !listening, current == nil,
              session?.askAbout(quote, question: draft) == true else {
            showProblem("Selection unavailable. Check the connection and reselect the text.")
            return
        }
        discardQuote()
    }

    // A local stop must work during startup or while a first frame is pending.
    private static let stopWords: Set<String> = [
        "stop", "stop now", "please stop", "stop it", "stop this task", "stop the current task", "cancel", "cancel this task",
        "停", "停下", "停止", "取消", "停止操作", "停止当前任务", "停止當前任務", "取消当前任务", "取消當前任務",
        "请停止", "請停止", "请停一下", "請停一下", "请停止操作", "請停止操作", "立即停止", "请立即停止", "請立即停止"
    ]

    /// `replay`: History's "Replay in Dry-run". The title may have been written
    /// by the model or the Live model, so the brain starts it as a model task
    /// (origin "model") and it never becomes a remembered task or preference.
    func ask(_ text: String, replay: Bool = false) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if !replay, t.utf8.count <= 64,
           Self.stopWords.contains(t.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "!！.。"))) {
            draft = ""
            stop()
            return
        }
        guard !t.isEmpty, checkSharing() else { return }
        discardMemoryCard()
        if let session, status == .connected, disclosureAccepted {
            session.sendText(t, replay: replay)  // also resumes input after a stop
        } else {
            // Sent once the session is up (the brain may take a few seconds to start).
            pendingText.append(PendingText(text: t, replay: replay ? true : nil))
            if status != .connecting { connect() }
        }
        draft = ""
    }

    // MARK: - First-run dry run

    var demoSaid = ""
    var demoTaskID: String?

    /// A safe first run: a dry-run session (nothing is posted to any app) with
    /// the picked model, or the scripted Demo model when no key is set.
    func runDemo() {
        if let missing = missingKey {
            demo = .failed(missing + " Or go back and pick the Demo model.")
            return
        }
        demo = .running
        demoInstant = false
        demoSaid = ""
        demoTaskID = nil
        forcedMode = .dryRun
        pendingText = ["Find the most obvious button on screen and say what it does. Dry run: do not change anything."]
        connect()
    }

    /// The first value moment, before any key: an instant command in a dry
    /// run. The brain matches "scroll down" before any model call, so it
    /// works with no model key and makes no network call.
    var demoInstant = false
    static let instantDemoText = "scroll down"

    func runInstantDemo() {
        demo = .running
        demoInstant = true
        demoSaid = ""
        demoTaskID = nil
        forcedMode = .dryRun
        pendingText = [PendingText(text: Self.instantDemoText)]
        connect()
    }

    /// Called from task updates; finishes the demo and returns to the chosen mode.
    func demoProgress(_ t: TaskUpdated) {
        guard demo == .running else { return }
        if demoTaskID == nil { demoTaskID = t.task_id }
        guard t.task_id == demoTaskID, t.state == "done" || t.state == "stopped" else { return }
        let key = TaskBook.run(session: brainSession, task: t.task_id)
        let planned = tasks.first { $0.run == key }?.steps.count ?? 0
        demo = t.runState == "done" ? .done(planned: planned, said: demoSaid)
            : .failed(t.notes?.last ?? "The dry run stopped before it finished.")
        forcedMode = nil
        connect()
    }

    func stop() {
        wantsLive = false
        web.clear()
        discardMemoryCard()
        discardQuote()
        if status == .connecting { disconnect() }
        if demoTaskID == nil { failPending("Stopped") } else { pendingText.removeAll() }
        if session == nil { abortMicrophone() }
        session?.userStop()
    }

    // MARK: - Live

    /// Live on: the mic streams continuously to the live model, which watches
    /// the screen and acts through the same safety gate and modes.
    func setLive(_ on: Bool) {
        guard !on || (quote == nil && checkSharing()) else { return }
        if !on { wantsLive = false }
        if on == live { return }
        discardMemoryCard()
        if !on { endLive(notify: true); return }
        // Live streams the mic to its model: refused while the voice stays on
        // this Mac (the brain refuses it too), before asking for any consent.
        if voiceKeptLocal || voiceSession?.voice_local == true {
            wantsLive = false
            overlay.model.showError("Voice stays on this Mac: Live is off")
            return
        }
        // The Live model's company must be in what the user accepted; if it
        // is new, ask first (accepting turns Live on). No audio or frame before.
        guard !needsDisclosure, covers(sharing(includeLive: true)) else {
            wantsLive = true
            requestDisclosure()
            return
        }
        if listening { stopListening(cancel: true) }
        guard openMicrophone() else { return }
        live = true
        liveDetail = "Starting"
        if let session, status == .connected { session.startLive(provider: LiveProviders.forApp(liveProvider)) } else if status != .connecting { connect() }
    }

    func endLive(notify: Bool) {
        guard live else { return }
        live = false
        liveDetail = nil
        closeMicrophone()
        if notify { session?.stopLive() }
        if overlay.model.confirm == nil, overlay.model.state != .error || overlay.model.labelText == Self.noAudioWarning {
            overlay.model.set(state: .idle)
        }
    }

    private func abortMicrophone() {
        if live { endLive(notify: false) }
        if listening {
            listening = false
            closeMicrophone()
            if overlay.model.state == .listening { overlay.model.set(state: .idle) }
        }
    }

    /// A hotkey take owns the release of the same physical key.
    func startListening(shortcut: Shortcut? = nil) {
        if let shortcut, !talkAvailable || shortcut != companion.talk { return }
        guard !listening, !live, quote == nil, checkSharing() else { return }
        discardMemoryCard()
        session?.stopSpeaking()  // the talk shortcut silences Let it Cook at once
        guard !needsDisclosure, disclosureAccepted else { requestDisclosure(); return }
        guard let session, status == .connected else {
            if status != .connecting { connect() }
            overlay.model.showError("Hold again when connected")
            return
        }
        guard voiceSession?.ptt_disabled != true else {
            overlay.model.showError("Pick a speech model in Settings > Voice.")
            return
        }
        guard !voiceKeptLocal || voiceStaysLocal else {
            overlay.model.showError("Local speech unavailable. Type instead.")
            return
        }
        guard openMicrophone() else { return }
        session.resumeInput()
        session.beginAudio()
        if let shortcut {
            audioTake?.shortcut = shortcut
            session.beginPointing()
        }
        listening = true
    }

    func releaseTalkKey(_ shortcut: Shortcut) {
        if audioTake?.shortcut == shortcut { stopListening() }
    }

    func stopListening(cancel: Bool = false) {
        guard listening, !live else { return }
        let bytes = closeMicrophone(submit: !cancel)
        listening = false
        if let bytes {
            session?.endAudio(bytes: bytes)
            if status == .connected && overlay.model.confirm == nil { overlay.model.set(state: .thinking) }
        } else {
            session?.cancelAudio()
            if cancel, overlay.model.state == .listening { overlay.model.set(state: .idle) }
            if !cancel && status == .connected && overlay.model.confirm == nil { overlay.model.showError(Self.talkMicStopped) }
        }
    }

    // MARK: - Companion: microphone, answer, memory

    /// The saved microphone when it is connected; nil = system default.
    var chosenMicrophone: UInt32? {
        guard companion.microphoneUID != nil else { return nil }
        return MicrophoneChoice.resolve(uid: companion.microphoneUID, in: microphones.inputDevices())?.id
    }

    func showAnswer(_ text: String, kind: AnswerKind = .reply) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, forcedMode == nil || kind == .problem else { return }
        dismissAnswer()
        answerKind = kind
        answer = t
    }

    func showProblem(_ text: String) { showAnswer(text, kind: .problem) }

    // Keep the reader still while Live talks. A new reply replaces only the unopened one.
    private func offerLiveReply(_ text: String) {
        guard live, status == .connected, session?.config.ownerToken?.isEmpty == false, !sharesOwnWindows,
              !text.allSatisfy(\.isWhitespace) else { return }
        latestLiveReply = text
    }

    func readLatestLiveReply() {
        guard let text = latestLiveReply, !sharesOwnWindows, status == .connected else { return }
        latestLiveReply = nil
        showAnswer(text, kind: .live)
    }

    private func discardLiveReplies() {
        latestLiveReply = nil
        if answerKind == .live { dismissAnswer() }
    }

    func dismissAnswer() {
        answerExpiry?.cancel()
        answerExpiry = nil
        nameReview = nil
        insertPending = false
        answer = nil
        answerNote = nil
    }

    func discardMemoryCard() {
        session?.cancelMemoryLookup()
        if answerKind == .memory { dismissAnswer() }
    }

    private func showMemoryCard(_ slot: MemoryTopic, in s: ClientSession, draft: String? = nil) {
        overlay.model.set(state: .done, text: "See memory in Let it Cook")
        let now = Date()
        var duration = 30.0
        var review: NameReview?
        let text: String
        var note: String?
        if slot == .routines && !suggestRoutines {
            text = "Repeated steps are off. You can enable suggestions in Settings → Privacy."
        } else if slot != .routines && !companion.memoryEnabled {
            text = "Memory is off. You can turn it on in Settings."
        } else if !matchesMemoryScope(s) {
            text = "Connect to the app you want to check first."
        } else if sharesOwnWindows {
            text = "Memory is hidden while sharing Let it Cook’s windows."
        } else if let draft {
            guard MemoryStore.isNameStatement(draft) else { return }
            text = draft
            review = NameReview(scope: memoryScope)
            overlay.model.set(state: .done, text: "Check your name in Let it Cook")
        } else if slot == .routines {
            let mode = s.config.mode
            if let target = memoryScope, mode == .background || mode == .drive {
                if let summary = TaskBook.frequentSteps(in: tasks, target: target, mode: mode, now: now) {
                    text = summary.text
                    note = "History · \(target) · \(mode.rawValue.capitalized) · 30 days"
                    duration = min(duration, summary.until.timeIntervalSince(now))
                } else {
                    text = "No repeated steps in \(target) with two matching successes in the last 30 days."
                }
            } else {
                text = "Open History to check repeated steps by app and mode."
            }
        } else if let entry = memory.preference(slot, scope: memoryScope, at: now) {
            text = entry.text
            note = "Saved \(entry.at.formatted(date: .abbreviated, time: .shortened)) · \(entry.scope ?? "Screen")"
            duration = min(duration, entry.expires(preference: true).timeIntervalSince(now))
        } else {
            text = "No current preference saved for this question in \(memoryScope ?? "Screen")."
        }
        showAnswer(text, kind: .memory)
        nameReview = review
        answerNote = note
        let expiry = DispatchWorkItem { [weak self] in self?.dismissAnswer() }
        answerExpiry = expiry
        DispatchQueue.main.asyncAfter(wallDeadline: .now() + duration, execute: expiry)
    }

    /// The companion says it in a few words (40 characters at most), the
    /// bubble next to it and the card say it in full.
    func notify(_ n: CompanionNotice, state: BuddyState) {
        overlay.model.set(state: state, text: n.short)
        overlay.model.say(n.full)
        showProblem(n.full)
    }

    /// The connection dropped: say so, and try again by itself on the
    /// policy's schedule. After the last try it says it gave up, and the
    /// next request (or Settings) tries again.
    func recover(after why: String) {
        guard disclosureAccepted else {
            reconnectAttempt = 0
            return
        }
        reconnectAttempt += 1
        guard let delay = reconnectPolicy.delay(before: reconnectAttempt) else {
            reconnectAttempt = 0
            notify(.gaveUp(reason: why, tries: reconnectPolicy.tries), state: .error)
            return
        }
        notify(.reconnecting(reason: why, attempt: reconnectAttempt, of: reconnectPolicy.tries), state: .error)
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.reconnectAttempt > 0 else { return }
            self.connect()
        }
        reconnectWork = work
        scheduleReconnect(delay, work)
    }

    /// Runs a retry after its delay; replaced in tests so it runs at once.
    lazy var scheduleReconnect: (Double, DispatchWorkItem) -> Void = { delay, work in
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    func copyAnswer() {
        guard let answer, answerKind != .memory else { return }
        answerNote = AnswerActions.copy(answer, to: pasteboard) ? "Copied" : "Could not copy"
    }

    /// Type the answer into the focused field of the app the user was in.
    /// The brain runs it as a `type` command through the safety gate, in the
    /// current mode (Dry run only shows it). The popover closes first so
    /// focus goes back to that app.
    func insertAnswer(after delay: TimeInterval = 0.35) {
        guard let answer, answerKind == .reply else { return }
        guard let session, status == .connected else {
            answerNote = "Not connected to the brain."
            return
        }
        NSApp.deactivate()
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            guard let self, self.session === session, self.status == .connected,
                  self.answerKind == .reply, self.answer == answer else { return }
            self.insertPending = session.insertAnswer(answer)
            self.answerNote = self.insertPending ? "Inserting" : "Nothing to insert"
        }
    }

    /// An Insert waits for its `type` command or for the brain's error.
    var insertPending = false

    func insertFinished(ok: Bool, dryRun: Bool) {
        guard insertPending else { return }
        insertPending = false
        answerNote = !ok ? "Insert did not run" : dryRun ? "Dry run: planned, nothing typed" : "Inserted"
    }

    /// Task ids of this session already in memory (ids restart per brain session).
    var rememberedTaskIDs = Set<String>()

    private func matchesMemoryScope(_ s: ClientSession) -> Bool {
        s.config.captureMode == captureMode && s.config.targetApp == memoryScope
            && (captureMode == .screen || memoryScope != nil)
    }

    func remember(task: String) {
        guard let session, session.config.ownerToken != nil, matchesMemoryScope(session) else { return }
        do {
            // Names can be misheard. Only a user-reviewed edit may change one.
            try memory.record(task: task, scope: session.config.targetApp, allowName: false)
            sendMemory()
        } catch {
            session.setMemory("")
            showProblem("Could not save memory. Check the permissions of ~/.letitcook.")
        }
    }

    func sendMemory() {
        discardMemoryCard()
        guard status == .connected, let session, session.config.ownerToken != nil else { return }
        if companion.memoryEnabled && forcedMode == nil && matchesMemoryScope(session) {
            session.setMemory(memory.snapshot(scope: session.config.targetApp))
        } else {
            session.setMemory("")
        }
    }

    var memoryScope: String? { captureMode == .app ? sharedApp : nil }

    func addPreference(_ text: String, scope: String?, review: NameReview? = nil) throws {
        if let review {
            guard let current = nameReview, review.id == current.id, ContinuousClock.now < current.until,
                  scope == current.scope, status == .connected, let session, matchesMemoryScope(session),
                  !live, !listening, MemoryStore.isNameStatement(text)
            else { throw MemoryError.invalidPreference }
        }
        guard companion.memoryEnabled, !sharesOwnWindows, scope == memoryScope, captureMode == .screen || scope != nil else {
            throw MemoryError.invalidPreference
        }
        try memory.addPreference(text, scope: scope)
        sendMemory()
        if review != nil, let session { showMemoryCard(.name, in: session) }
        objectWillChange.send()
    }

    func clearMemory(_ entry: MemoryStore.Entry? = nil) {
        do {
            if let entry { try memory.forget(entry) } else { try memory.clear() }
        } catch {
            session?.setMemory("")
            showProblem("Could not remove memory. Check the permissions of ~/.letitcook.")
            return
        }
        if status == .connected { session?.setMemory("") }  // also discard conversational context
        sendMemory()
        objectWillChange.send()
    }

    // MARK: - Task bookkeeping

    func taskUpdated(_ t: TaskUpdated) {
        discardMemoryCard()
        let visible = TaskBook.update(t, session: brainSession, mode: effectiveMode.rawValue, in: &tasks)
        if visible, suggestRoutines, forcedMode == nil, session?.supportsRoutines == true,
           let i = tasks.firstIndex(where: { $0.run == TaskBook.run(session: brainSession, task: t.task_id) }) {
            if t.startedByUser || t.state == "stopped" { tasks[i].routineTarget = sharedApp }
            if let plan = TaskBook.reviewedPlan(t, target: sharedApp, mode: effectiveMode),
               !plan.needsQuery || session?.supportsQuery == true { tasks[i].routine = plan }
        }
        // Task ids restart with each brain session; this set is cleared on connect.
        if visible, MemoryPolicy.remembers(t, memoryOn: companion.memoryEnabled, firstRun: forcedMode != nil),
           rememberedTaskIDs.insert(t.task_id).inserted {
            remember(task: t.title)
        }
        history.schedule(tasks, session: brainSession)
        demoProgress(t)
    }

    func forgetSteps(_ task: TaskRecord, sources: Set<String>) {
        guard suggestRoutines, sources.count >= 2, TaskBook.evidence(for: task, in: tasks).ids == sources else {
            showProblem("The matching runs changed. Review the suggestion again.")
            return
        }
        var updated = tasks
        TaskBook.forgetPlans(&updated, ids: sources)
        guard history.save(updated, session: brainSession) else {
            showProblem("Could not forget these steps. Check History permissions.")
            return
        }
        discardMemoryCard()
        tasks = updated
    }

    func clearHistory() {
        discardMemoryCard()
        let pending = TaskBook.pending(tasks, session: brainSession)
        guard history.save(pending, session: brainSession) else {
            showProblem("Could not clear local history. Check its permissions.")
            return
        }
        tasks = pending
        if status == .connected, session?.config.ownerToken != nil {
            session?.setMemory("")
            sendMemory()
        }
    }

    func commandDone(_ c: WireCommand, _ out: ExecOutcome) {
        var s = Step.record(id: c.cmd_id, line: c.line, ok: out.ok, via: out.via, password: c.password_field == true)
        if let w = confirmStarted.removeValue(forKey: c.cmd_id) { s.waitedMs = Date().timeIntervalSince(w) * 1000 }
        TaskBook.record(s, session: brainSession, in: &tasks)
    }

    func clock(_ c: ClockReport) {
        guard let (i, j) = TaskBook.stepIndex(cmd: c.cmd_id, session: brainSession, in: tasks) else { return }
        var step = tasks[i].steps[j]
        (step.see, step.send, step.think, step.act, step.app, step.check) = (c.obs, c.net, c.inf, c.disp, c.app, c.fb)
        tasks[i].steps[j] = step
        history.schedule(tasks, session: brainSession)
    }
}

extension Step {
    /// Keep timing and action metadata. Never duplicate a dictated value,
    /// model answer or drawing payload into history or Copy log.
    static func record(id: String, line: String, ok: Bool, via: String, password: Bool = false) -> Step {
        func item(_ raw: String, _ description: String) -> Step {
            Step(id: id, line: raw, text: description, status: ok ? .done : .failed, ok: ok, via: via)
        }
        if password { return item("protected", "Password field input") }
        guard let c = CommandParser.parse(line)?.command else { return item("unknown", "Unknown step") }
        switch c {
        case .type, .typeElement: return item("type", "Typed text")
        case .say: return item("say", "Replied")
        case .done: return item("done", "Done")
        case .note, .taskAdd: return item(c.verb, "Updated task")
        case .pointAt, .pointElement: return item("point", "Pointed")
        case .draw: return item(c.verb, "Drew on screen")
        case .open: return item("open", "Opened target")
        case .press(let k): return item(line, "Pressed \(k.joined(separator: "+"))")
        case .wait(let ms): return item(line, "Waited \(ms) ms")
        default: return item(line, c.verb.capitalized)
        }
    }
}

final class HistoryStore {
    /// Previews and self-tests must never use the user's file.
    static var enabled = true
    private static var defaultURL: URL? {
        guard enabled else { return nil }
        return FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Let it Cook/history.json")
    }

    private let url: URL?
    private let limit: Int
    private let writer = DispatchQueue(label: "LetItCook.history", qos: .utility)
    private let pending = OSAllocatedUnfairLock<([TaskRecord], String?)?>(initialState: nil)
    private var cache: [String: (TaskRecord, Data)] = [:]  // writer only

    init(url: URL? = HistoryStore.defaultURL, limit: Int = 8 << 20) {
        self.url = url
        self.limit = limit
    }

    func load() -> [TaskRecord] {
        guard let url, let data = PrivateRecords.read(url, limit: limit) else { return [] }
        guard var rows = try? JSONDecoder().decode([TaskRecord].self, from: data) else { return [] }
        for i in rows.indices { rows[i].setDetails(rows[i].title, rows[i].notes) }
        return rows
    }

    /// The app submits snapshots on the main thread. Keep only the latest
    /// while a write is in progress, even during bursts of clock reports.
    func schedule(_ tasks: [TaskRecord], session: String?) {
        guard url != nil, pending.withLock({ slot in
            defer { slot = (tasks, session) }
            return slot == nil
        }) else { return }
        writer.async { [self] in
            let next = pending.withLock { slot in
                defer { slot = nil }
                return slot
            }
            if let next { _ = write(next.0, session: next.1) }
        }
    }

    /// Removal waits behind earlier writes so they can never restore a cleared run.
    func save(_ tasks: [TaskRecord], session: String?) -> Bool {
        writer.sync { write(tasks, session: session) }
    }

    func flush() { writer.sync {} }

    private func write(_ tasks: [TaskRecord], session: String?) -> Bool {
        guard let url else { return true }
        do {
            let rows = TaskBook.retainingHistory(tasks, session: session)
            let encoder = JSONEncoder()
            var parts = try rows.map { row -> Data in
                if let old = cache[row.id], old.0 == row { return old.1 }
                return try encoder.encode(row)
            }
            // Preserve in-flight work even when it follows older records.
            var size = parts.reduce(1) { $0 + $1.count + 1 }
            if size > limit {
                let keep = Set(TaskBook.pending(rows, session: session).map(\.id))
                for i in rows.indices.reversed() where size > limit && !keep.contains(rows[i].id) {
                    size -= parts[i].count + 1
                    parts[i] = Data()
                }
                guard size <= limit, size > 1 else { throw MemoryError.writeFailed }
            }
            var data = Data(capacity: size)
            data.append(UInt8(ascii: "["))
            cache.removeAll(keepingCapacity: true)
            for (row, bytes) in zip(rows, parts) where !bytes.isEmpty {
                if data.count > 1 { data.append(UInt8(ascii: ",")) }
                data.append(bytes)
                cache[row.id] = (row, bytes)
            }
            data.append(UInt8(ascii: "]"))
            try PrivateRecords.write(data, to: url)
            return true
        } catch {
            NSLog("Could not save task history")
            return false
        }
    }
}

/// Permission checks; none of these prompt.
final class PermissionsModel: ObservableObject {
    @Published private(set) var screen = ScreenCapturer.hasPermission
    @Published private(set) var accessibility = AXPermission.trusted
    // Microphone state lives in MicrophonePermission (LetItCookClient/Audio.swift).
    private var timer: Timer?

    func poll(_ state: AppState) {
        stopPolling()
        refresh(state)
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self, weak state] timer in
            guard let self, let state else { timer.invalidate(); return }
            self.refresh(state)
        }
    }
    func stopPolling() {
        timer?.invalidate()
        timer = nil
    }
    func refresh(_ state: AppState) {
        let sharing = state.session?.hasRecentScreenFrame == true || ScreenCapturer.hasPermission
        let trusted = AXPermission.trusted
        if screen != sharing { screen = sharing }
        if accessibility != trusted { accessibility = trusted }
    }
    /// Accessibility, Screen Recording and Microphone are all allowed (no prompt).
    static func allGranted(_ state: AppState) -> Bool {
        AXPermission.trusted && (state.session?.hasRecentScreenFrame == true || ScreenCapturer.hasPermission)
            && MicStreamer.permission == .authorized
    }
    func open(_ pane: String) {
        // macOS lists an app under a privacy setting only after the app has asked for it.
        // MicrophonePermission already handles the first audio prompt.
        if pane == "Privacy_ScreenCapture", !screen { _ = CGRequestScreenCaptureAccess() }
        if pane == AXPermission.pane, !accessibility { _ = AXPermission.check(prompt: true) }
        if let u = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") { NSWorkspace.shared.open(u) }
    }
}
