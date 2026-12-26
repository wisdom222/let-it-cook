import Foundation
import LetItCookCore
import Testing
@testable import LetItCookApp

private func step(_ id: String, _ line: String) -> Step {
    Step(id: id, line: line, text: line, status: .done)
}

@Test func aSubmittedSearchNeedsEvidenceBeforeHistoryCanRecommendIt() throws {
    let json = #"{"task_id":42,"title":"搜索天气","origin":"user","state":"stopped","outcome":"unverified","notes":["已提交，结果未确认。"]}"#
    var event = try JSONDecoder().decode(TaskUpdated.self, from: Data(json.utf8))
    let plan = #"{"request":"搜索天气","target":"FixtureApp","steps":[{"action":"type","label":"搜索","role":"AXTextField","word":2},{"action":"press","label":"搜索","role":"AXButton"}]}"#
    event.routine = try JSONDecoder().decode(RoutinePlan.self, from: Data(plan.utf8))
    var tasks: [TaskRecord] = []
    TaskBook.update(event, session: "a", mode: "background", in: &tasks)
    #expect(!tasks[0].landed && tasks[0].ended != nil && tasks[0].summary == "Unconfirmed")
    #expect(tasks[0].routine == nil && TaskBook.reviewedPlan(event, target: "FixtureApp", mode: .background) == nil)
    #expect(CompanionNotice.error(code: "unverified", message: tasks[0].notes[0]).short == "已提交，结果未确认。")
    event.state = "active"
    event.outcome = nil
    TaskBook.update(event, session: "a", mode: "background", in: &tasks)
    #expect(tasks[0].status == .active && tasks[0].ended == nil)
}

@Test func questionsEndTheRunWithoutMarkingTheRequestComplete() throws {
    let json = #"{"task_id":4503599627370495,"title":"Plan a trip","state":"done","outcome":"needs_input","notes":["Which city?"]}"#
    var event = try JSONDecoder().decode(TaskUpdated.self, from: Data(json.utf8))
    #expect(event.task_id == "4503599627370495")
    var tasks: [TaskRecord] = []
    TaskBook.update(event, session: "a", mode: "background", in: &tasks)
    #expect(tasks[0].status == .waiting && tasks[0].summary == "Needs input")
    #expect(!tasks[0].landed && tasks[0].ended != nil)
    #expect(tasks[0].notes == ["Which city?"])
    event.state = "active"
    event.outcome = nil
    TaskBook.update(event, session: "a", mode: "background", in: &tasks)
    #expect(tasks[0].status == .active && tasks[0].ended == nil)
    event.state = "done"
    TaskBook.update(event, session: "a", mode: "background", in: &tasks)
    #expect(tasks.count == 1 && tasks[0].landed)
}

@MainActor @Test func addingPreferencesLocallyNeverStartsATaskOrFallsBackToScreen() throws {
    let suite = "io.github.wisdom222.let-it-cook.preference-test.\(UUID())"
    let defaults = try #require(UserDefaults(suiteName: suite))
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent(suite)
    defer {
        defaults.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: dir)
    }
    let state = AppState(store: defaults, memory: MemoryStore(directory: dir))
    let before = state.tasks
    #expect(throws: MemoryError.invalidPreference) { try state.addPreference("Call me Jo", scope: nil) }
    state.companion.memoryEnabled = true
    state.captureMode = .app
    #expect(throws: MemoryError.invalidPreference) { try state.addPreference("Call me Jo", scope: nil) }
    state.privateApp = "Mail"
    #expect(throws: MemoryError.invalidPreference) { try state.addPreference("Call me Jo", scope: "Notes") }
    try state.addPreference("Call me Jo", scope: state.memoryScope)
    state.captureMode = .screen
    #expect(throws: MemoryError.invalidPreference) { try state.addPreference("Call me Jo", scope: "Mail") }
    try state.addPreference("离线查看日历", scope: state.memoryScope)
    #expect(state.memory.snapshot().preferences == ["离线查看日历"])
    #expect(state.memory.snapshot(scope: "Mail").preferences == ["Call me Jo"])
    #expect(state.session == nil && state.tasks == before && state.memory.contents.tasks.isEmpty)
}

@Test func aRestartedBrainStartsANewRecordForTheSameTaskID() {
    var tasks: [TaskRecord] = []
    let first = Date(timeIntervalSince1970: 1000)
    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "open Google Chrome"), session: "s_a", mode: "background", in: &tasks, now: first)
    TaskBook.record(step("c_000000000001", "press cmd+space"), session: "s_a", in: &tasks)
    TaskBook.update(TaskUpdated(taskID: "1", state: "done", title: "open Google Chrome"), session: "s_a", mode: "background", in: &tasks, now: first.addingTimeInterval(5))

    // The brain restarts: task "1" and command c_000000000001 again.
    let second = Date(timeIntervalSince1970: 2000)
    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "search YouTube"), session: "s_b", mode: "drive", in: &tasks, now: second)
    TaskBook.record(step("c_000000000001", "click 10 10"), session: "s_b", in: &tasks)
    TaskBook.update(TaskUpdated(taskID: "1", state: "done", title: "search YouTube"), session: "s_b", mode: "drive", in: &tasks, now: second.addingTimeInterval(3))

    #expect(tasks.count == 2)
    let new = tasks[0], old = tasks[1]
    #expect(new.id != old.id)
    #expect(new.title == "search YouTube" && new.mode == "drive" && new.started == second)
    #expect(new.ended == second.addingTimeInterval(3))
    #expect(new.steps.map(\.line) == ["click 10 10"])
    #expect(old.title == "open Google Chrome" && old.mode == "background" && old.started == first)
    #expect(old.ended == first.addingTimeInterval(5))
    #expect(old.steps.map(\.line) == ["press cmd+space"])
}

@Test func stepsAndClocksIgnoreStaleRecordsFromHistory() {
    // An older record (raw task id, no run) left "active" when the app quit.
    var tasks = [TaskRecord(id: "1", title: "old", state: "active", started: Date(timeIntervalSince1970: 0), mode: "background",
                            steps: [step("c_000000000001", "press cmd+space")])]
    TaskBook.record(step("c_000000000001", "type x"), session: "s_b", in: &tasks)
    #expect(tasks[0].steps.map(\.line) == ["press cmd+space"])
    #expect(TaskBook.stepIndex(cmd: "c_000000000001", session: "s_b", in: tasks) == nil)

    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "new"), session: "s_b", mode: "drive", in: &tasks)
    TaskBook.record(step("c_000000000001", "type x"), session: "s_b", in: &tasks)
    #expect(tasks.count == 2)
    #expect(tasks[0].steps.map(\.line) == ["type x"])
    #expect(tasks[1].steps.map(\.line) == ["press cmd+space"])
    #expect(TaskBook.stepIndex(cmd: "c_000000000001", session: "s_b", in: tasks)! == (0, 0))
}

@Test func olderHistoryFilesStillLoad() throws {
    let json = """
    [{"id":"2","title":"open Google Chrome","state":"done","started":700000000,"ended":700000010,"mode":"background","notes":[],
      "steps":[{"id":"c_000000000001","line":"press cmd+space","text":"Pressed cmd+space","status":"done","ok":true,"via":"pid-events"}]}]
    """
    let tasks = try JSONDecoder().decode([TaskRecord].self, from: Data(json.utf8))
    #expect(tasks.count == 1 && tasks[0].id == "2" && tasks[0].run == nil && tasks[0].steps.count == 1)
}

@Test func taskHistoryRetainsOnlyNewestFinishedRunsWithoutDroppingPendingRuns() {
    let start = Date(timeIntervalSince1970: 1000)
    var tasks = (1...200).map { number in
        TaskRecord(id: String(number), title: "Finished", state: "done", started: start, ended: start, mode: "guide")
    }
    tasks += [
        TaskRecord(id: "active", run: "test/active", title: "Active", state: "active", started: start, mode: "guide"),
        TaskRecord(id: "queued", run: "test/queued", title: "Queued", state: "queued", started: start, mode: "guide"),
    ]
    TaskBook.update(TaskUpdated(taskID: "new", state: "done", title: "New"), session: "test", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 202)
    #expect(tasks.first?.title == "New")
    #expect(!tasks.contains { $0.id == "200" })
    #expect(tasks.suffix(2).map(\.id) == ["active", "queued"])

    TaskBook.update(TaskUpdated(taskID: "active", state: "done", title: "Active"), session: "test", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 201)
    #expect(tasks.last?.id == "queued")
}

@Test func anUnfinishedRecordOfAnEarlierSessionCountsTowardTheHistoryLimit() {
    let start = Date(timeIntervalSince1970: 1000)
    // The app quit mid-task last time: that record stays "active" for good.
    let stale = TaskRecord(id: "stale", run: "old/1", title: "Interrupted", state: "active", started: start, mode: "guide")
    var tasks = [stale] + (1...199).map { number in
        TaskRecord(id: String(number), title: "Finished", state: "done", started: start, ended: start, mode: "guide")
    }
    TaskBook.update(TaskUpdated(taskID: "a", state: "done", title: "A"), session: "new", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 200 && tasks.contains { $0.id == "stale" })
    TaskBook.update(TaskUpdated(taskID: "b", state: "active", title: "B"), session: "new", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 201)  // this session's active run is outside the limit
    TaskBook.update(TaskUpdated(taskID: "c", state: "done", title: "C"), session: "new", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 201 && tasks.contains { $0.title == "B" })
    #expect(!tasks.contains { $0.id == "199" })
    for n in 0..<200 {
        TaskBook.update(TaskUpdated(taskID: "d\(n)", state: "done", title: "D"), session: "new", mode: "guide", in: &tasks, now: start)
    }
    #expect(!tasks.contains { $0.id == "stale" })
    #expect(tasks.contains { $0.title == "B" && $0.state == "active" })
}

@Suite struct WorkflowTests {
    let now = Date(timeIntervalSince1970: 1_800_000_000)
    func task(_ id: String, target: String = "FixtureApp", mode: String = "background") throws -> TaskRecord {
        let data = """
        {"request":"search for Jev","target":"\(target)","steps":[
        {"action":"type","label":"Search","role":"AXSearchField","word":3},
        {"action":"press","label":"Search","role":"AXButton"}]}
        """
        let plan = try JSONDecoder().decode(RoutinePlan.self, from: Data(data.utf8))
        return TaskRecord(id: id, run: "\(id)/1", title: plan.request, state: "done", started: now, ended: now,
                          mode: mode, routine: plan, routineTarget: target)
    }

    func template(_ id: String, label: String = "Search") throws -> TaskRecord {
        var t = try task(id)
        t.title = "Search (term hidden)"
        t.routine?.request = t.title
        t.routine?.steps[0].word = nil
        t.routine?.steps[0].parameter = "query"
        t.routine?.steps[0].label = label
        t.routine?.steps[1].label = label
        return t
    }

    @Test func aTemplateNeverBecomesAMemoryOrAReplayableTitle() throws {
        let a = try template("a")
        var event = TaskUpdated(taskID: "1", state: "active", title: a.title, origin: "user")
        var rows: [TaskRecord] = []
        #expect(TaskBook.update(event, session: "s", mode: "drive", in: &rows))
        #expect(!MemoryPolicy.remembers(event, memoryOn: true, firstRun: false))
        #expect(!rows[0].canReplay)
        event.state = "done"
        event.routine = a.routine
        func accepted() -> Bool {
            TaskBook.reviewedPlan(event, target: "FixtureApp", mode: .drive) != nil
        }
        #expect(!accepted())
        event.outcome = "completed"
        #expect(accepted())
        event.origin = "model"
        #expect(!accepted())
        event.origin = "user"
        let plan = try #require(a.routine)
        for change in 0..<8 {
            var invalid = plan
            switch change {
            case 0: invalid.steps[0].word = 1
            case 1: invalid.steps[1].label = "Send"
            case 2: invalid.steps[0].parameter = "other"
            case 3: invalid.steps[1].parameter = "query"
            case 4: invalid.steps[0].role = "AXSecureTextField"
            case 5: invalid.steps.reverse()
            case 6: invalid.steps.append(plan.steps[1])
            default: invalid.steps[0].label = "Space"
            }
            event.routine = invalid
            #expect(!accepted())
        }
        event.routine = plan
        event.title = "search for Swift"
        event.routine?.request = "search for Swift"
        #expect(!accepted())
        rows[0].steps = [Step.record(id: "1", line: #"type #1 "iPhone 17 价格""#, ok: true, via: "AX")]
        rows[0].routine = plan
        let json = try JSONEncoder().encode(rows)
        #expect(!String(decoding: json, as: UTF8.self).contains("iPhone"))
        #expect(try JSONDecoder().decode([TaskRecord].self, from: json) == rows)
    }

    @Test func matchingPrivateSearchesRequireAnotherReviewedTerm() throws {
        for label in ["Search", "搜索", "搜尋"] {
            let a = try template("a", label: label), b = try template("b", label: label)
            let p = try #require(a.routine)
            let proof = TaskBook.evidence(for: a, in: [b, a], now: now)
            #expect(proof.count == 2 && proof.search == nil)
            #expect(TaskBook.frequentSteps(in: [b, a], target: p.target, mode: .background, now: now)?.text.contains(label) == true)
            #expect(!TaskBook.Review(plan: p, mode: .background, session: "s").valid(a, in: [b, a], mode: .background, session: "s", now: now))
        }
    }

    @Test func aQueryBelongsToOneApprovalWithUnchangedEvidence() throws {
        let a = try template("a"), b = try template("b"), c = try template("c")
        let plan = try #require(a.routine)
        var review = TaskBook.Review(plan: plan, mode: .background, session: "s", sources: [a.id, b.id])
        #expect(TaskBook.stepText(plan.steps[0], in: plan.request) == "Type in “Search”")
        #expect(TaskBook.stepText(plan.steps[0], in: plan.request, includeValue: false, query: "Swift UI") == "Type in “Search”")
        func valid(_ tasks: [TaskRecord]) -> Bool {
            review.valid(a, in: tasks, mode: .background, session: "s", now: now)
        }
        for text in ["", "a", "1", "123 45", "hello 1234", "去  公园", "Swift UI ", "swift+ui", "语\n音", "密码 42",
                     "api key", "token", "pin 12", "OTP123", "安全码", "S S N 123", "CVV 123", "my PIN123", "T ok en", "code\u{200B}00", "a\u{0301}b", String(repeating: "字", count: 41)] {
            review.query = text
            #expect(!valid([a, b]))
        }
        for text in ["Swift UI", "M4 Mac mini", "iPhone 17 价格", "iPhone 17 價格", String(repeating: "字", count: 40)] {
            review.query = text
            #expect(valid([a, b]))
            #expect(TaskBook.stepText(plan.steps[0], in: plan.request, query: text) == "Type “\(text)” in “Search”")
        }
        #expect(!valid([a, c]))
        #expect(!valid([a, b, c]))
        #expect(!valid([a, a]))
        #expect(!review.valid(a, in: [a, b], mode: .background, session: "other", now: now))
        #expect(!review.valid(a, in: [a, b], mode: .drive, session: "s", now: now))
        #expect(!review.valid(a, in: [a, b], mode: .background, session: "s", now: now.addingTimeInterval(30 * 86400)))
        var failure = c
        failure.state = "unverified"
        failure.routine = nil
        #expect(!valid([failure, a, b]))
        failure.mode = "drive"
        #expect(valid([failure, a, b]))
        review.until = .now
        #expect(!valid([a, b]))
    }

    @Test func readOnlySummaryRechecksTheSameHistoryAsReplay() throws {
        let a = try task("first")
        var b = try task("second")
        b.title = "search for Maple"
        b.routine?.request = b.title
        b.ended = now.addingTimeInterval(-10)
        func summary(_ rows: [TaskRecord]) -> String? {
            TaskBook.frequentSteps(in: rows, target: "FixtureApp", mode: .background, now: now)?.text
        }
        let rows = [b, a]
        let answer = try #require(TaskBook.frequentSteps(in: rows, target: "FixtureApp", mode: .background, now: now))
        #expect(answer.text.contains("2 matching runs") && answer.text.contains("Press “Search”"))
        #expect(!answer.text.contains("Jev") && !answer.text.contains("Maple"))
        #expect(answer.until == b.ended?.addingTimeInterval(30 * 86400))
        #expect(TaskBook.frequentSteps(in: rows, target: "FixtureApp", mode: .background, now: answer.until) == nil)
        #expect(TaskBook.frequentSteps(in: rows, target: "FixtureApp", mode: .drive, now: now) == nil)
        #expect(TaskBook.frequentSteps(in: rows, target: "Other", mode: .background, now: now) == nil)
        #expect(summary([a, a]) == nil)
        var old = try task("old")
        old.ended = now.addingTimeInterval(-5)  // Later than b, earlier in History's creation order.
        old.routine = nil
        old.state = "stopped"
        #expect(summary(rows + [old]) == nil)
        #expect(TaskBook.evidence(for: a, in: rows + [old], now: now).count == 1)
        old.ended = nil
        old.state = "active"
        #expect(summary(rows + [old]) == nil)
        var forgotten = rows
        TaskBook.forgetPlans(&forgotten, ids: [a.id, b.id])
        #expect(summary(forgotten) == nil)
    }

    @Test func mostFrequentStepsUseRecencyOnlyToBreakATie() throws {
        let latest = try [task("a"), task("b")]
        var older = try ["c", "d", "e"].map { id in
            var t = try task(id)
            t.title = "look up weather"
            t.ended = now.addingTimeInterval(-1)
            t.routine?.request = t.title
            t.routine?.steps[1].label = "Lookup"
            return t
        }
        func summary() -> String? {
            TaskBook.frequentSteps(in: older + latest, target: "FixtureApp", mode: .background, now: now)?.text
        }
        #expect(summary()?.contains("Press “Lookup”") == true)
        older.removeLast()
        #expect(summary()?.contains("Press “Search”") == true)
        older.append(older[0])
        #expect(summary()?.contains("Press “Search”") == true)
    }

    @Test func reactivationCannotReuseThePreviousPlanWithoutFreshEvidence() throws {
        var tasks = try [task("a"), task("b")]
        let title = tasks[0].title
        for state in ["active", "done"] {
            TaskBook.update(TaskUpdated(taskID: "1", state: state, title: title, origin: "user"),
                            session: "a", mode: "background", in: &tasks, now: now.addingTimeInterval(1))
            #expect(tasks[0].routine == nil)
            #expect(TaskBook.evidence(for: tasks[1], in: tasks, now: now.addingTimeInterval(1)).count == 0)
        }
        #expect(tasks[0].ended == now.addingTimeInterval(1))
    }

    @Test func independentEvidenceWithFailureAndExpiry() throws {
        let a = try task("a"), b = try task("b")
        let other = try task("c", target: "Other"), drive = try task("d", mode: "drive")
        #expect(TaskBook.evidence(for: a, in: [a, a, other, drive], now: now).count == 1)
        #expect(TaskBook.evidence(for: a, in: [a, other, drive, b], now: now).count == 2)
        var changed = try task("e")
        changed.routine?.steps[0].label = "Find"
        #expect(TaskBook.evidence(for: a, in: [changed, a, b], now: now).count == 0)
        changed.routine = nil
        changed.state = "stopped"
        #expect(TaskBook.evidence(for: a, in: [a, changed, b], now: now).count == 1)
        #expect(TaskBook.evidence(for: a, in: [a, b], now: now.addingTimeInterval(31 * 86400)).count == 0)
        var history = [a, b]
        TaskBook.forgetPlans(&history)
        #expect(history.allSatisfy { $0.routine == nil && $0.routineTarget == nil })
    }

    @Test func forgetOnlyTheDisplayedEvidenceAndRequireNewRuns() throws {
        let a = try task("a"), other = try task("other", target: "Notes"), drive = try task("drive", mode: "drive")
        var b = try task("b")
        b.routine?.request = "search for Maple"
        b.title = "search for Maple"
        var history = [b, other, drive, a]
        let evidence = TaskBook.evidence(for: a, in: history, now: now)
        #expect(evidence.sources.map(\.id) == ["b", "a"])
        #expect(evidence.ids == ["a", "b"])
        let reviewed = TaskBook.Review(plan: try #require(a.routine), mode: .background, session: "one")
        #expect(reviewed.valid(a, in: history, mode: .background, session: "one", now: now))
        TaskBook.forgetPlans(&history, ids: evidence.ids)
        let saved = try JSONEncoder().encode(history)
        history = try JSONDecoder().decode([TaskRecord].self, from: saved)
        #expect(history.map(\.title) == [b.title, other.title, drive.title, a.title])
        #expect(history.filter { $0.routine != nil }.map(\.id) == ["other", "drive"])
        #expect(!reviewed.valid(a, in: history, mode: .background, session: "one", now: now))
        let fresh = try task("fresh")
        history.insert(fresh, at: 0)
        #expect(TaskBook.evidence(for: fresh, in: history, now: now).count == 1)
        history.insert(try task("next"), at: 0)
        #expect(TaskBook.evidence(for: fresh, in: history, now: now).ids == ["fresh", "next"])
    }

    @Test func differentTermsSupportOnlyTheReviewedSearch() throws {
        let a = try task("first")
        var b = try task("second")
        b.routine?.request = "Search for Maple."
        b.title = "Search for Maple."
        let evidence = TaskBook.evidence(for: b, in: [b, a], now: now)
        #expect(evidence.count == 2)
        let query = try #require(evidence.search)
        let original = try #require(b.routine)
        let edited = try #require(query.replacing("Peach", in: original))
        #expect(edited.request == "search for Peach")
        #expect(edited.steps == original.steps)
        #expect(TaskBook.stepText(edited.steps[0], in: edited.request) == "Type “Peach” in “Search”")
        for invalid in ["", "x", "Peach.", "Two words", "Hi\nGo", "piñata", "token", "验证码", "abc123", String(repeating: "字", count: 41)] {
            #expect(query.replacing(invalid, in: original) == nil)
        }
        let approved = TaskBook.Review(plan: edited, mode: .dryRun, session: "one")
        #expect(approved.valid(b, in: [b, a], mode: .dryRun, session: "one", now: now))
        #expect(!approved.valid(b, in: [b, a], mode: .background, session: "one", now: now))
        #expect(!approved.valid(b, in: [b, a], mode: .dryRun, session: "two", now: now))
        #expect(!approved.valid(b, in: [], mode: .dryRun, session: "one", now: now))
        #expect(!approved.valid(b, in: [a, b], mode: .dryRun, session: "one", now: now.addingTimeInterval(31 * 86400)))
        var impostor = b
        impostor.id = "another record"
        #expect(!approved.valid(b, in: [impostor, a], mode: .dryRun, session: "one", now: now))
        impostor = a
        impostor.run = b.run
        #expect(TaskBook.evidence(for: b, in: [b, impostor], now: now).count == 1)
        #expect(TaskBook.evidence(for: b, in: [b, impostor], now: now).search == nil)
        let same = try task("same")
        #expect(TaskBook.evidence(for: a, in: [same, a], now: now).search == nil)
        var failed = try task("failed")
        failed.title = "search for Birch"
        failed.state = "stopped"
        failed.routine = nil
        #expect(TaskBook.evidence(for: b, in: [b, failed, a], now: now).count == 1)
        b.routine?.steps[1].label = "Send"
        #expect(TaskBook.evidence(for: b, in: [b, a], now: now).search == nil)
    }

    @Test func compactChineseSearchHasTheSameReviewAndReplayTerm() throws {
        func request(_ id: String, _ text: String) throws -> TaskRecord {
            var record = try task(id)
            record.title = text
            record.routine?.request = text
            record.routine?.steps[0].word = 2
            record.routine?.steps[0].label = "搜索"
            record.routine?.steps[1].label = "搜索"
            return record
        }
        let a = try request("a", "搜索天气。"), b = try request("b", "搜索 日历")
        let evidence = TaskBook.evidence(for: a, in: [a, b], now: now)
        let plan = try #require(a.routine)
        let edited = try #require(evidence.search?.replacing("食谱", in: plan))
        #expect(edited.request == "搜索食谱")
        #expect(TaskBook.stepText(edited.steps[0], in: edited.request) == "Type “食谱” in “搜索”")
        let other = try request("c", "search for Maple")
        #expect(TaskBook.evidence(for: a, in: [a, other], now: now).count == 1)
    }

    @Test func reviewRequiresUserOriginAndShowsTheActualTerm() throws {
        let a = try task("a")
        var event = TaskUpdated(taskID: a.id, state: a.state, title: a.title, origin: "user")
        event.routine = a.routine
        let plan = try #require(TaskBook.reviewedPlan(event, target: "FixtureApp", mode: .background))
        #expect(TaskBook.stepText(plan.steps[0], in: plan.request) == "Type “Jev” in “Search”")
        #expect(TaskBook.reviewedPlan(event, target: "Other", mode: .background) == nil)
        #expect(TaskBook.reviewedPlan(event, target: "FixtureApp", mode: .dryRun) == nil)
        event.routine?.steps[0].word = 32
        #expect(TaskBook.reviewedPlan(event, target: "FixtureApp", mode: .drive) == nil)
        event.routine = plan
        event.origin = "model"
        #expect(TaskBook.reviewedPlan(event, target: "FixtureApp", mode: .drive) == nil)
    }
}

@Test func historyOmitsPrivatePayloadsAndKeepsOnlyPendingWorkOnClear() throws {
    var tasks = [TaskRecord]()
    for (id, title) in ["在搜索框输入“private phrase”", "please paste private phrase", "这是密码 292990",
                        "authorization: Bearer hidden", "open calendar"].enumerated() {
        let event = TaskUpdated(taskID: String(id), state: "active", title: title)
        TaskBook.update(event, session: "s", mode: "background", in: &tasks)
    }
    #expect(tasks.filter(\.canReplay).map(\.title) == ["open calendar"])
    let lines = [#"type "private phrase""#, #"type #9 "private phrase""#, #"say "private phrase""#,
                 #"done "private phrase""#, #"point 1 2 "private phrase""#, "bad private phrase"]
    tasks[0].steps = lines.map { Step.record(id: "step", line: $0, ok: true, via: "test") }
    tasks[0].steps.append(Step.record(id: "step", line: "press 7", ok: true, via: "test", password: true))
    let json = String(decoding: try JSONEncoder().encode(tasks), as: UTF8.self)
    for value in ["private phrase", "292990", "Bearer", "hidden", "press 7", "Pressed 7"] { #expect(!json.contains(value)) }
    tasks[0].state = "done"
    tasks[1].state = "queued"
    tasks[2].run = "old/3"
    #expect(TaskBook.pending(tasks, session: "s").count == 3)
    #expect(TaskBook.pending(tasks, session: nil).isEmpty)
}

@Suite struct HistoryWritingTests {
    let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    var file: URL { folder.appendingPathComponent("history.json") }

    func row(_ id: String, state: String = "done") -> TaskRecord {
        TaskRecord(id: id, run: "s/\(id)", title: "Review “日历”, \(id)", state: state,
                   started: Date(timeIntervalSince1970: 100), mode: "background")
    }

    @Test func optedOutTitlesAndNotesStayHiddenAcrossUpdatesAndReload() throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = HistoryStore(url: file)
        var rows = [row("1"), row("2")]
        rows[0].title = "不要记录这段话"
        rows[0].notes = ["private phrase"]
        rows[1].notes = ["public", "don't save this"]
        #expect(store.save(rows, session: "s"))
        rows = store.load()
        #expect(!rows[0].canReplay && rows[0].notes.isEmpty)
        #expect(rows[1].notes == ["public"])
        var event = TaskUpdated(taskID: "1", state: "done", title: "replacement")
        event.notes = ["private phrase"]
        #expect(!TaskBook.update(event, session: "s", mode: "background", in: &rows))
        #expect(!rows[0].canReplay && rows[0].notes.isEmpty)
    }

    @Test func burstsSaveTheLatestClockAndClearWins() throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = HistoryStore(url: file)
        var tasks = [row("1", state: "active"), row("2")]
        tasks[0].steps = [step("cmd", "press #2")]
        for i in 0..<100 {
            tasks[0].steps[0].app = Double(i)
            store.schedule(tasks, session: "s")
        }
        store.flush()
        #expect(store.load() == tasks)
        let attrs = try FileManager.default.attributesOfItem(atPath: file.path)
        #expect((attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600)
        for _ in 0..<50 { store.schedule(tasks, session: "s") }
        let remaining = TaskBook.pending(tasks, session: "s")
        #expect(store.save(remaining, session: "s"))
        store.flush()
        #expect(HistoryStore(url: file).load() == remaining)
        #expect(store.save([], session: "s"))
        #expect(try Data(contentsOf: file) == Data("[]".utf8))
    }

    @Test func sizeLimitKeepsNewestFinishedAndPendingRows() throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let pending = row("3", state: "queued")
        let expected = [row("1"), pending]
        let limit = try JSONEncoder().encode(expected).count
        let store = HistoryStore(url: file, limit: limit)
        #expect(store.save([row("1"), row("2"), pending], session: "s"))
        #expect(store.load() == expected)
        #expect(try Data(contentsOf: file).count == limit)
        var oversized = pending
        oversized.title = String(repeating: "x", count: limit)
        #expect(!store.save([oversized], session: "s"))
        oversized.state = "done"
        #expect(!store.save([oversized], session: "s"))
        #expect(store.load() == expected)
    }

    @Test func forgettingDoesNotReuseCachedSteps() throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = HistoryStore(url: file)
        let fixture = WorkflowTests()
        var evidence = try [fixture.task("a"), fixture.task("b")]
        #expect(store.save(evidence, session: "s"))
        store.schedule(evidence, session: "s")
        TaskBook.forgetPlans(&evidence, ids: ["a", "b"])
        #expect(store.save(evidence, session: "s"))
        store.flush()
        #expect(store.load() == evidence)
        #expect(store.load().allSatisfy { $0.routine == nil })
    }
}
