import Testing
@testable import LetItCookCore

@Suite struct ParserTests {
    func cmd(_ s: String, w: Int? = nil, h: Int? = nil) -> Command? { CommandParser.parse(s, width: w, height: h)?.command }
    func rejected(_ s: String, w: Int? = nil, h: Int? = nil) -> String? {
        if case .rejected(let r)? = CommandParser.parse(s, width: w, height: h)?.result { return r }
        return nil
    }

    @Test func onlyHorizontalSpacesSeparateKeys() {
        for space in [" ", "\t", "\u{A0}", "\u{2009}", "\u{3000}"] {
            #expect(Keys.parseCombo("CMD\(space)+\(space)+\(space)") == ["cmd", "+"])
            #expect(Keys.parseCombo("⇧+\(space)’") == ["shift", "'"])
        }
        for space in ["\u{200b}", "\r", "\n", "\u{85}", "\u{2028}", "\u{1f}"] {
            #expect(Keys.parseCombo("cmd+\(space)q") == nil)
            #expect(Keys.parseCombo("cmd+\(space)+") == nil)
        }
        for s in ["cmd+ q\u{200b}", "\u{200b}cmd+c", "cmd++c", "cmd+ + +", "cmd+ ", "c m d+q", "cmd+\u{301}q"] {
            #expect(Keys.parseCombo(s) == nil)
            #expect(cmd("press \(s)") == nil)
        }
        #expect(cmd(" press cmd+q\u{200b} ") == nil)
    }

    @Test func bracketedMouseOptions() {
        for (line, canonical) in [
            ("click 3 5 [left]", "click 3 5 left"),
            ("click 3,5 [Right][x2]", "click 3 5 right x2"),
            ("click(3, 5, [ middle ])", "click 3 5 middle"),
            ("click 3 5 [X3] left", "click 3 5 left x3"),
            ("click 3 5 right [x1]", "click 3 5 right"),
            ("right click 3 5 [x2]", "click 3 5 right x2"),
            ("right_click 3 5 [right]", "click 3 5 right"),
            ("rightclick 3 5 [right][x2]", "click 3 5 right x2"),
            ("hold mouse [ left ]", "hold mouse left"),
            ("release mouse [Middle]", "release mouse middle"),
        ] {
            #expect(cmd(line) == cmd(canonical), "\(line)")
            #expect(cmd(line) != nil)
        }
        for line in [
            "click 3 5 [left|right]", "click 3 5 [xN]", "click 3 5 [x0]",
            "click 3 5 [x4]", "click 3 5 [x02]", "click 3 5 [x٢]",
            "click 3 5 [left][left]", "click 3 5 [x1][x3]", "click 3 5 [left] right",
            "click 3 5 left [right]", "right_click 3 5 [middle]", "right click 3 5 [left]",
            "rightclick 3 5 right", "click 3 5 [left]over", "click 3 5 [left]x2",
            "click 3 5 [[left]]", "click 3 5 [x2] press return", "click 3 5 \"[left]\"",
            "click #1 [left]", "hold [left]", "release [right]",
            "hold mouse [left][right]", "release mouse [x2]", "hold mouse [left]over",
            "double 3 5 [x2]", "move 3 5 [right]",
        ] {
            #expect(rejected(line) != nil, "\(line)")
        }
        #expect(rejected("click 300 5 [right]", w: 300, h: 100) != nil)
        #expect(cmd(#"type "[right][x2]""#) == .type(text: "[right][x2]"))
        #expect(cmd("hold [") == .hold(key: "["))
    }

    @Test func everyArgumentMustBelongToOneCommand() {
        for line in ["move 2 3", "double 4 5", "drag 1 2 3 4", "scroll 4 5 0 42", "copy 1 2 8 8", "inspect 3 4 1 1",
                     "wait 150", "hold shift", "release all", "hold mouse right", "release mouse"] {
            #expect(cmd(line) != nil)
            for suffix in [" press return", ",5", "\tclick 1 2"] {
                #expect(rejected(line + suffix) != nil, "\(line)\(suffix)")
            }
        }
        for line in ["click 2 3 x2 x1", "click 2 3 left right", "rightclick 2 3 left", "release mouse sideways"] {
            #expect(rejected(line) != nil, "\(line)")
        }
        #expect(cmd("click 2 3 x2 middle") == .click(x: 2, y: 3, button: .middle, count: 2))
    }

    @Test func compoundMouseVerbsRequireCoordinates() {
        #expect(cmd("right clicK 1 2") == nil)
        #expect(cmd("click 1\u{a0}2") == .click(x: 1, y: 2, button: .left, count: 1))
        #expect(cmd("scroll 1\u{3000}2 0 -３") == .scroll(x: 1, y: 2, dx: 0, dy: -3))
        #expect(cmd("point 3\u{a0}4") == .pointAt(x: 3, y: 4, label: ""))
        for prefix in ["double click", "Double-click", "DOUBLE   CLICK", "right click", "Right-click"] {
            let canonical = prefix.lowercased().hasPrefix("double") ? "double" : "rightclick"
            #expect(cmd(prefix + " 13, 27") == cmd(canonical + " 13 27"))
            #expect(rejected(prefix + " #1") != nil)
            #expect(CommandParser.parse(prefix + " the menu") == nil)
            #expect(rejected(prefix + " 13 27 press tab") != nil)
        }
    }

    @Test func pressRequiresTheEntireChord() {
        for line in ["press a b", "press cmd t", "press cmd+e nd", "press cmd +", "press q, return"] {
            #expect(rejected(line) != nil, "\(line)")
        }
        #expect(cmd("press cmd + +") == .press(keys: ["cmd", "+"]))
        for name in ["plus", "backtick", "comma"] {
            #expect(cmd("press " + name) == .press(keys: [Keys.aliases[name]!]))
        }
    }

    @Test func numericBounds() {
        #expect(rejected("wait " + String(repeating: "9", count: 500)) != nil)
        #expect(rejected("scroll 0 0 0 2147483648") != nil)
        #expect(rejected("click 3 5 x02") != nil)
        #expect(rejected("task activate 1234567890123456789") != nil)
        #expect(cmd("move 2.5 3.5") == .move(x: 2, y: 4))
        #expect(cmd("move ３２ ١.٥") == .move(x: 32, y: 2))
        #expect(cmd("type #７ \"３２\"") == .typeElement(n: 7, text: "３２"))
        for glyph in ["²", "Ⅲ", "㉑", "①", "2️⃣"] {
            #expect(cmd("wait \(glyph)") == nil)
            #expect(cmd("click 1 2 x\(glyph)") == nil)
            #expect(cmd("point #\(glyph)") == nil)
            #expect(cmd("box 1 1 \(glyph) 5") == nil)
        }
        #expect(cmd("type中文") == nil)
    }

    @Test func quotedTextClosesBeforeItCanAct() {
        for prefix in ["type", "open", "task add", "done", "say", "type #7", "point 1 2", "point #7"] {
            for tail in ["\"未完", "'it's", "\"end\\\"", "\"end\" after"] {
                #expect(rejected(prefix + " " + tail) != nil, "\(prefix) \(tail)")
            }
        }
        #expect(cmd(#"type "a\\b\"c\\""#) == .type(text: "a\\b\"c\\"))
        #expect(cmd("say 'it's fine'") == .say(text: "it's fine"))
        #expect(cmd("type \"one\ntwo\"") == nil)
    }

    @Test func syntaxAndLimitsFollowUnicodeScalars() {
        #expect(cmd("type(\u{301}字)") == .type(text: "\u{301}字"))
        #expect(cmd("type “O’Reilly”") == .type(text: "O’Reilly"))
        #expect(cmd("type ‘I’m here’") == .type(text: "I’m here"))
        #expect(cmd("type #7 \"他说“好”\"") == .typeElement(n: 7, text: "他说“好”"))
        #expect(cmd("press ’") == .press(keys: ["'"]))
        #expect(cmd("type \"\u{301}字\"") == .type(text: "\u{301}字"))
        #expect(cmd("task add \u{301}字") == .taskAdd(text: "\u{301}字"))
        #expect(cmd("type #7 \"a\\n\u{301}b\"") == .typeElement(n: 7, text: "a\n\u{301}b"))
        let pair = "e\u{301}"
        for (verb, limit) in [("type", 2000), ("type #3", 2000), ("open", 200), ("point #2", 120)] {
            let text = String(repeating: pair, count: limit / 2)
            #expect(cmd(verb + " \"" + text + "\"") != nil)
            #expect(rejected(verb + " \"" + text + "\u{301}\"") != nil)
        }
    }

    @Test func basicVerbs() {
        #expect(cmd("move 10 20") == .move(x: 10, y: 20))
        #expect(cmd("click 10 20") == .click(x: 10, y: 20, button: .left, count: 1))
        #expect(cmd("click 10 20 right x2") == .click(x: 10, y: 20, button: .right, count: 2))
        #expect(cmd("double 5 6") == .double(x: 5, y: 6))
        #expect(cmd("drag 1 2 3 4") == .drag(x1: 1, y1: 2, x2: 3, y2: 4))
        #expect(cmd("scroll 100 200 0 -120") == .scroll(x: 100, y: 200, dx: 0, dy: -120))
        #expect(cmd(#"type "Jev""#) == .type(text: "Jev"))
        #expect(cmd("press cmd+shift+t") == .press(keys: ["cmd", "shift", "t"]))
        #expect(cmd("press Enter") == .press(keys: ["return"]))
        // Menu routes the planner prompt teaches: Help-menu search, settings.
        #expect(cmd("press cmd+shift+/") == .press(keys: ["cmd", "shift", "/"]))
        #expect(cmd("press cmd+,") == .press(keys: ["cmd", ","]))
        #expect(cmd("hold shift") == .hold(key: "shift"))
        #expect(cmd("release all") == .release(key: "all"))
        #expect(cmd("hold mouse right") == .holdMouse(button: .right))
        #expect(cmd("release mouse") == .releaseMouse)
        #expect(cmd("wait 250") == .wait(ms: 250))
        #expect(cmd("inspect 1 2 30 40") == .inspect(x: 1, y: 2, w: 30, h: 40))
        #expect(cmd(#"say "on it""#) == .say(text: "on it"))
        #expect(cmd(#"done "searched""#) == .done(text: "searched"))
        #expect(cmd(#"task add "buy milk""#) == .taskAdd(text: "buy milk"))
        #expect(cmd("task activate 3") == .taskActivate(id: 3))
        #expect(cmd("task done 2") == .taskDone(id: 2))
        #expect(cmd(#"note "remember this""#) == .note(text: "remember this"))
    }

    @Test func lenientForms() {
        #expect(cmd("- click 10, 20") == .click(x: 10, y: 20, button: .left, count: 1))
        #expect(cmd("1. click 10 20") == .click(x: 10, y: 20, button: .left, count: 1))
        #expect(cmd("`click 10 20`") == .click(x: 10, y: 20, button: .left, count: 1))
        #expect(cmd("click(10, 20)") == .click(x: 10, y: 20, button: .left, count: 1))
        #expect(cmd("type “smart quotes”") == .type(text: "smart quotes"))
        #expect(cmd("doubleclick 3 4") == .double(x: 3, y: 4))
        #expect(cmd("rightclick 3 4") == .click(x: 3, y: 4, button: .right, count: 1))
        #expect(cmd("hotkey cmd+c") == .press(keys: ["cmd", "c"]))
        #expect(cmd("click 10.6 20.4") == .click(x: 11, y: 20, button: .left, count: 1))
        #expect(cmd(#"type "a\nb""#) == .type(text: "a\nb"))
        #expect(cmd("press cmd++") == .press(keys: ["cmd", "+"]))
    }

    @Test func proseIsIgnored() {
        #expect(CommandParser.parse("I will click the search field now") == nil)
        #expect(CommandParser.parse("Type the query into the box") == nil)
        #expect(CommandParser.parse("Move the mouse to the button") == nil)
        #expect(CommandParser.parse("# comment") == nil)
        #expect(CommandParser.parse("   ") == nil)
        #expect(CommandParser.parse("click1 2") == nil)
    }

    @Test func rejections() {
        #expect(rejected("click 2000 10", w: 1280, h: 800) == "point 2000,10 outside screenshot")
        #expect(rejected("click 10 20 x5") == "click count must be 1-3")
        #expect(rejected("click 10 20 sideways") == "unknown click option 'sideways'")
        #expect(rejected("wait 99999") == "wait must be 0-10000 ms")
        #expect(rejected("press cmd+banana") != nil)
        #expect(rejected("drag 1 2 3") == "drag needs X1 Y1 X2 Y2")
        #expect(rejected("inspect 1 2 0 5") == "inspect needs positive W H")
        #expect(rejected("task activate x") == "task activate needs a numeric ID")
        #expect(rejected(#"type """#) == "type needs text")
    }

    @Test func streamingLineParser() {
        var p = LineParser(width: 1280, height: 800)
        var got: [Command] = []
        for chunk in ["Sure.\n```\ncli", "ck 10 20\ntype \"J", "ev\"\n``", "`\npress ret", "urn"] {
            got += p.feed(chunk).compactMap(\.command)
        }
        #expect(got == [.click(x: 10, y: 20, button: .left, count: 1), .type(text: "Jev")])
        got += p.flush().compactMap(\.command)
        #expect(got.last == .press(keys: ["return"]))
        #expect(p.prose == ["Sure."])
        #expect(p.count == 3)
    }

    @Test func everySplitOfCRLFYieldsTheSameLines() {
        let text = "Okay.\r\nsay \"你好 🍳\"\r\nmove 8 9\nwait nope\r\npress tab"
        for index in text.unicodeScalars.indices {
            var parser = LineParser()
            let first = parser.feed(String(text.unicodeScalars[..<index]))
            let rows = first + parser.feed(String(text.unicodeScalars[index...]))
            #expect(rows.map(\.index) == [0, 1, 2])
            #expect(rows.map(\.command) == [.say(text: "你好 🍳"), .move(x: 8, y: 9), nil])
            #expect(parser.prose == ["Okay."] && parser.buffer == "press tab")
            #expect(parser.flush().map(\.command) == [.press(keys: ["tab"])])
            #expect(parser.flush().isEmpty)
        }
    }

    @Test func keys() {
        #expect(Keys.normalize("Ctrl") == "control")
        #expect(Keys.normalize("⌘") == "cmd")
        #expect(Keys.parseCombo("rightctrl+rightalt+rightwin+t") == ["rightcontrol", "rightoption", "rightcmd", "t"])
        #expect(Keys.normalize("nope") == nil)
        #expect(Keys.parseCombo("+") == nil)
        #expect(Keys.parseCombo("plus") == ["+"])
        #expect(Keys.parseCombo("cmd++") == ["cmd", "+"])
        #expect(Keys.parseCombo("cmd+plus") == ["cmd", "+"])
        #expect(Keys.flags(for: ["cmd", "shift"]) == 0x0012_0000)
        #expect(Keys.codes["return"] == 36)
    }
}
