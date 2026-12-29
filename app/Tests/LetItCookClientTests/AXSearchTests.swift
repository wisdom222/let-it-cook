import AppKit
import ApplicationServices
import Foundation
import Testing
@testable import LetItCookClient
@testable import LetItCookCore

@Suite struct AXSearchTests {
    private let map = Mapping(shotW: 100, shotH: 100, display: DisplayGeometry(id: 1, x: -100, y: 0, widthPt: 100, heightPt: 100, scale: 1))

    func layout(_ role: String, _ subrole: String? = nil, x: Double = -40) -> AXNode.Attributes {
        var p = CGPoint(x: x, y: 20), s = CGSize(width: 64, height: 10)
        var attrs: AXNode.Attributes = [kAXRoleAttribute: role as NSString, kAXEnabledAttribute: false as NSNumber,
                                      kAXPositionAttribute: AXValueCreate(.cgPoint, &p)!, kAXSizeAttribute: AXValueCreate(.cgSize, &s)!]
        attrs[kAXSubroleAttribute] = subrole as NSString?
        return attrs
    }

    @Test func aSuccessfulAXBatchCanStillContainErrors() {
        let names = [kAXRoleAttribute, kAXSubroleAttribute]
        let role = "AXTextField" as NSString
        #expect(AXNode.checked(names, [role]) == nil)
        #expect(AXNode.checked(names, [role, NSNull()])?.count == 1)
        for var error in [AXError.noValue, .attributeUnsupported, .cannotComplete, .invalidUIElement, .apiDisabled, .failure] {
            let result = AXNode.checked(names, [role, AXValueCreate(.axError, &error)!])
            if error == .noValue || error == .attributeUnsupported {
                #expect(result?.count == 1 && result?[kAXRoleAttribute] as? String == "AXTextField")
            } else { #expect(result == nil) }
        }
    }

    @Test func secureAndUnknownRolesNeverRequestNamesValuesOrChildren() {
        for (info, failed) in [(layout("AXSecureTextField"), false), (layout("AXTextField", "AXSecureTextField"), false),
                               (layout(""), true), ([kAXRoleAttribute: "AXTextField" as NSString, kAXSubroleAttribute: 2 as NSNumber], true)] {
            var calls = [[String]](), incomplete = false
            let result = ElementReader.Control({ keys in calls.append(keys); return info }, mapping: map, incomplete: { incomplete = true })
            #expect(result == nil && incomplete == failed)
            #expect(calls == [ElementReader.Control.layout])
            #expect(Set(calls[0]).isDisjoint(with: [kAXChildrenAttribute, kAXValueAttribute, kAXTitleAttribute]))
        }
    }

    @Test func anInvalidEnabledFlagCannotAdvertiseAControl() {
        for role in ["AXTextField", "AXButton"] {
            var fields = layout(role)
            fields[kAXEnabledAttribute] = NSNumber(value: 1)
            var incomplete = false
            let result = ElementReader.Control({ _ in fields }, mapping: map, incomplete: { incomplete = true })
            #expect(result == nil && incomplete)
        }
    }

    @Test func aRoleChangeOrAnIncompleteReadCannotExposeTheOtherControl() {
        let ordinary = layout("AXTextField")
        for next: AXNode.Attributes? in [nil, layout("AXTextField", "AXSecureTextField"), layout("AXButton")] {
            var incomplete = false
            let result = ElementReader.Control({ $0 == ElementReader.Control.layout ? ordinary : next },
                                               mapping: map, incomplete: { incomplete = true })
            #expect(result == nil && incomplete)
        }
    }

    @Test(arguments: ["AXTextField", "AXTextArea", "AXStaticText", "AXGroup", "AXButton"])
    func protectedContentCannotBecomeAPublicRowOrWritablePassword(_ role: String) {
        let ordinary = layout(role)
        for value in [kCFBooleanTrue!, "unknown" as NSString, NSNumber(value: 0)] as [AnyObject] {
            var secret = ordinary
            secret["AXProtectedContent"] = value
            #expect(AXNode.kind(secret) == nil)
            for late in [true, false] {
                var calls = [[String]]()
                let control = ElementReader.Control({ keys in
                    calls.append(keys)
                    return late && calls.count == 1 ? ordinary : secret
                }, mapping: map)
                #expect(control == nil && calls.count == (late ? 2 : 1))
                #expect(calls.allSatisfy { $0.contains("AXProtectedContent") })
            }
        }
        var readable = ordinary
        readable["AXProtectedContent"] = kCFBooleanFalse!
        #expect(AXNode.kind(readable)?.role == role)
    }

    @Test func onlyGenuinePasswordRolesCanBeApprovedEvenWhenOthersAreMasked() {
        var fields = layout("AXTextField")
        #expect(AXNode.maskSubrole(fields) == "")
        fields[kAXSubroleAttribute] = 4 as NSNumber
        #expect(AXNode.maskSubrole(fields) == nil)
        fields[kAXSubroleAttribute] = "AXSearchField" as NSString
        fields["AXProtectedContent"] = kCFBooleanFalse!
        #expect(AXNode.maskSubrole(fields) == "AXSearchField")
        fields["AXProtectedContent"] = NSNumber(value: 0)
        #expect(AXNode.maskSubrole(fields) == nil)
        fields["AXProtectedContent"] = kCFBooleanTrue!
        #expect(AXNode.maskSubrole(fields) == "AXSecureTextField" && AXNode.kind(fields) == nil)
        fields[kAXSubroleAttribute] = "AXSecureTextField" as NSString
        #expect(AXNode.kind(fields)?.subrole == "AXSecureTextField")
        for role in ["AXButton", "AXGroup", "AXSheet", "AXWebArea"] {
            #expect(AXNode.kind(layout(role, "AXSecureTextField")) == nil)
        }
        fields["AXProtectedContent"] = "malformed" as NSString
        #expect(AXNode.kind(fields) == nil && AXNode.maskSubrole(fields) == nil)
    }

    @Test func readbackChecksPrivacyBeforeRequestingTextAndAgainWithTheValue() {
        var plain = layout("AXTextArea")
        plain[kAXValueAttribute] = String(repeating: "好", count: 220) as NSString
        plain[kAXTitleAttribute] = "Notes" as NSString
        plain[kAXIdentifierAttribute] = "field" as NSString
        var hidden = plain
        hidden["AXProtectedContent"] = kCFBooleanTrue!
        for blocked: AXNode.Attributes? in [nil, hidden, layout("AXSecureTextField"), layout("AXTextField", "AXSecureTextField")] {
            for late in [true, false] {
                var calls = [[String]]()
                let summary = AXNode.summary { keys in
                    calls.append(keys)
                    return late && calls.count == 1 ? plain : blocked
                }
                #expect(summary.isEmpty && calls.count == (late ? 2 : 1))
                #expect(calls.first == AXNode.roleKeys && calls.allSatisfy { $0.contains("AXProtectedContent") })
            }
        }
        #expect(AXNode.summary { $0 == AXNode.roleKeys ? layout("AXButton") : plain }.isEmpty)
        #expect(AXNode.summary { _ in plain } == ["role": "AXTextArea", "value": String(repeating: "好", count: 200),
                                                   "title": "Notes", "id": "field"])
    }

    @Test func elementAcknowledgementReusesOnlyTheCheckedLabels() throws {
        var reads = [[String]]()
        let field = try #require(ElementReader.Control({ keys in
            reads.append(keys)
            var values = layout("AXTextField")
            values[kAXTitleAttribute] = "Search" as NSString
            values[kAXIdentifierAttribute] = "box" as NSString
            values[kAXValueAttribute] = "private draft" as NSString
            return values
        }))
        #expect(field.observedLabels == ["role": "AXTextField", "title": "Search", "id": "box"])
        #expect(reads == [ElementReader.Control.layout, ElementReader.Control.names])
        #expect(!reads.joined().contains(kAXValueAttribute))
    }

    @Test func aSelectionCanChangeWithoutTheControlMoving() throws {
        for role in ["AXCheckBox", "AXRadioButton"] {
            func snapshot(_ value: Int?, listed: Bool) throws -> ElementSnapshot {
                var calls = [[String]]()
                let control = try #require(ElementReader.Control({ keys in
                    calls.append(keys)
                    var fields = layout(role, x: -80)
                    fields[kAXTitleAttribute] = "Show hints" as NSString
                    if keys.contains(kAXValueAttribute) { fields[kAXValueAttribute] = value as NSNumber? }
                    return fields
                }, mapping: listed ? map : nil))
                #expect(calls.count == 2 && calls[1].contains(kAXValueAttribute))
                #expect(control.observedLabels == ["role": role, "title": "Show hints"])
                return control.snapshot(try #require(control.frame), pid: 42)
            }
            let states: [Int?] = [0, 1, -1, nil]
            for before in states {
                let listed = try snapshot(before, listed: true)
                for after in states {
                    let fresh = try snapshot(after, listed: false)
                    #expect((ElementCheck.changed(listed, fresh) == nil) == (before == after))
                }
            }
        }
    }

    @Test func offscreenChoicesAndRecheckedTextFieldsNeverRequestValues() {
        for role in ["AXCheckBox", "AXRadioButton", "AXTextField", "AXButton"] {
            var requests = [String]()
            _ = ElementReader.Control({ keys in
                requests += keys
                return layout(role, x: 20)
            }, mapping: role == "AXCheckBox" || role == "AXRadioButton" ? map : nil)
            #expect(!requests.contains(kAXValueAttribute))
        }
    }

    @Test func anOffscreenGroupStillLetsUsReachVisibleChildrenWithoutReadingItsValue() throws {
        let info = layout("AXGroup", x: 50), child = AXNode.application(pid: ProcessInfo.processInfo.processIdentifier)
        var requested = [String]()
        let group = try #require(ElementReader.Control({ keys in
            requested = keys
            var fields = info
            if keys.contains(kAXChildrenAttribute) { fields[kAXChildrenAttribute] = [child.element] as NSArray }
            return fields
        }, mapping: map))
        #expect(group.box == nil && group.children.count == 1)
        #expect(!requested.contains(kAXValueAttribute) && !requested.contains(kAXHelpAttribute))
    }

    @Test func hiddenControlsDisqualifyMatchingButtonsAndCheckboxesWithoutPublishingTheirNames() throws {
        let snap = ElementSnapshot(role: "AXButton", name: "", frame: [0, 0, 10, 10], enabled: true, pid: 42)
        let names = ["Save Draft", "Save", "儲存", "Preview", "Show hints"]
        var rows = names.enumerated().map { i, name in
            ElementEntry(info: AXElementInfo(role: i == 4 ? "AXCheckBox" : "AXButton",
                                             title: i == 4 ? "Hints" : (i < 2 ? name : nil), label: i < 2 ? nil : name,
                                             x: i * 10, y: 0, w: 10, h: 10), actionable: true, snapshot: snap, ref: i)
        }
        let before = rows
        var hidden = ElementReader.HiddenNames()
        hidden.add("  SA\u{200b}VE   draft ")
        hidden.add("儲存")
        hidden.add("Show-hints")
        hidden.add("Offscreen only")
        hidden.mark(&rows)
        #expect(rows.map { $0.info.inexact } == [true, nil, true, nil, true])
        #expect(!ElementOrdering.sameTable(before, rows))
        let wire = try JSONEncoder().encode(rows.map(\.info))
        #expect(!String(decoding: wire, as: UTF8.self).contains("Offscreen only"))
    }

    @Test func aCappedTableCanProveOneButtonOnlyAfterACompleteWalk() throws {
        let snap = ElementSnapshot(role: "AXButton", name: "Save", frame: [0, 0, 10, 10], enabled: true, pid: 42)
        func row(_ name: String, role: String = "AXStaticText", index: Int = 1) -> ElementEntry<Int> {
            let info = AXElementInfo(role: role, title: name, x: 0, y: index * 10, w: 10, h: 10)
            return ElementEntry(info: info, actionable: role == "AXButton", snapshot: snap, ref: index, window: 1)
        }
        let visible = [row("Save", role: "AXButton", index: 0)] + (1..<150).map { row("Label", index: $0) }
        let tail = row("Unpublished label", index: 150)
        func read(_ other: ElementEntry<Int>, incomplete: Bool = false) -> [ElementEntry<Int>] {
            let (rows, cut) = ElementReader.numbered(visible + [other], limit: 150, incomplete: incomplete)
            #expect(cut && rows.count == 150)
            return rows
        }
        let good = read(tail)
        #expect(good.first?.info.unique_button == true)
        let other = ElementReader.numbered(visible + [tail], limit: 150, incomplete: false, verifyButtons: false)
        #expect(other.1 && other.0.first?.info.unique_button == nil)
        #expect(!String(decoding: try JSONEncoder().encode(good.map(\.info)), as: UTF8.self).contains("Unpublished"))
        var store = ElementTableStore<Int>()
        let id = store.add(good, truncated: true)
        #expect(store.lookup(table: id, n: 1, axOnly: true)?.ref == 0)
        for field in [\AXElementInfo.title, \.label, \.placeholder, \.id, \.help, \.value, \.ancestor, \.dialog, \.layer] {
            var collision = tail
            collision.info[keyPath: field] = "SA\u{200B}VE"
            let bad = read(collision)
            #expect(bad.first?.info.unique_button == nil)
            #expect(store.matching(bad, truncated: true, sameRef: ==) == nil)
        }
        #expect(store.matching(good, truncated: true, sameRef: ==) == id)
        var replaced = good
        replaced[0].window = 2
        #expect(store.matching(replaced, truncated: true, sameRef: ==) == nil)
        var disabled = good
        disabled[0].snapshot.enabled = false
        let blocked = store.add(disabled, truncated: true)
        #expect(store.lookup(table: blocked, n: 1, axOnly: true) == nil)
        for spelling in ["　ＳＡＶＥ　", "ＳａＶｅ", "S\u{fe0f}ave", "Sa\u{00ad}ve"] {
            #expect(read(row(spelling)).first?.info.unique_button == nil)
        }
        #expect(ElementReader.HiddenNames.key("Ｓａｖｅ－Ｄｒａｆｔ") == "save draft")
        let missing = read(tail, incomplete: true)
        let next = store.add(missing, truncated: true)
        #expect(store.lookup(table: id, n: 1, axOnly: true) == nil)
        #expect(store.lookup(table: next, n: 1, axOnly: true) == nil)
    }

    @Test func aDirectButtonRechecksItsWindowInTheExistingNameRead() {
        let original = AXNode.application(pid: ProcessInfo.processInfo.processIdentifier)
        for other: AnyObject? in [original.element, AXUIElementCreateSystemWide(), nil, "wrong type" as NSString] {
            var reads = 0
            let control = ElementReader.Control({ keys in
                reads += 1
                var info = layout("AXButton")
                if keys.contains(kAXWindowAttribute) { info[kAXWindowAttribute] = other }
                return info
            }, window: original)
            #expect((control != nil) == (other === original.element))
            #expect(reads == 2)
        }
    }

    @Test func malformedAndNonfiniteBoundsDoNotProduceAFrame() {
        let info = layout("AXButton")
        #expect(AXNode.rect(info[kAXSizeAttribute], info[kAXPositionAttribute]) == nil)
        #expect(AXNode.rect(nil, info[kAXSizeAttribute]) == nil)
        #expect(AXNode.rect(layout("AXButton", x: .nan)[kAXPositionAttribute], info[kAXSizeAttribute]) == nil)
    }

    @Test func clippedBoundsAndShortenedValuesAreNotExactMatches() throws {
        let text = String(repeating: "好", count: 120)
        for (x, value, help, expected) in [
            (-64.0, text, "", false), (-63, text, "", true),
            (-80, text + "。", "", true), (-80, text, text + "。", true)
        ] {
            var info = layout("AXStaticText", x: x)
            info[kAXValueAttribute] = value as NSString
            info[kAXHelpAttribute] = help as NSString
            let item = try #require(ElementReader.Control({ _ in info }, mapping: map))
            #expect(item.box != nil && item.value == text)
            #expect(item.inexact == expected)
        }
    }

    @Test func onlyTheVisibleTableRequestsAValueAndARecheckDoesNotWalkDescendants() throws {
        for x in [-40.0, 10] {
            let info = layout("AXTextField", "AXSearchField", x: x)
            for mapping in [map, nil] {
                var calls = [[String]]()
                let item = try #require(ElementReader.Control({ keys in
                    calls.append(keys)
                    var fields = info
                    if keys.contains(kAXIdentifierAttribute) { fields[kAXIdentifierAttribute] = "search" as NSString }
                    if keys.contains(kAXValueAttribute) { fields[kAXValueAttribute] = 42 as NSNumber }
                    return fields
                }, mapping: mapping))
                let listed = x < 0 && mapping != nil
                #expect(item.reportedRole == "AXSearchField" && !item.enabled)
                #expect(item.value == (listed ? "42" : "") && (item.box != nil) == listed)
                #expect(calls.count == 2 && !calls[1].contains(kAXChildrenAttribute))
                #expect(calls[1].contains(kAXValueAttribute) == listed)
                let snap = item.snapshot(try #require(item.frame), pid: 42)
                if mapping == nil || listed { #expect(snap.name == "\u{1F}\u{1F}\u{1F}search") }
            }
        }
    }

    @Test func liveQueriesKeepDisabledControlsInPlaceWithoutReadingDrafts() throws {
        for role in AXNode.textRoles.union(["AXButton"]) {
            for numbered in [true, false] {
                var keys = [String]()
                let item = try #require(ElementReader.Control({ requested in
                    keys += requested
                    var info = layout(role, x: -80)
                    info[kAXTitleAttribute] = "Search" as NSString
                    info[kAXValueAttribute] = "private draft" as NSString
                    return info
                }, mapping: map, readFieldValues: numbered))
                let row = try #require(item.info(ancestor: "", dialog: "", layer: "popover"))
                let include = numbered || role == "AXButton"
                #expect(keys.contains(kAXValueAttribute) == include)
                #expect(row.title == "Search" && row.enabled == false && row.layer == "popover")
                #expect(row.value == (include ? "private draft" : nil))
                let json = try JSONEncoder().encode(row)
                #expect(String(decoding: json, as: UTF8.self).contains("private draft") == include)
                #expect(row.x == 20 && row.y == 20)
            }
        }
    }

    @Test func liveFieldOrderDoesNotDependOnWhetherTheFieldHasText() throws {
        for role in AXNode.textRoles {
            let item = try #require(ElementReader.Control({ _ in layout(role) }, mapping: map, readFieldValues: false))
            #expect(item.info(ancestor: "", dialog: "", layer: nil) == nil)
            let row = try #require(item.info(ancestor: "", dialog: "", layer: nil, includeUnnamedFields: true))
            #expect(row.value == nil && row.enabled == false && row.inexact == true)
        }
    }

    @Test func sharingIndicatorRequiresTheNonmodalTitleBarPanel() {
        let window = CGRect(x: -840, y: 30, width: 420, height: 368)
        let panel = CGRect(x: -830, y: 34, width: 66, height: 20)
        let button = panel.insetBy(dx: -1, dy: -1)
        #expect(AXSearch.sharingIndicator(button, panel: panel, modal: false, over: window))
        #expect(!AXSearch.sharingIndicator(button, panel: panel, modal: true, over: window))
        #expect(!AXSearch.sharingIndicator(button, panel: panel, modal: nil, over: window))
        #expect(!AXSearch.sharingIndicator(button, panel: window, modal: false, over: window))
        #expect(!AXSearch.sharingIndicator(button, panel: panel, modal: false, over: window.offsetBy(dx: 0, dy: -60)))
    }

    @Test func targetSetButNotFoundReadsNoApp() {
        // Whatever app is frontmost, a missing target never falls back to it.
        let missing = "letitcook-no-such-app-\(UUID().uuidString)"
        #expect(AXSearch.app(target: missing) == nil)
        let m = Mapping(shotW: 1280, shotH: 831, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1512, heightPt: 982, scale: 2))
        let (name, els) = AXSearch.elements(of: AXSearch.app(target: missing), mapping: m)
        #expect(name == nil && els.isEmpty)
        #expect(AXSearch.windowRects(of: AXSearch.app(target: missing), mapping: m).isEmpty)
    }

    @Test func boundTargetThatExitedReadsNoApp() throws {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sleep")
        p.arguments = ["5"]
        try p.run()
        let id = try #require(ProcessIdentity.of(p.processIdentifier))
        // A command-line process is no NSRunningApplication, so nil is fine
        // here; it must never be some other process.
        let alive = AXSearch.app(target: "sleep", bound: id)
        #expect(alive == nil || alive?.processIdentifier == p.processIdentifier)
        p.terminate()
        p.waitUntilExit()
        #expect(AXSearch.app(target: "sleep", bound: id) == nil)  // never another process, never the frontmost app
    }

    @Test func boundTargetWinsOverName() throws {
        let me = ProcessInfo.processInfo.processIdentifier
        let id = try #require(ProcessIdentity.of(me))
        // The name points at Finder; only the bound instance (or nothing, as
        // the test runner is no GUI app) may be read, never Finder.
        let a = AXSearch.app(target: "Finder", bound: id)
        #expect(a == nil || a?.processIdentifier == me)
        #expect(a?.bundleIdentifier != "com.apple.finder")
    }

    @Test func stateReportsNoOtherFrontmostAppWhileATargetIsSet() {
        #expect(ClientSession.reportedFrontmost(name: "Mail", pid: 10, hasTarget: true, targetPID: 20) == nil)
        #expect(ClientSession.reportedFrontmost(name: "Mail", pid: 10, hasTarget: true, targetPID: nil) == nil)
        #expect(ClientSession.reportedFrontmost(name: "FixtureApp", pid: 20, hasTarget: true, targetPID: 20) == "FixtureApp")
        #expect(ClientSession.reportedFrontmost(name: "Mail", pid: 10, hasTarget: false, targetPID: nil) == "Mail")
    }

    /// Dev #353 review: in Background mode keys go to the app last acted on.
    /// The bundle id is sent only while that app is the one in front.
    @Test func theBundleIdIsSentOnlyWhileKeysGoToTheAppInFront() {
        let notes = "com.apple.Notes"
        #expect(ClientSession.reportedBundle(notes, frontPID: 10, keysPID: 10) == notes)
        #expect(ClientSession.reportedBundle(notes, frontPID: 10, keysPID: 20) == nil)  // keys go to a chat app behind
        #expect(ClientSession.reportedBundle(notes, frontPID: 10, keysPID: nil) == nil)
        #expect(ClientSession.reportedBundle(notes, frontPID: nil, keysPID: 10) == nil)
        #expect(ClientSession.reportedBundle(nil, frontPID: 10, keysPID: 10) == nil)
        #expect(ClientSession.reportedBundle(String(repeating: "a", count: 256), frontPID: 10, keysPID: 10) == nil)
        #expect(ClientSession.reportedBundle(String(repeating: "a", count: 255), frontPID: 10, keysPID: 10) != nil)
    }

    @Test func aSearchFieldIsReportedByItsSubroleNeverByItsLabel() {
        #expect(AXSearch.reportedRole(role: "AXTextField", subrole: "AXSearchField") == "AXSearchField")
        #expect(AXSearch.reportedRole(role: "AXTextField", subrole: "") == "AXTextField")
        #expect(AXSearch.reportedRole(role: "AXTextArea", subrole: "AXSearchField") == "AXTextArea")
        #expect(AXSearch.reportedRole(role: "AXButton", subrole: "AXSearchField") == "AXButton")
    }

    @Test func secureFieldsAreNeverListed() {
        #expect(AXSearch.isSecure(role: "AXTextField", subrole: "AXSecureTextField"))
        #expect(AXSearch.isSecure(role: "AXSecureTextField", subrole: ""))
        #expect(!AXSearch.isSecure(role: "AXTextField", subrole: ""))
    }
}
