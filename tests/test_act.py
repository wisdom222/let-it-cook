import asyncio

import pytest

from letitcook.act.events import HeldState, plan_events, release_all
from letitcook.act.executor import Executor
from letitcook.act.interrupt import ESC_KEYCODE, UserInputMonitor
from letitcook.act.keys import KEY_CODES, MODIFIER_FLAGS, parse_combo
from letitcook.act.mapping import Mapping
from letitcook.act.quartz import DryRunBackend
from letitcook.clock import SessionClock
from letitcook.commands import parse_line
from letitcook.safety.killswitch import KillSwitch
from letitcook.types import DisplayGeometry, Frame


RETINA = Mapping(shot_w=1280, shot_h=831, origin_x=0, origin_y=0, width_pt=1512, height_pt=982)


@pytest.mark.parametrize(
    "held, line",
    [
        ([], "press control+cmd+q+a"),
        (["rightcmd", "option"], "press escape"),
        (["shift", "cmd"], "hold q"),
        (["control"], 'type "q"'),
        (["rightcmd"], 'type "x"'),
    ],
)
def test_local_executor_refuses_session_controls_and_modified_text(held, line):
    backend = DryRunBackend()
    executor = Executor(backend, SessionClock(), live=True)
    for key in held:
        assert asyncio.run(executor.execute(parse_line("hold " + key), None)).injected
    backend.posted.clear()
    result = asyncio.run(executor.execute(parse_line(line), None))
    assert result.error and not result.injected and not result.events
    assert [(e.kind, e.key) for e in backend.posted] == [("key_up", key) for key in reversed(held)]
    assert not executor.held.keys


def test_failed_chord_releases_only_posted_keys():
    class Failing(DryRunBackend):
        def post(self, event):
            if event.key == "a":
                raise RuntimeError("unavailable")
            super().post(event)

    backend = Failing()
    executor = Executor(backend, SessionClock())
    with pytest.raises(RuntimeError):
        asyncio.run(executor.execute(parse_line("press cmd+a"), None))
    assert [(e.kind, e.key) for e in backend.posted] == [("key_down", "cmd"), ("key_up", "cmd")]
    assert not executor.held.keys


def recording_keyboard():
    from types import SimpleNamespace
    from letitcook.act.quartz import QuartzBackend

    backend = QuartzBackend.__new__(QuartzBackend)
    backend.source = None
    backend.down_strokes = {}
    backend.Q = SimpleNamespace(CGEventCreateKeyboardEvent=lambda source, code, down: (code, down))
    sent = []
    backend._post = lambda event, flags, **_: sent.append((event, flags))
    return backend, sent


def test_layout_key_up_uses_original_code():
    backend, sent = recording_keyboard()
    backend.character_stroke = lambda key, flags: (12, 0x20000)
    down, up = plan("press a")
    backend.post(down)
    backend.character_stroke = lambda key, flags: (0, 0)
    backend.post(up)
    assert sent == [((12, True), 0x20000), ((12, False), 0x20000)]


def test_mac_and_planner_agree_on_every_key_code_alias_and_modifier():
    import ast
    from pathlib import Path

    from letitcook.act.keys import ALIASES

    swift = (Path(__file__).parents[1] / "app/Sources/LetItCookCore/Keys.swift").read_text()

    def literal(name):
        # These three Swift dictionaries use quoted strings and integer literals.
        lines = swift.split(f"static let {name}:", 1)[1].split("= [", 1)[1].split("\n    ]", 1)[0]
        return ast.literal_eval("{" + "\n".join(line.split("//")[0] for line in lines.splitlines()) + "}")

    assert KEY_CODES == literal("codes")
    assert ALIASES == literal("aliases")
    assert MODIFIER_FLAGS == literal("modifierFlags")
    assert set(ALIASES.values()) <= KEY_CODES.keys()


def test_only_horizontal_spaces_separate_keys():
    for space in [" ", "\t", "\u00a0", "\u2009", "\u3000"]:
        assert parse_combo(f"CMD{space}+{space}+{space}") == ["cmd", "+"]
        assert parse_combo(f"⇧+{space}’") == ["shift", "'"]
    for space in ["\u200b", "\r", "\n", "\u0085", "\u2028", "\x1f"]:
        assert parse_combo(f"cmd+{space}q") is None
        assert parse_combo(f"cmd+{space}+") is None


def test_parse_combo_plus_and_safety():
    from letitcook.safety.gate import SafetyGate

    assert parse_combo("+") is None
    assert parse_combo("plus") == ["+"]
    assert parse_combo("cmd++") == ["cmd", "+"]
    assert parse_combo("cmd+plus") == ["cmd", "+"]
    gate = SafetyGate(decider=None)
    assert asyncio.run(gate.check(parse_line("press cmd++"))).action == "allow"
    assert asyncio.run(gate.check(parse_line("press cmd+plus"))).action == "allow"


def test_command_layer_selects_the_shortcut_key_before_posting():
    cmd = MODIFIER_FLAGS["cmd"]
    shift = MODIFIER_FLAGS["shift"]
    # A synthetic Dvorak-QWERTY Command layout. The normal comma becomes Q with Command.
    glyphs = {(34, 0): "c", (12, 0): ",", (8, cmd): "c", (43, cmd): ",", (12, cmd): "q"}
    backend, sent = recording_keyboard()
    backend._probe_char = lambda code, flags: glyphs.get((code, flags), "")
    for text in ["press c", "press cmd+c", "press rightcmd+shift+comma"]:
        for ev in plan(text):
            backend.post(ev)
    assert [(ev[0], flags) for ev, flags in sent if ev[1] and ev[0] < 51] == [(34, 0), (8, cmd), (43, cmd | shift)]
    assert not backend.down_strokes

    # A change during a hold cannot turn a repeat into a different key.
    down, up = plan("press c")
    backend.post(down)
    glyphs[8, 0] = "c"
    with pytest.raises(ValueError, match="changed"):
        backend.post(down)
    backend.post(up)
    assert sent[-2:] == [((34, True), 0), ((34, False), 0)]
    del glyphs[43, cmd]
    with pytest.raises(ValueError, match="unavailable key"):
        backend.post(plan("press cmd+comma")[1])

    glyphs.update(
        {(33, 0): "ú", (33, cmd): "ú", (33, MODIFIER_FLAGS["option"]): "[", (33, cmd | MODIFIER_FLAGS["option"]): "“"}
    )
    with pytest.raises(ValueError, match="unavailable key"):
        backend.character_stroke("[", cmd)


def test_layout_cannot_create_or_hide_a_system_chord():
    cmd, shift = MODIFIER_FLAGS["cmd"], MODIFIER_FLAGS["shift"]
    glyphs = {(20, cmd | shift): "3", (12, cmd | shift | MODIFIER_FLAGS["option"]): "q"}
    backend, sent = recording_keyboard()
    backend._probe_char = lambda code, flags: glyphs.get((code, flags), "")
    with pytest.raises(ValueError, match="system chord"):
        backend.post(plan("press control+cmd+q")[2])
    # A layout that needs Shift for "3" must not turn Command-3 into a screenshot.
    executor = Executor(backend, SessionClock(), live=True)
    result = asyncio.run(executor.execute(parse_line("press cmd+3"), None))
    assert result.error and not result.injected and not executor.held.keys and not backend.down_strokes
    assert sent == [((55, True), cmd), ((55, False), 0)]
    result = asyncio.run(executor.execute(parse_line("press cmd+shift+3"), None))
    assert result.injected and ((20, True), cmd | shift) in sent


def test_layout_shifted_and_option_punctuation():
    """Italian ISO layout stub: no real keyboard, nothing is posted."""
    shift = MODIFIER_FLAGS["shift"]
    option = MODIFIER_FLAGS["option"]
    iso_map = {
        (0, 0): "a",
        (6, 0): "z",
        (10, 0): "\\",
        (12, 0): "q",
        (24, 0): "ì",
        (29, 0): "0",
        (30, 0): "+",
        (33, 0): "è",
        (43, 0): ",",
        (50, 0): "<",
        (29, shift): "=",
        (43, shift): ";",
        (10, option): "`",
        (30, option): "]",
        (33, option): "[",
    }

    backend, sent = recording_keyboard()
    backend._probe_char = lambda code, flags: iso_map.get((code, flags & ~MODIFIER_FLAGS["cmd"]), "")

    assert backend.character_stroke("+") == (30, 0)
    assert backend.character_stroke("=") == (29, shift)
    assert backend.character_stroke("[") == (33, option)
    assert backend.character_stroke("`") == (10, option)
    with pytest.raises(ValueError, match="unavailable key"):
        backend.character_stroke("~")

    for ev in plan("press cmd+="):
        backend.post(ev)
    assert sent == [
        ((KEY_CODES["cmd"], True), MODIFIER_FLAGS["cmd"]),
        ((29, True), MODIFIER_FLAGS["cmd"] | shift),
        ((29, False), MODIFIER_FLAGS["cmd"] | shift),
        ((KEY_CODES["cmd"], False), 0),
    ]

    # Recheck the actual key after a layout change.
    iso_map[(30, 0)] = "]"
    assert backend.character_stroke("]") == (30, 0)


def test_shifted_plus_checks_the_current_layout():
    backend, _ = recording_keyboard()
    cmd, shift = MODIFIER_FLAGS["cmd"], MODIFIER_FLAGS["shift"]
    glyphs = {(24, 0): "=", (24, cmd): "=", (24, shift): "+", (24, cmd | shift): "="}
    probes = []
    backend._probe_char = lambda code, flags: probes.append(code) or glyphs.get((code, flags), "")
    assert backend.character_stroke("+", cmd) == (24, shift)
    assert set(probes) == {24}
    glyphs[24, cmd | shift] = "x"
    with pytest.raises(ValueError):
        backend.character_stroke("+", cmd)


def test_retina_mapping_to_points():
    x, y = RETINA.to_global(640, 415)
    assert abs(x - 756.6) < 1 and abs(y - 491) < 1
    assert RETINA.to_global(0, 0) == (0.6, 0.6)
    # clamps outside points into the screenshot
    gx, gy = RETINA.to_global(5000, -5)
    assert gx < 1512 and gy < 1


def test_secondary_display_with_negative_origin():
    m = Mapping(1280, 720, origin_x=-1920, origin_y=-200, width_pt=1920, height_pt=1080)
    gx, gy = m.to_global(0, 0)
    assert gx < -1918 and gy < -198
    assert m.to_shot(gx, gy) == (0, 0)
    assert m.to_shot(10, 10) is None  # main display point, not on this one


def test_pixel_centers_round_to_the_same_tenth_as_swift():
    # The Mac rounds the scaled Double halfway away from zero, including on a left display.
    m = Mapping(128, 96, -32, -24, 64, 48)
    assert m.to_global(64, 48) == (0.3, 0.3)
    assert m.to_global(63, 47) == (-0.3, -0.3)
    assert m.to_global(-10, 200) == (-31.8, 23.8)
    assert RETINA.to_global(327.5, 21.5) == (387.5, 26.0)


def test_mapping_from_frame():
    d = DisplayGeometry(7, 100, 50, 1000, 500, 2.0)
    f = Frame(b"", 500, 250, 0.0, display=d)
    m = Mapping.for_frame(f)
    assert m.to_global(250, 125) == (601.0, 301.0)


def plan(line, held=None):
    return plan_events(parse_line(line), RETINA, held or HeldState())


def test_click_double_and_buttons():
    evs = plan("click 100 100 right x2")
    kinds = [e.kind for e in evs]
    assert kinds == ["mouse_move", "mouse_down", "mouse_up", "mouse_down", "mouse_up"]
    assert evs[3].click_state == 2 and evs[1].button == "right"
    assert [e.click_state for e in plan("double 1 1") if e.kind == "mouse_down"] == [1, 2]


def test_press_combo_flags_and_order():
    evs = plan("press cmd+shift+t")
    assert [(e.kind, e.key) for e in evs] == [
        ("key_down", "cmd"),
        ("key_down", "shift"),
        ("key_down", "t"),
        ("key_up", "t"),
        ("key_up", "shift"),
        ("key_up", "cmd"),
    ]
    t_down = evs[2]
    assert t_down.flags == MODIFIER_FLAGS["cmd"] | MODIFIER_FLAGS["shift"]
    assert t_down.keycode == KEY_CODES["t"]
    assert evs[-1].flags == 0


def test_chord_releases_only_keys_it_pressed():
    executor = Executor(DryRunBackend(), SessionClock(), live=True)

    async def send(line):
        result = await executor.execute(parse_line(line), None)
        assert result.injected
        return [(e.kind, e.key, e.flags) for e in result.events]

    async def run():
        cmd = MODIFIER_FLAGS["cmd"]
        await send("hold cmd")
        assert await send("press cmd+t") == [("key_down", "t", cmd), ("key_up", "t", cmd)]
        assert await send("press a") == [("key_down", "a", cmd), ("key_up", "a", cmd)]
        assert await send("release cmd") == [("key_up", "cmd", 0)]
        await send("hold a")
        assert await send("press a") == [("key_down", "a", 0)]
        assert await send("release a") == [("key_up", "a", 0)]
        assert not executor.held.keys

    asyncio.run(run())


def test_hold_applies_flags_to_clicks_and_release_all():
    held = HeldState()
    assert plan("hold cmd", held)[0].kind == "key_down"
    assert plan("hold cmd", held) == []  # idempotent
    click = plan("click 10 10", held)
    assert all(e.flags == MODIFIER_FLAGS["cmd"] for e in click)
    assert held.describe() == "cmd"
    evs = release_all(held)
    assert [(e.kind, e.key) for e in evs] == [("key_up", "cmd")]
    assert held.describe() == "none"


def test_type_chunks_and_scroll_direction():
    evs = plan('type "' + "x" * 45 + '"')
    assert [len(e.text) for e in evs] == [20, 20, 5]
    sc = plan("scroll 10 10 0 400")[1]
    assert sc.kind == "scroll" and sc.dy < 0  # positive DY = scroll down = negative wheel
    assert plan("scroll 10 10 0 -5")[1].dy == 1
    half = plan("scroll 10 10 -100 180")[1]
    assert (half.dx, half.dy) == (3, -5)


@pytest.mark.parametrize("text", ["😀" * 11, "苹果" * 9 + "𠮷" * 4, "a" * 19 + "😀" + "好", "x" + "\u0301" * 57])
def test_unicode_events_fit_the_mac_utf16_budget(text):
    events = plan(f'type "{text}"', HeldState(keys=["shift"]))
    assert "".join(e.text for e in events) == text
    assert all(0 < len(e.text.encode("utf-16-le")) <= 40 and e.flags == MODIFIER_FLAGS["shift"] for e in events)


@pytest.mark.parametrize("glyph", ["e\u0301", "👩🏽‍💻", "🇨🇳", "क्ष", "👍🏽", "1️⃣", "👨‍👩‍👧‍👦", "한", "กำ"])
def test_mac_typing_keeps_a_complete_character_in_one_event(glyph):
    prefix = "厨" * (21 - len(glyph.encode("utf-16-le")) // 2)
    parts = [e.text for e in plan(f'type "{prefix}{glyph}!"')]
    assert parts == [prefix, glyph + "!"]


def test_one_oversized_character_cannot_split_a_surrogate_or_the_next_glyph():
    text = "a" + "🌷\u200d" * 23 + "🌷" + "🇮🇳"
    parts = [e.text for e in plan(f'type "{text}"')]
    assert "".join(parts) == text and parts[-1].endswith("🇮🇳")
    assert all(0 < len(chunk.encode("utf-16-le")) <= 40 for chunk in parts)


def test_drag_has_down_moves_up():
    kinds = [e.kind for e in plan("drag 0 0 100 100") if e.kind != "sleep"]
    assert kinds[0] == "mouse_move" and kinds[1] == "mouse_down" and kinds[-1] == "mouse_up"
    assert kinds.count("mouse_drag") == 8


def test_parse_combo_aliases():
    assert parse_combo("ctrl+alt+del") == ["control", "option", "forwarddelete"]
    assert parse_combo("cmd+nope") is None


@pytest.mark.parametrize(("size", "stop_at"), [(7, 1), (45, 1), (45, 3)])
def test_live_typing_honours_a_stop_even_during_the_last_chunk(size, stop_at):
    ks = KillSwitch()

    class StopDuringTyping(DryRunBackend):
        chunks = 0

        def post(self, event):
            super().post(event)
            if event.kind == "unicode":
                self.chunks += 1
                if self.chunks == stop_at:
                    asyncio.get_running_loop().call_soon(ks.trigger, "stop")

    backend = StopDuringTyping()
    executor = Executor(backend, SessionClock(), ks, live=True)

    async def go():
        await executor.execute(parse_line("hold shift"), None)
        return await executor.execute(parse_line('type "' + "x" * size + '"'), None)

    result = asyncio.run(go())
    assert result.error == "stopped by kill switch" and not result.injected
    assert [e.kind for e in backend.posted] == ["key_down"] + ["unicode"] * stop_at + ["key_up"]
    assert result.events == backend.posted[1:-1]
    assert "".join(e.text for e in result.events) == "x" * min(size, 20 * stop_at)
    assert backend.posted[-1].key == "shift" and not executor.held.keys


def test_live_typing_ignores_earlier_input_and_its_own_tagged_events():
    monitor = UserInputMonitor(KillSwitch())
    monitor.handle("mouse_down", None, tagged=False)

    class Tagged(DryRunBackend):
        def post(self, event):
            super().post(event)
            monitor.handle("key_down", 0, tagged=True)

    backend = Tagged()
    executor = Executor(backend, SessionClock(), live=True)
    before = monitor.user_events
    executor.user_interrupted = lambda: monitor.user_events != before
    text = "a" * 20 + "b" * 20 + "last"
    result = asyncio.run(executor.execute(parse_line(f'type "{text}"'), None))
    assert result.error is None and result.injected
    assert [e.text for e in backend.posted] == ["a" * 20, "b" * 20, "last"]


def test_live_typing_stops_on_esc_twice_during_the_last_chunk():
    # Esc x2 reaches the kill switch through the input monitor, as on a real
    # keyboard. Fake input only: nothing is posted to the OS.
    ks = KillSwitch()
    monitor = UserInputMonitor(ks)

    class EscTwice(DryRunBackend):
        def post(self, event):
            super().post(event)
            if event.kind == "unicode":
                monitor.handle("key_down", ESC_KEYCODE, tagged=False, now=10.0)
                monitor.handle("key_down", ESC_KEYCODE, tagged=False, now=10.2)

    backend = EscTwice()
    executor = Executor(backend, SessionClock(), ks, live=True)
    executor.user_interrupted = lambda: monitor.user_events > 0

    async def go():
        await executor.execute(parse_line("hold shift"), None)
        return await executor.execute(parse_line('type "seven!!"'), None)

    result = asyncio.run(go())
    assert ks.reason == "Esc pressed twice"
    assert result.error == "stopped by kill switch" and not result.injected
    assert [e.kind for e in backend.posted] == ["key_down", "unicode", "key_up"]
    assert backend.posted[-1].key == "shift" and not executor.held.keys


def test_executor_dry_run_records_and_honours_killswitch():
    async def go():
        ks = KillSwitch()
        backend = DryRunBackend()
        ex = Executor(backend, SessionClock(), ks, live=False)
        frame = Frame(b"", 1280, 831, 0.0, display=DisplayGeometry(1, 0, 0, 1512, 982))
        r = await ex.execute(parse_line("click 10 10"), frame)
        assert r.error is None and not r.injected and len(backend.posted) == 3
        r = await ex.execute(parse_line('say "hi"'), frame)
        assert r.events == []
        ks.trigger("test")
        r = await ex.execute(parse_line("click 10 10"), frame)
        assert r.error == "stopped by kill switch"

    asyncio.run(go())


def test_input_monitor_logic():
    ks = KillSwitch()
    seen = []
    killed = []
    mon = UserInputMonitor(
        ks, on_user_input=lambda kind, keycode, at: seen.append(kind), on_kill=lambda: killed.append(1)
    )
    mon.handle("mouse_move", None, tagged=True, now=0.0)  # our own event: ignored
    assert seen == []
    mon.handle("mouse_down", None, tagged=False, now=0.1)
    assert seen == ["mouse_down"]
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=1.0)
    assert not ks.stopped
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=2.5)  # too slow
    assert not ks.stopped
    mon.handle("key_down", ESC_KEYCODE, tagged=False, now=3.2)
    assert ks.stopped and killed == [1]
