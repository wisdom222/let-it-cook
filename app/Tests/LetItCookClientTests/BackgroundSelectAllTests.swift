import ApplicationServices
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

/// Only fake AX attributes and a recording poster. No app is opened.
@Suite struct BackgroundSelectAllTests {
    final class Field {
        var value = "海棠"
        var range = NSRange(location: 2, length: 0)
        var focused = true
        var writes: [String] = []
        var reads = 0

        func field() -> Executor.AXTextField {
            var field = Executor.AXTextField(read: { self.reads += 1; return (self.value, self.range) }, isSettable: { _ in true },
                set: { attribute, text in
                    self.writes.append(attribute)
                    self.value = attribute == kAXValueAttribute ? text :
                        (self.value as NSString).replacingCharacters(in: self.range, with: text)
                    self.range = NSRange(location: self.value.utf16.count, length: 0)
                    return true
                })
            field.setRange = { self.range = $0; return true }
            return field
        }
    }

    func executor() -> Executor {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        ex.resolveOpen = { _ in .app(path: "/tmp/FixtureApp.app") }
        ex.performOpen = { _, _ in nil }
        ex.runningPID = { _ in 42 }
        _ = ex.execute(.open(target: "FixtureApp"), mapping: nil)  // route plain type to the stub pid
        ex.axTypeSettleTimeout = 0
        return ex
    }

    @Test func aStopDuringAttributeQueriesPreventsSelectionAndTextChanges() throws {
        let ex = executor(), input = Field(), range = input.range
        var field = input.field(), stop = false
        ex.interruption = { stop ? .moved : nil }
        field.isSettable = { _ in stop = true; return true }
        #expect(!ex.selectAll(field: field, pid: 42, planned: []) { _ in true }.ok)
        #expect(input.range == range && ex.selectedAll == nil)
        stop = false
        let out = try #require(ex.axType("ignored", field: field, planned: []))
        #expect(!out.ok && input.writes.isEmpty && ex.postedCount == 0)
    }

    @Test func aStopDuringWriteVerificationSkipsFurtherPolling() throws {
        let ex = executor(), input = Field()
        var field = input.field()
        field.set = { _, _ in true }
        ex.axTypeSettleTimeout = 1
        ex.interruption = { input.reads >= 2 ? .moved : nil }
        var sleeps = 0
        ex.axTypeSleep = { _ in sleeps += 1 }
        let out = try #require(ex.axType("pending", field: field, planned: []))
        #expect(!out.ok && input.reads == 2 && sleeps == 0 && ex.postedCount == 0)
    }

    @Test func onlyAnExactSelectAllWithoutHeldInputMatches() {
        var held = HeldState()
        #expect(Executor.isSelectAll(["cmd", "a"], held: held))
        #expect(Executor.isSelectAll(["rightcmd", "a"], held: held))
        for keys in [["cmd", "c"], ["cmd", "shift", "a"], ["a"], ["control", "a"]] {
            #expect(!Executor.isSelectAll(keys, held: held))
        }
        held.keys = ["shift"]
        #expect(!Executor.isSelectAll(["cmd", "a"], held: held))
    }

    @Test func replacingIdenticalTextNeverAppends() {
        let ex = executor(), input = Field()
        input.value = "松竹🍎"
        for text in ["海棠", "海棠"] {
            let out = ex.selectAll(field: input.field(), pid: 42, planned: []) { _ in input.focused }
            #expect(out.ok && out.via == "ax-select-all")
            #expect(input.range == NSRange(location: 0, length: input.value.utf16.count))
            #expect(ex.execute(.type(text: text), mapping: nil).ok)
            #expect(input.value == text && ex.selectedAll == nil)
        }
        #expect(input.writes == [kAXSelectedTextAttribute, kAXSelectedTextAttribute])
        #expect(ex.postedCount == 0)
    }

    @Test func elementReplacementChecksTheTargetAndUsesValueWithoutAppending() throws {
        let ex = executor(), input = Field()
        var field = input.field()
        field.isSettable = { $0 != kAXSelectedTextAttribute }
        // This handle only distinguishes an element request from a plain type.
        // No AX attribute is queried.
        let node = AXNode.application(pid: ProcessInfo.processInfo.processIdentifier)
        for same in [false, true] {
            _ = ex.selectAll(field: field, pid: 42, planned: []) { $0 == nil || same }
            let selection = try #require(ex.selectedAll)
            let out = ex.replaceSelection(selection, text: "新月", pid: 42, requested: node, planned: [])
            #expect(out.ok == same)
            #expect(input.value == (same ? "新月" : "海棠"))
        }
        #expect(input.writes == [kAXValueAttribute])
    }

    @Test func changedProcessFocusValueOrRangeRefusesTheWrite() {
        for change in ["pid", "focus", "value", "range"] {
            let ex = executor(), input = Field()
            _ = ex.selectAll(field: input.field(), pid: change == "pid" ? 41 : 42, planned: []) { _ in input.focused }
            if change == "focus" { input.focused = false }
            if change == "value" { input.value = "海风" }  // same length
            if change == "range" { input.range = NSRange(location: 2, length: 0) }
            #expect(ex.execute(.type(text: "新月"), mapping: nil).error == "stale_target")
            #expect(ex.selectedAll == nil && input.writes.isEmpty && ex.postedCount == 0)
        }
    }

    @Test func ignoredSelectionOrWriteIsNeverRetriedAsAnAppend() {
        let ex = executor(), input = Field()
        var field = input.field()
        field.setRange = { _ in true }
        #expect(ex.selectAll(field: field, pid: 42, planned: []) { _ in true }.error == "selection_unverified")
        #expect(ex.selectedAll == nil)
        field = input.field()
        field.set = { attr, _ in input.writes.append(attr); return true }
        _ = ex.selectAll(field: field, pid: 42, planned: []) { _ in true }
        #expect(ex.execute(.type(text: "新月"), mapping: nil).error == "replacement_unverified")
        #expect(input.writes.count == 1 && ex.postedCount == 0)
    }

    @Test func stopAndInterveningCommandsDiscardTheSelection() {
        let ex = executor(), input = Field()
        _ = ex.selectAll(field: input.field(), pid: 42, planned: []) { _ in true }
        ex.releaseAll()
        #expect(ex.selectedAll == nil)
        _ = ex.selectAll(field: input.field(), pid: 42, planned: []) { _ in true }
        _ = ex.execute(.say(text: "next"), mapping: nil)
        #expect(ex.selectedAll == nil)
    }

    @Test func secureValueIsNeverRead() {
        let ex = Executor(mode: .background, poster: RecordingPoster()), input = Field()
        var secure = input.field()
        secure.isSecure = true
        #expect(!ex.selectAll(field: secure, pid: 42, planned: []) { _ in true }.ok)
        #expect(ex.axType("example", field: secure, planned: [])?.ok == true)
        #expect(input.reads == 0)
    }

    @Test func reviewedFillChecksTheDraftAgainAndReportsOnlyAnExactMatch() {
        for attr in [kAXSelectedTextAttribute, kAXValueAttribute] {
            for change in ["none", "draft", "caret", "secure", "late", "autofill", "focus", "after", "ignored", "normalized", "unavailable"] {
                let ex = executor(), input = Field(), text = "新 月"
                input.value = change == "draft" ? "old" : ""
                input.range = NSRange(location: change == "caret" ? 1 : 0, length: 0)
                var field = input.field()
                field.isSecure = change == "secure"
                field.isSettable = { key in
                    if change == "late" { input.value = "other" }
                    return key == attr && change != "unavailable"
                }
                if change == "ignored" || change == "normalized" {
                    field.set = { key, _ in
                        input.writes.append(key)
                        input.value = change == "ignored" ? "" : "新\u{00a0}月"
                        return true
                    }
                }
                let out = ex.fillEmpty(text, field: field) {
                    if change == "autofill" { input.value = "draft" }
                    return change != "focus" && (change != "after" || input.writes.isEmpty)
                }
                let posted = ["none", "after", "ignored", "normalized"].contains(change)
                #expect(input.writes == (posted ? [attr] : []) && ex.postedCount == 0)
                #expect(out.ok == (change == "none"))
                #expect(out.observed == (out.ok ? ["field": "matched"] : [:]))
                if out.ok { #expect(input.value == text) }
                if change == "secure" { #expect(input.reads == 0) }
                if change == "after" { #expect(out.error == "action_unverified") }
            }
        }
    }

    @Test func bothSettersRespectTheUTF16SelectionAndKeepOtherTextLocal() {
        let ex = executor()
        for attr in [kAXSelectedTextAttribute, kAXValueAttribute] {
            let input = Field()
            input.value = "甲🍎乙"
            input.range = NSRange(location: 1, length: 2)
            var field = input.field()
            field.isSettable = { $0 == attr }
            let out = ex.axType("新月", field: field, planned: [])
            #expect(out?.ok == true && input.value == "甲新月乙")
            #expect(input.writes == [attr] && out?.observed["value"] == nil)
        }
    }

    @Test func missingValueOrSelectionCannotReplaceADraft() {
        let ex = executor()
        for change in ["value", "selection", "split", "past-end"] {
            let input = Field()
            input.value = "🍎草稿"
            var field = input.field()
            field.isSettable = { $0 == kAXValueAttribute }
            switch change {
            case "value": field.read = { nil }
            case "selection": field.read = { (input.value, nil) }
            case "split": input.range = NSRange(location: 1, length: 0)
            default: input.range = NSRange(location: 2, length: Int.max)
            }
            #expect(ex.axType("x", field: field, planned: [])?.ok != true)
            #expect(input.writes.isEmpty && input.value == "🍎草稿")
        }
    }

    @Test func anUncertainWriteNeverFallsThroughToAnotherSetterOrKeys() {
        let ex = executor()
        for reportedSuccess in [true, false] {
            let input = Field()
            var field = input.field()
            field.set = { attr, text in
                input.writes.append(attr)
                input.value = "other " + text
                return reportedSuccess
            }
            let out = ex.typeIntoElement("X", pid: 42, mapping: nil, focusSet: true,
                matchesFocus: { true }, axInsert: { ex.axType("X", field: field, planned: []) },
                clickCenter: { Issue.record("unexpected click"); return .staleTarget })
            #expect(out.error == "input_unverified" && input.writes == [kAXSelectedTextAttribute])
            #expect(ex.postedCount == 0)
        }
    }

    @Test func focusMustStillMatchAfterQueryingTheSupportedAttributes() {
        for change in ["select", "replace", "after"] {
            let ex = executor(), input = Field(), before = input.range
            var field = input.field()
            field.isSettable = { _ in
                if change == "select" || change == "replace" && input.range != before { input.focused = false }
                return true
            }
            field.setRange = { range in
                input.range = range
                if change == "after" { input.focused = false }
                return true
            }
            let selected = ex.selectAll(field: field, pid: 42, planned: []) { _ in input.focused }
            if change == "replace" {
                #expect(selected.ok)
                #expect(ex.execute(.type(text: "草稿"), mapping: nil).error == "stale_target")
            } else {
                #expect(!selected.ok)
                if change == "select" { #expect(input.range == before) }
            }
            #expect(input.writes.isEmpty && ex.selectedAll == nil && ex.postedCount == 0)
        }
    }

    @Test func aLateCaretMoveOrEditCannotChangeTheDestinationOfAXText() {
        for change in ["caret", "draft", "focus"] {
            for attr in [kAXValueAttribute, kAXSelectedTextAttribute] {
                let ex = executor(), input = Field()
                var field = input.field()
                field.isSettable = { name in
                    if change == "caret" { input.range = NSRange(location: 1, length: 0) }
                    if change == "draft" { input.value = "海风" }
                    if change == "focus" { input.focused = false }
                    return name == attr
                }
                let result = ex.axType("新月", field: field, planned: []) { input.focused }
                #expect(result?.error == "stale_target" && input.writes.isEmpty && ex.postedCount == 0)
            }
        }
    }

    @Test func aValueWriteRechecksTheDraftAfterQueryingTheSupportedAttributes() {
        let ex = executor(), input = Field()
        var field = input.field()
        field.isSettable = { attr in
            input.value = "新内容"
            return attr == kAXValueAttribute
        }
        #expect(ex.axType("X", field: field, planned: [])?.error == "stale_target")
        #expect(input.writes.isEmpty && input.value == "新内容")
    }
}
