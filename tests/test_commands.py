from letitcook.commands import Command, LineParser, Rejected, parse_all, parse_line, quote


def cmd(line, **kw):
    p = parse_line(line, **kw)
    assert isinstance(p, Command), p
    return p


def test_drafts_disappear_across_every_split_without_suppressing_literal_text():
    text = (
        '\ufeff <THINK>\r\npress return\r\n<analysis>\ntype "草稿"\n</analysis>\n'
        'done "wrong"</think> <think>second</think>click 500 500\r\n'
        'type "<think>keep me</think>"\n<thinking>\nclick 700 900\n</thinking>done "ok"'
    )
    for i in range(len(text) + 1):
        p = LineParser(width=100, height=50, space="norm1000")
        out = p.feed(text[:i]) + p.feed(text[i:]) + p.flush()
        assert [c.raw for c in out] == ["click 50 25 left", 'type "<think>keep me</think>"', 'done "ok"']
        assert [c.index for c in out] == [0, 1, 2] and not p.prose and not p.buffer
        assert p.flush() == []


def test_unclosed_draft_discards_all_remaining_lines_with_one_safe_reason():
    for tail in ["", "\n", "not done", "\nclick 100 200\n", "\n</analysis>\npress return"]:
        p = LineParser()
        assert p.feed("press left\n") == [cmd("press left")]
        assert p.feed(" <think>\nCANARY\n" + tail) == []
        (refusal,) = p.flush()
        assert isinstance(refusal, Rejected) and refusal.index == 1 and "draft" in refusal.reason
        assert "CANARY" not in str(refusal) and p.flush() == [] and not p.prose


def test_draft_blocks_can_repeat_inline_without_eating_the_final_line():
    assert parse_all("<think></think>" * 10_000 + "press left") == [cmd("press left")]
    assert parse_all('say "A <think> tag"\npress right')[-1].raw == "press right"
    assert parse_all('<think>\ntype "</think>"\npress return\n</think>\npress left') == [cmd("press left")]
    for prefix in ["\u3000", "1. ", "- ", "> ", "```"]:
        assert parse_all(prefix + "<think>\npress return\n</think>\npress left") == [cmd("press left")]
    assert parse_all("```\n<think>\n```text\npress return\n```\n</think>\npress left\n```") == [cmd("press left")]


def test_numeric_bounds():
    for prefix in ("wait ", "click 0 0 x", "task activate ", "scroll 0 0 0 "):
        assert isinstance(parse_line(prefix + "9" * 5000), Rejected)
    assert cmd("move 2.5 3.5").args == {"x": 2, "y": 4}
    assert cmd("move ３２ ١.٥").args == {"x": 32, "y": 2}
    assert cmd('type #７ "３２"', elements={7: {}}).args["text"] == "３２"
    assert isinstance(parse_line("wait ²"), Rejected)
    assert parse_line("type中文") is None


def test_cut_off_quoted_text_is_rejected():
    for line in ('type "rm -rf ~/Doc', 'say "half', "type 'x", 'type "', 'done "all good', 'task add "x'):
        p = parse_line(line)
        assert isinstance(p, Rejected) and "unterminated" in p.reason, line
    assert cmd(r'type "say \"hi\""').args == {"text": 'say "hi"'}
    assert cmd("say 'it's fine'").args == {"text": "it's fine"}
    assert cmd("say don't stop").args == {"text": "don't stop"}


def test_a_closing_quote_cannot_be_an_escape_or_an_internal_apostrophe():
    for verb in ("type", "open", "task add", "done", "say", "type #7", "point 1 2", "point #7"):
        for tail in ('"未完', "'it's", r'"end\"', '"end" after'):
            line = f"{verb} {tail}"
            assert isinstance(parse_line(line, elements={7: {}}), Rejected), line
    assert cmd(r'type "a\\b\"c\\"').args["text"] == 'a\\b"c\\'
    assert cmd("type(\u0301字)").args["text"] == "\u0301字"
    assert cmd('type #7 "a\\n\u0301b"', elements={7: {}}).args["text"] == "a\n\u0301b"


def test_stream_accepts_crlf_across_every_chunk_boundary():
    text = 'Okay.\r\nsay "你好 🍳"\r\nmove 8 9\nwait nope\r\npress tab'
    for i in range(len(text)):
        parser = LineParser()
        first, second, rejected = parser.feed(text[:i]) + parser.feed(text[i:])
        assert [first.index, second.index, rejected.index] == [0, 1, 2]
        assert first.args == {"text": "你好 🍳"} and second.args == {"x": 8, "y": 9}
        assert isinstance(rejected, Rejected) and parser.prose == ["Okay."]
        assert parser.buffer == "press tab" and parser.flush()[0].args == {"keys": ["tab"]}
        assert not parser.flush()


def test_smart_quotes_in_the_argument_are_literal():
    text = 'O’Reilly 说“好”，文件名是 "a\\b"。'
    for prefix in ("type", "type #7", "say", "task add", "point 2 3", "answer"):
        p = cmd(prefix + " " + quote(text), elements={7: {}})
        assert p.args.get("label", p.args.get("text")) == text
    assert cmd("type ‘I’m here’").args["text"] == "I’m here"
    assert cmd("type “O’Reilly”").args["text"] == "O’Reilly"
    assert cmd("press ’").args["keys"] == ["'"]
    assert isinstance(parse_line('answer "What’s your password?"'), Rejected)


def test_basic_verbs():
    assert cmd("move 10 20").args == {"x": 10, "y": 20}
    assert cmd("click 5 6").args == {"x": 5, "y": 6, "button": "left", "count": 1}
    assert cmd("click 5 6 right x2").args == {"x": 5, "y": 6, "button": "right", "count": 2}
    assert cmd("double 1 2").verb == "double"
    assert cmd("drag 1 2 3 4").args == {"x1": 1, "y1": 2, "x2": 3, "y2": 4}
    assert cmd("scroll 100 200 0 300").args == {"x": 100, "y": 200, "dx": 0, "dy": 300}
    assert cmd('type "hello world"').args == {"text": "hello world"}
    assert cmd("press cmd+shift+t").args == {"keys": ["cmd", "shift", "t"]}
    assert cmd("press Enter").args == {"keys": ["return"]}
    assert cmd("hold shift").args == {"key": "shift", "modifier": True}
    assert cmd("release shift").args["key"] == "shift"
    assert cmd("wait 250").args == {"ms": 250}
    assert cmd("inspect 1 2 30 40").args == {"x": 1, "y": 2, "w": 30, "h": 40}
    assert cmd('say "on it"').args == {"text": "on it"}
    assert cmd('done "searched"').args == {"text": "searched"}
    assert cmd('note "remember"').args == {"text": "remember"}
    assert cmd('task add "buy milk"').args == {"op": "add", "text": "buy milk"}
    assert cmd("task activate 3").args == {"op": "activate", "id": 3}
    assert cmd("task done 3").args == {"op": "done", "id": 3}


def test_lenient_forms():
    assert cmd("- click 10, 20").args["x"] == 10
    assert cmd("1. click(10, 20)").args["y"] == 20
    assert cmd("`press cmd+l`").args["keys"] == ["cmd", "l"]
    assert cmd("click 10.6 20.2").args == {"x": 11, "y": 20, "button": "left", "count": 1}
    assert cmd("type “smart quotes”").args["text"] == "smart quotes"
    assert cmd('type "line\\nbreak \\"q\\""').args["text"] == 'line\nbreak "q"'
    assert cmd("press cmd + l").args["keys"] == ["cmd", "l"]
    assert cmd("hotkey cmd+t").verb == "press"
    assert cmd("doubleclick 3 4").verb == "double"


def test_every_argument_must_belong_to_one_command():
    for line in [
        "move 2 3",
        "double 4 5",
        "drag 1 2 3 4",
        "scroll 4 5 0 42",
        "copy 1 2 8 8",
        "inspect 3 4 1 1",
        "wait 150",
        "hold shift",
        "release all",
        "hold mouse right",
        "release mouse",
    ]:
        assert cmd(line)
        for suffix in (" press return", ",5", "\tclick 1 2"):
            assert isinstance(parse_line(line + suffix), Rejected), line + suffix
    for line in ["click 2 3 x2 x1", "click 2 3 left right", "rightclick 2 3 left", "release mouse sideways"]:
        assert isinstance(parse_line(line), Rejected), line
    assert cmd("click 2 3 x2 middle").args == cmd("click 2 3 middle x2").args
    assert cmd('type "move 2 3 press return"').args["text"] == "move 2 3 press return"


def test_explicit_mouse_options_from_bracketed_examples():
    for line, canonical in [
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
    ]:
        result = cmd(line)
        assert result.raw == canonical
        assert result.args == cmd(canonical).args, line
    assert cmd("click 3 5 [left]").as_written == "click 3 5 [left]"
    assert cmd('point 3 5 "Align [left]"').args["label"] == "Align [left]"
    assert cmd('type "[right][x2]"').args["text"] == "[right][x2]"
    assert cmd("hold [").args["key"] == "["


def test_bracketed_mouse_options_do_not_change_other_arguments():
    for line in [
        "click 3 5 [left|right]",
        "click 3 5 [xN]",
        "click 3 5 [x0]",
        "click 3 5 [x4]",
        "click 3 5 [x02]",
        "click 3 5 [x٢]",
        "click 3 5 [left][left]",
        "click 3 5 [x1][x3]",
        "click 3 5 [left] right",
        "click 3 5 left [right]",
        "right_click 3 5 [middle]",
        "right click 3 5 [left]",
        "rightclick 3 5 right",
        "click 3 5 [left]over",
        "click 3 5 [left]x2",
        "click 3 5 [[left]]",
        "click 3 5 [x2] press return",
        'click 3 5 "[left]"',
        "click #1 [left]",
        "hold [left]",
        "release [right]",
        "hold mouse [left][right]",
        "release mouse [x2]",
        "hold mouse [left]over",
        "double 3 5 [x2]",
        "move 3 5 [right]",
    ]:
        assert isinstance(parse_line(line, elements={1: {}}), Rejected), line
    assert isinstance(parse_line("click 300 5 [right]", width=300, height=100), Rejected)


def test_bracketed_click_across_stream_splits_keeps_grid_and_source():
    line = "click 500 250 [right][x2]"
    text = line + "\npress return\n"
    for i in range(len(text)):
        parser = LineParser(width=640, height=480, space="norm1000")
        tap, key = parser.feed(text[:i]) + parser.feed(text[i:])
        assert (tap.raw, tap.as_written, key.raw) == ("click 320 120 right x2", line, "press return")


def test_compound_mouse_verbs_require_coordinates():
    assert parse_line("right clicK 1 2") is None
    assert cmd("click 1\u00a02").args == cmd("click 1 2").args
    assert cmd("scroll 1\u30002 0 -３").args == cmd("scroll 1 2 0 -3").args
    assert cmd("point 3\u00a04").args == cmd("point 3 4").args
    for prefix in ["double click", "Double-click", "DOUBLE   CLICK", "right click", "Right-click"]:
        canonical = "double" if prefix.lower().startswith("double") else "rightclick"
        parsed, expected = cmd(prefix + " 13, 27"), cmd(canonical + " 13 27")
        assert (parsed.verb, parsed.args) == (expected.verb, expected.args)
        assert isinstance(parse_line(prefix + " #1", elements={1: {}}), Rejected)
        assert parse_line(prefix + " the menu") is None
        assert isinstance(parse_line(prefix + " 13 27 press tab"), Rejected)


def test_press_requires_the_entire_chord():
    for line in ["press a b", "press cmd t", "press cmd+e nd", "press cmd +", "press q, return"]:
        assert isinstance(parse_line(line), Rejected), line
    assert cmd("press cmd + +").args["keys"] == ["cmd", "+"]
    assert cmd("press cmd+,").args["keys"] == ["cmd", ","]


def test_prose_is_ignored():
    assert parse_line("I will open the browser now.") is None
    assert parse_line("Move the mouse to the search box") is None
    assert parse_line("Type the query into the box") is None
    assert parse_line("") is None
    assert parse_line("# comment") is None


def test_rejections():
    assert isinstance(parse_line("click 10"), Rejected)
    assert isinstance(parse_line("press cmd+notakey"), Rejected)
    assert isinstance(parse_line("wait 999999"), Rejected)
    assert isinstance(parse_line("click 2000 10", width=1280, height=800), Rejected)
    assert isinstance(parse_line("click 1 2 sideways"), Rejected)
    assert isinstance(parse_line("task activate abc"), Rejected)
    assert isinstance(parse_line('type ""'), Rejected)


def test_incremental_parser_emits_only_complete_lines():
    p = LineParser(width=1280, height=800)
    assert p.feed("click 1") == []
    assert p.feed("0 20\npre") and p.buffer == "pre"
    out = p.feed('ss return\ntype "a')
    assert [c.verb for c in out] == ["press"]
    out = p.feed('b"\n')
    assert out[0].args["text"] == "ab"
    assert p.flush() == []


def test_code_fences_and_flush():
    text = '```\nclick 1 2\npress return\n```\ndone "ok"'
    out = parse_all(text)
    assert [c.verb for c in out] == ["click", "press", "done"]
    assert [c.index for c in out] == [0, 1, 2]
