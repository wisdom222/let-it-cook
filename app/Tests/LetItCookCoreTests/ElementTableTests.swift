import Foundation
import Testing
@testable import LetItCookCore

@Suite struct ElementTableTests {
    func cmd(_ s: String) -> Command? { CommandParser.parse(s)?.command }
    func rejected(_ s: String) -> String? {
        if case .rejected(let r)? = CommandParser.parse(s)?.result { return r }
        return nil
    }

    @Test func elementLinesParseLikeThePythonGrammar() {
        #expect(cmd("press #12") == .pressElement(n: 12))
        #expect(cmd("click #3") == .pressElement(n: 3))
        #expect(cmd(#"type #7 "Jev""#) == .typeElement(n: 7, text: "Jev"))
        // The brain's canonical quoting (Python `quote`) round-trips.
        #expect(cmd(#"type #7 "a \"b\"\n""#) == .typeElement(n: 7, text: "a \"b\"\n"))
        #expect(cmd("focus #1") == .focusElement(n: 1))
        #expect(cmd("press #12")?.element == 12 && cmd("press return")?.element == nil)
        #expect(cmd("press #2")?.isMutating == true && cmd("focus #2")?.isMutating == true)
        #expect(cmd("press #2")?.point == nil)  // no coordinates: never planned as pointer events
        #expect(rejected("press #2 left") != nil)
        #expect(rejected("rightclick #2") != nil)
        #expect(rejected("type #1 Jev") != nil)
        #expect(rejected("focus 3") != nil)
        #expect(rejected("press #0") != nil)
        #expect(CommandParser.parse("Focus on the field") == nil)  // prose
        #expect(cmd(##"type "#1 hi""##) == .type(text: "#1 hi"))  // plain typing is unchanged
    }

    @Test func elementCommandsPlanNoOSEvents() throws {
        var held = HeldState()
        for c in [Command.pressElement(n: 1), .typeElement(n: 1, text: "x"), .focusElement(n: 1)] {
            #expect(try EventPlanner.plan(c, mapping: nil, held: &held).isEmpty)
        }
    }

    func snap(_ role: String = "AXButton", name: String = "Send", f: [Double] = [10, 20, 60, 24], enabled: Bool = true, pid: Int32 = 42)
        -> ElementSnapshot
    {
        ElementSnapshot(role: role, name: name, frame: f, enabled: enabled, pid: pid)
    }

    @Test func staleCheckComparesRoleNameAndFrame() {
        let then = snap()
        #expect(ElementCheck.changed(then, snap()) == nil)
        #expect(ElementCheck.changed(then, snap(f: [10.6, 20, 60, 24.4])) == nil)  // rounding
        #expect(ElementCheck.changed(then, snap(enabled: false)) == nil)  // reported separately
        #expect(ElementCheck.changed(then, nil) == "element gone")
        #expect(ElementCheck.changed(then, snap("AXStaticText")) == "role changed")
        #expect(ElementCheck.changed(then, snap(name: "Delete")) == "label changed")
        #expect(ElementCheck.changed(then, snap(f: [10, 60, 60, 24])) == "frame changed")
        #expect(ElementCheck.changed(then, snap(pid: 7)) == "element in another process")
    }

    func entry(_ role: String, _ x: Int, _ y: Int, actionable: Bool, enabled: Bool = true, ref: Int) -> ElementEntry<Int> {
        ElementEntry(info: AXElementInfo(role: role, title: "t\(ref)", x: x, y: y, w: 10, h: 10), actionable: actionable,
                     snapshot: snap(role, name: "t\(ref)", enabled: enabled), ref: ref, window: 42)
    }

    @Test func tableListsActionableFirstInReadingOrderAndCaps() {
        let items = [
            entry("AXStaticText", 0, 0, actionable: false, ref: 1),
            entry("AXButton", 50, 100, actionable: true, ref: 2),
            entry("AXButton", 10, 100, actionable: true, ref: 3),
            entry("AXButton", 0, 0, actionable: true, enabled: false, ref: 4),
            entry("AXTextField", 0, 40, actionable: true, ref: 5),
        ]
        let (all, cut) = ElementOrdering.numbered(items)
        #expect(all.map(\.ref) == [5, 3, 2, 4, 1] && !cut)
        #expect(all.map { $0.info.n } == [1, 2, 3, 4, 5])
        #expect(all[3].info.enabled == false && all[0].info.enabled == nil)
        let (few, cut2) = ElementOrdering.numbered(items, limit: 2)
        #expect(few.map(\.ref) == [5, 3] && cut2)
        #expect(ElementOrdering.sameTable(all, ElementOrdering.numbered(items).0))
        #expect(!ElementOrdering.sameTable(all, few))
    }

    @Test func storeKeepsTheLastTables() {
        var s = ElementTableStore<Int>(capacity: 2)
        let (t, _) = ElementOrdering.numbered([entry("AXButton", 0, 0, actionable: true, ref: 9)])
        let a = s.add(t), b = s.add(t), c = s.add(t)
        #expect(Set([a, b, c]).count == 3 && s.latest == c)
        #expect(s.lookup(table: a, n: 1) == nil)  // evicted
        #expect(s.lookup(table: c, n: 1)?.ref == 9 && s.lookup(table: c, n: 2) == nil)
        #expect(s.lookup(table: c, n: 0) == nil && s.lookup(table: c, n: Int.min) == nil)
        #expect(s.lookup(table: c, n: Int.max) == nil)
        s.removeAll()
        #expect(s.latest == nil && s.lookup(table: c, n: 1) == nil)
        var sparse = t
        sparse[0].info.n = 3
        let fresh = s.add(sparse)
        #expect(fresh != c && s.lookup(table: fresh, n: 1) == nil)
        #expect(s.lookup(table: fresh, n: 3)?.ref == 9)
    }

    @Test func reuseRequiresTheSameHandleSnapshotAndTruncation() {
        var s = ElementTableStore<Int>()
        let (rows, _) = ElementOrdering.numbered([entry("AXButton", 0, 0, actionable: true, ref: 1)])
        let id = s.add(rows, truncated: true)
        #expect(s.matching(rows, truncated: true, sameRef: ==) == id)
        #expect(s.matching(rows, truncated: false, sameRef: ==) == nil)
        var changed = rows
        changed[0].window = 51
        #expect(s.matching(changed, truncated: true, sameRef: ==) == nil)
        changed[0].window = nil
        #expect(s.matching(changed, truncated: true, sameRef: ==) == nil)
        changed = rows
        changed[0].ref = 2
        #expect(s.matching(changed, truncated: true, sameRef: ==) == nil)
        changed = rows
        changed[0].snapshot.pid += 1
        #expect(s.matching(changed, truncated: true, sameRef: ==) == nil)
        changed = rows
        changed[0].info.title = "Cancel"
        #expect(s.matching(changed, truncated: true, sameRef: ==) == nil)
        changed = rows
        changed[0].info.inexact = true
        #expect(s.matching(changed, truncated: true, sameRef: ==) == nil)
    }

    @Test func nativeButtonPressRequiresTheLatestCompleteTable() {
        var s = ElementTableStore<Int>()
        var (rows, _) = ElementOrdering.numbered([entry("AXButton", 0, 0, actionable: true, ref: 1)])
        let id = s.add(rows)
        #expect(s.lookup(table: id, n: 1, axOnly: true)?.ref == 1)
        rows[0].info.inexact = true
        let ambiguous = s.add(rows)
        #expect(s.lookup(table: id, n: 1, axOnly: true) == nil)
        #expect(s.lookup(table: ambiguous, n: 1, axOnly: true) == nil)
        #expect(s.lookup(table: id, n: 1)?.ref == 1)
        rows[0].info.inexact = nil
        let cut = s.add(rows, truncated: true)
        #expect(s.lookup(table: cut, n: 1, axOnly: true) == nil)
        rows[0].window = nil
        let orphan = s.add(rows)
        #expect(s.lookup(table: orphan, n: 1, axOnly: true) == nil)
    }

    @Test func searchFollowsTheTwoHandlesAcrossRenumberingOnly() {
        let field = entry("AXTextField", 10, 0, actionable: true, ref: 1)
        let button = entry("AXButton", 70, 0, actionable: true, ref: 2)
        var store = ElementTableStore<Int>(capacity: 2)
        let original = store.add(ElementOrdering.numbered([field, button]).0)
        var current = ElementOrdering.numbered([entry("AXButton", 0, 0, actionable: true, ref: 3), field, button]).0
        current[1].info.value = "Peach"
        func check(_ rows: [ElementEntry<Int>]) -> Int? {
            var tables = store
            var ref = WireCommand.ElementRef(table: tables.add(rows), n: 3)
            ref.search = .init(table: original, field: 1, button: 2, current_field: 2)
            return tables.searchField(ref, button: rows[2], sameRef: ==)?.ref
        }
        #expect(check(current) == 1)
        for i in [1, 2] {
            var copy = current
            copy[i].ref += 100
            #expect(check(copy) == nil)
            copy = current
            copy[i].snapshot.pid += 1
            #expect(check(copy) == nil)
            copy = current
            copy[i].info.inexact = true
            #expect(check(copy) == nil)
            copy = current
            copy[i].window = 99
            #expect(check(copy) == nil)
        }
        var empty = current
        empty[1].info.value = nil
        #expect(check(empty) == nil)
        _ = store.add(current)
        #expect(check(current) == nil) // original evicted
    }

    @Test func reviewedFillsRequireAnExactEmptyFieldInTheLatestWindow() throws {
        let wire = try JSONDecoder().decode(WireCommand.self, from: Data(
            ##"{"cmd_id":"c","line":"type #1 \"maple\"","element":{"table":"a","n":1,"empty":true},"ax_only":true}"##.utf8))
        #expect(wire.element?.empty == true)
        for change in ["none", "search", "old", "cut", "draft", "inexact", "window", "button", "keys", "disabled"] {
            let role = change == "search" ? "AXSearchField" : change == "button" ? "AXButton" : "AXTextField"
            var s = ElementTableStore<Int>()
            var row = entry(role, 10, 0, actionable: true, enabled: change != "disabled", ref: 1)
            if change == "draft" { row.info.value = " " }
            if change == "inexact" { row.info.inexact = true }
            if change == "window" { row.window = nil }
            let id = s.add(ElementOrdering.numbered([row]).0, truncated: change == "cut")
            if change == "old" { _ = s.add([]) }
            let match = s.lookup(table: id, n: 1, axOnly: change != "keys", empty: true)
            #expect((match != nil) == (change == "none" || change == "search"))
            #expect(s.lookup(table: id, n: 1) != nil)
        }
    }

    @Test func searchRejectsPartialOriginalFieldOrButton() {
        let field = entry("AXTextField", 10, 0, actionable: true, ref: 1)
        let button = entry("AXButton", 70, 0, actionable: true, ref: 2)
        for i in 0...1 {
            var store = ElementTableStore<Int>()
            var rows = ElementOrdering.numbered([field, button]).0
            rows[i].info.inexact = true
            let original = store.add(rows)
            rows[i].info.inexact = nil
            rows[0].info.value = "Peach"
            var ref = WireCommand.ElementRef(table: store.add(rows), n: 2)
            ref.search = .init(table: original, field: 1, button: 2, current_field: 1)
            #expect(store.searchField(ref, button: rows[1], sameRef: ==) == nil)
        }
    }

    @Test func aSearchReceiptRequiresBothControlsAndTheSameWindow() {
        var rows = ElementOrdering.numbered([
            entry("AXTextField", 0, 0, actionable: true, ref: 1),
            entry("AXButton", 80, 0, actionable: true, ref: 2)
        ]).0
        var store = ElementTableStore<Int>(capacity: 1)
        var ref = WireCommand.ElementRef(table: store.add(rows), n: 2)
        ref.search = .init(table: "e0", field: 1, button: 2, current_field: 1)
        rows.append(entry("AXStaticText", 0, 40, actionable: false, ref: 3))
        #expect(store.followsSearch(ref, in: rows.reversed(), sameRef: ==))
        for i in rows.indices {
            var other = rows
            other[i].window = nil
            #expect(!store.followsSearch(ref, in: other, sameRef: ==))
            other[i].window = 43
            #expect(!store.followsSearch(ref, in: other, sameRef: ==))
            if i < 2 {
                other = rows
                other[i].ref += 10
                #expect(!store.followsSearch(ref, in: other, sameRef: ==))
            }
        }
        _ = store.add(rows)
        #expect(!store.followsSearch(ref, in: rows, sameRef: ==))
    }

    @Test func layerWinsAndEqualKeysKeepTreeOrderEvenAtTheLimit() {
        var rows = [4, 3, 2, 1].map { entry("AXButton", 5, 10, actionable: true, ref: $0) }
        rows[2].info.layer = "sheet"
        let (top, cut) = ElementOrdering.numbered(rows, limit: 3)
        #expect(cut && top.map(\.ref) == [2, 4, 3])
        #expect(ElementOrdering.numbered(rows, limit: -1).0.isEmpty)
        #expect(rows.allSatisfy { $0.info.n == nil })
    }

    @Test func wireShapes() throws {
        let w = try Envelope.decode(#"{"type":"computer.commands","id":"e","ts":1,"data":{"cmds":[{"cmd_id":"c_1","line":"press #3","element":{"table":"e4","n":3}}]}}"#)
        let c = try w.payload(CommandsEvent.self).cmds[0]
        #expect(c.element == WireCommand.ElementRef(table: "e4", n: 3))
        let msg = AXElements(table: "e1", frameSeq: 9, frame: [872, 576],
                             elements: [AXElementInfo(role: "AXButton", title: "Search", x: 1, y: 2, w: 3, h: 4, n: 1)])
        let json = try Envelope(type: EventType.axElements, ts: 0, data: JSONValue.from(msg)).encoded()
        #expect(json.contains(#""n":1"#) && json.contains(#""frame_seq":9"#) && !json.contains("enabled") && !json.contains("unchanged"))
        #expect(LetItCook.capabilities.contains("ax.elements"))
    }
}
