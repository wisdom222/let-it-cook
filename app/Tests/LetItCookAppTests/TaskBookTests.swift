import Foundation
import LetItCookCore
import Testing
@testable import LetItCookApp

private func step(_ id: String, _ line: String) -> Step {
    Step(id: id, line: line, text: line, status: .done)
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

    @Test func independentEvidenceWithFailureAndExpiry() throws {
        let a = try task("a"), b = try task("b")
        let other = try task("c", target: "Other"), drive = try task("d", mode: "drive")
        #expect(TaskBook.repetitions(of: a, in: [a, a, other, drive], now: now) == 1)
        #expect(TaskBook.repetitions(of: a, in: [a, other, drive, b], now: now) == 2)
        var changed = try task("e")
        changed.routine?.steps[0].label = "Find"
        #expect(TaskBook.repetitions(of: a, in: [changed, a, b], now: now) == 0)
        changed.routine = nil
        changed.state = "stopped"
        #expect(TaskBook.repetitions(of: a, in: [a, changed, b], now: now) == 1)
        #expect(TaskBook.repetitions(of: a, in: [a, b], now: now.addingTimeInterval(31 * 86400)) == 0)
        var history = [a, b]
        TaskBook.forgetPlans(&history)
        #expect(history.allSatisfy { $0.routine == nil && $0.routineTarget == nil })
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
    let json = String(decoding: try JSONEncoder().encode(tasks), as: UTF8.self)
    for value in ["private phrase", "292990", "Bearer", "hidden"] { #expect(!json.contains(value)) }
    tasks[0].state = "done"
    tasks[1].state = "queued"
    tasks[2].run = "old/3"
    #expect(TaskBook.pending(tasks, session: "s").count == 3)
    #expect(TaskBook.pending(tasks, session: nil).isEmpty)
}
