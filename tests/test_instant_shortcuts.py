"""Local shortcuts (find bar, back, forward, reload, new tab, undo), English
and Spanish: one key chord each, matched without a model, and still decided
by the safety gate like any line a model writes. No TCP, model or real input."""

import asyncio

import pytest

from test_instant import NoNetwork, ack, client, scroll_frame, send, until

from letitcook import instant
from letitcook.commands import parse_line
from letitcook.safety.gate import SafetyGate, Verdict

MAC = {
    "find": ("cmd", "f"),
    "back": ("cmd", "["),
    "forward": ("cmd", "]"),
    "reload": ("cmd", "r"),
    "new_tab": ("cmd", "t"),
    "undo": ("cmd", "z"),
}
PHRASES = [
    ("Open the find bar.", "find"),
    ("find", "find"),
    ("Find on this page", "find"),
    ("search this page", "find"),
    ("show find", "find"),
    ("Abre la barra de búsqueda", "find"),
    ("abre la barra de busqueda", "find"),  # no accent
    ("buscar en esta página", "find"),
    ("Go back", "back"),
    ("back", "back"),
    ("Atrás", "back"),
    ("atras", "back"),
    ("volver atrás", "back"),
    ("go forward", "forward"),
    ("adelante", "forward"),
    ("Reload the page", "reload"),
    ("refresh", "reload"),
    ("Recarga la página", "reload"),
    ("actualizar", "reload"),
    ("New tab", "new_tab"),
    ("open a new tab", "new_tab"),
    ("Nueva pestaña", "new_tab"),
    ("abre una nueva pestana", "new_tab"),
    ("undo", "undo"),
    ("Undo that, please", "undo"),
    ("Deshacer", "undo"),
    ("¡Deshaz eso!", None),  # imperative "deshaz" is not in the list: the model decides
]


@pytest.mark.parametrize("text, name", PHRASES)
def test_shortcut_phrases_map_to_one_chord_per_platform(text, name):
    # In a browser (all but undo match only there: test_instant_browser_only).
    mac = instant.match(text, app="Safari")
    if name is None:
        assert mac is None
        return
    assert mac is not None and mac.kind == "press" and mac.keys == MAC[name], text


@pytest.mark.parametrize(
    "text",
    [
        "find Jev on this page",  # text to search for: the model types it into a field it checked
        "find the cheapest flight to Lisbon",
        "go back to the inbox",
        "go back and close it",
        "undo the last three edits",
        "forward",  # could mean forwarding an email
        "forward this to Anna",
        "reload the app",
        "new tab with gmail",
        '"undo"',  # quoted: words to act on, never a shortcut
        "search 'this page'",
        "“go back”",
        "¿Puedes volver atrás?",
        "busca Jev en esta página",
    ],
)
def test_ambiguous_quoted_or_longer_requests_go_to_the_model(text):
    assert instant.match(text, app="Safari") is None


@pytest.mark.parametrize(
    "platform",
    [
        "macos",
    ],
)
def test_every_shortcut_line_gets_the_gate_verdict_a_model_line_gets(monkeypatch, platform):
    """One `press` line each, decided by the same gate as the same line from
    a model (the gate's own key policy, unchanged here), never denied."""
    gate = SafetyGate()
    for text in ("find", "go back", "go forward", "reload", "new tab", "undo"):
        line = instant.plan(instant.match(text, app="Google Chrome"), 640, 400)
        assert len(line) == 1 and line[0].startswith("press ")
        cmd = parse_line(line[0], width=640, height=400)
        assert asyncio.run(gate.check(cmd)).action == "allow", line


def test_spoken_find_runs_with_no_model_and_through_the_gate(monkeypatch):
    """The done check: "Open the find bar" posts `press cmd+f` after the
    gate's decision, with no model built and no network."""
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app="Safari")
            await send(ws, "input.text.append", text="Open the find bar.")
            started = await until(ws, "computer.safety.started")
            finished = await until(ws, "computer.safety.finished", cmd_id=started["cmd_id"])
            assert finished["outcome"] == "allow"
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press cmd+f" and c["mode"] == "background"
            await ack(ws, c, observed={"via": "pid-events", "find": "focused"})
            assert (await until(ws, "task.updated", state="done"))["title"] == "Open the find bar."
            await asyncio.wait_for(s.job, 1)

    asyncio.run(run())
    assert net.calls == []


@pytest.mark.parametrize("mode", ["background", "drive"])
@pytest.mark.parametrize(
    "case", ["verified", "private", "bare", "wrong", "stale", "simulated", "route", "other", "returned", "key", "stop"]
)
@pytest.mark.parametrize(
    "text, keys, effect, value",
    [
        ("打开查找栏", "cmd+f", "find", "focused"),
        ("下一个标签页", "control+tab", "tab", "next"),
        ("Previous tab", "control+shift+tab", "tab", "previous"),
        ("Nueva pestaña", "cmd+t", "tab", "new"),
    ],
)
def test_shortcut_needs_fresh_evidence_on_the_same_target(monkeypatch, mode, case, text, keys, effect, value):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client(mode) as (ws, s):

            async def state(app, revision, **fields):
                await send(
                    ws, "client.state", held=[], frontmost_app=app, keys_front=True, front_revision=revision, **fields
                )

            if case == "private":
                s.target_app, s.capture_mode = "Safari", "app"
            await state(None if case == "private" and mode == "background" else "Safari", 4)
            await send(ws, "input.text.append", text="press " + keys if case == "key" else text)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press " + keys
            assert bool(c.get("browser_only")) == (case != "key" and keys.startswith("cmd+"))
            assert c.get("tab_action") == (value if case != "key" and effect == "tab" else None)
            observed = {
                "via": "pid-events" if mode == "background" or case == "private" else "hid-events",
                effect: value,
            }
            if case == "stop":
                await send(ws, "computer.input.nack", scope="escape", cmd_ids=[c["cmd_id"]], released=[])
            if case in ("returned", "other"):
                await state("Mail", 5)
                if case == "returned":
                    await state("Safari", 6)
            if case in ("bare", "key", "stale"):
                await state("Safari", 4, ax_focus=dict(role="AXTextField", title="Find", after_cmd=c["cmd_id"]))
                await scroll_frame(ws)
                await ack(ws, dict(cmd_id="old"), observed=observed)
                observed = None
            if case == "wrong":
                observed[effect] = {"focused": True, "next": "previous"}.get(value, "next")
            if case == "simulated":
                observed["via"] = "dry-run"
            if case == "route":
                observed["via"] = "hid-events" if mode == "background" else "pid-events"
            await ack(ws, c, observed=observed)
            if case == "stale":
                await ack(ws, c, observed={"via": "pid-events", effect: value})
            if case in ("verified", "key", "private"):
                assert (await until(ws, "task.updated", state="done"))["outcome"] == "completed"
            else:
                if case != "stop":
                    assert effect in (await until(ws, "error", code="unverified"))["message"].lower()
                assert (await until(ws, "task.updated", state="stopped"))["outcome"] == (
                    "stopped" if case == "stop" else "unverified"
                )
            assert len(s.acted) == (case != "stop") and not s.pending and not net.calls

    asyncio.run(run())


@pytest.mark.parametrize("front, keys", [(None, True), ("Notes", False)])
def test_tab_switch_needs_a_keyboard_target(monkeypatch, front, keys):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app=front, keys_front=keys)
            await send(ws, "input.text.append", text="previous tab")
            await until(ws, "error", code="instant")
            await asyncio.wait_for(s.job, 1)
            assert not s.acted and not s.pending and not net.calls

    asyncio.run(run())


def test_a_denied_shortcut_posts_nothing(monkeypatch):
    NoNetwork(monkeypatch)

    async def deny(self, cmd, frame=None, context="", under="", targets=(), held=(), app=None):
        return Verdict("deny", "test: denied", 1.0)

    monkeypatch.setattr(SafetyGate, "assess", deny)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "input.text.append", text="undo")
            assert (await until(ws, "computer.safety.finished"))["outcome"] == "block"
            err = await until(ws, "error", code="instant")
            assert "did not run" in err["message"]
            await asyncio.wait_for(s.job, 1)
            assert not s.acted

    asyncio.run(run())


@pytest.mark.parametrize(
    "text, name",
    [
        ("Atrás", "back"),
        ("Nueva pestaña", "new_tab"),
        ("buscar en esta página", "find"),
        ("Recarga la página", "reload"),
    ],
)
def test_decomposed_accent_forms_match_too(text, name):
    """Dictation and some keyboards emit NFD (a + combining accent); the
    NFC-only phrase regexes must still match it (public #1170, Jackzigen)."""
    import unicodedata

    decomposed = unicodedata.normalize("NFD", text)
    assert decomposed != text
    mac = instant.match(decomposed, app="Safari")
    assert mac is not None and mac.kind == "press" and mac.keys == MAC[name], text


@pytest.mark.parametrize("body", ["Ω", "R = 4.7 kΩ", "atrás"])
def test_typed_text_is_not_normalised(body):
    """Only the copy matched against the shortcut phrases is normalised: the
    text that gets typed stays as sent. NFC turns the Ohm sign (U+2126) into
    Greek capital omega (U+03A9) and composes "a" + U+0301; neither may change."""
    import unicodedata

    assert unicodedata.normalize("NFC", body) != body
    for text in (f"type {body}", f'type "{body}"'):
        got = instant.match(text, app="Safari")
        assert got is not None and got.kind == "type", text
        assert got.text == body, (text, got.text)
