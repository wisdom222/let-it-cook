"""Browser shortcuts require a browser. A Mac document can offer its own
Find or Save menu and must acknowledge an AX press. No TCP, model or real input."""

import asyncio
import json

import pytest

from test_instant import NoNetwork, ack, client, send, until

from letitcook import instant
from letitcook.server.dispatch import MissingKey
from letitcook.server.session import HEADER

BROWSER_PHRASES = ["Open the find bar.", "find", "go back", "go forward", "reload", "refresh", "new tab", "atrás"]
DOCUMENT_FIND = ["Open the find bar.", "Please show Find", "打开查找栏", "請打開尋找列。", "Abre la barra de búsqueda."]
DOCUMENT_SAVE = [
    "Save this document.",
    "Please save the current file",
    "请帮我保存当前文档",
    "儲存這份文件。",
    "Guarda este documento.",
]
NOT_BROWSERS = [
    "Xcode",
    "Mail",
    "Visual Studio Code",
    "Code",
    "Cursor",
    "Sublime Text",
    "Code.app",
    "Outlook",
    "Finder",
    "Arcade",  # a name that only starts like a browser
    "Tor Browser Installer",
    "Mullvad VPN",
    "Safari Installer",
    "Safari Technology Preview Help",
    "Google Chrome Helper (GPU)",
    "Google Chrome Canary.app Helper",
    "Chromium Settings",
    "Firefox Updater",
    "Mozilla Firefox Profile Manager",
    "Brave Browser Helper",
    "Microsoft Edge WebView",
    "Opera Mail",
    "",
    None,  # the brain does not know the app (no target, nothing reported)
]
BROWSERS = [
    "Safari",
    "Safari Technology Preview",
    "Google Chrome",
    "Google Chrome Canary",
    "Google   Chrome Dev.app",
    "Chrome.app",
    "Chromium",
    "Firefox",
    "Firefox Developer Edition",
    "Mozilla Firefox ESR",
    "Firefox Nightly",
    "Tor Browser.app",
    "Mullvad Browser",
    "firefox",
    "Microsoft Edge",
    "Microsoft Edge Beta.app",
    "Arc",
    "Brave Browser",
    "Brave Browser Beta",
    "Opera",
    "Opera GX",
    "Vivaldi",
    "Orion",
    "Zen",
]


@pytest.mark.parametrize("app", NOT_BROWSERS)
def test_browser_shortcuts_go_to_the_model_outside_a_browser(app):
    for text in BROWSER_PHRASES:
        assert instant.match(text, app=app) is None, (app, text)


@pytest.mark.parametrize("app", BROWSERS)
def test_browser_shortcuts_run_locally_in_a_browser(app):
    assert instant.is_browser(app)
    assert instant.match("reload", app=app).keys == ("cmd", "r")


@pytest.mark.parametrize("app", ["Xcode", "Mail", "Visual Studio Code", None])
def test_undo_stays_global(app):
    assert instant.match("undo", app=app).keys == ("cmd", "z")


@pytest.mark.parametrize("app", ["Xcode", None])
def test_open_the_find_bar_is_not_opened_as_an_app(app):
    # Without the shortcut, "open the find bar" must not fall through to
    # `open "find bar"`.
    assert instant.match("open the find bar", app=app) is None


@pytest.mark.parametrize(
    "text",
    DOCUMENT_FIND + ["打开查找框", "顯示尋找視窗", "请开启寻找框", "开启寻找视窗", "幫我開啟尋找列", "显示查找窗口"],
)
def test_document_find_only_for_an_explicit_control(text):
    assert instant.match(text, app="TextEdit") is None
    request = instant.match(text, app="TextEdit", find_menu=True)
    assert request == instant.Intent("press", keys=("cmd", "f"), menu="find")
    assert instant.match(text, app="Safari", find_menu=True).browser


@pytest.mark.parametrize(
    "text",
    [
        "Find",
        "Find on this page",
        "Find Jev",
        "Open the find bar and type",
        "Find in this page",
        "Search the page",
        "Show Find and Replace",
        "Don't open the find bar",
        "Open Find Next",
        "Open Find Nextt",
        "Open the Find box",
        "Open my Find options",
        "Open Find All",
        "Open the Find window",
        "Open Find Previous",
        "Open the file bar",
        "Open the finance bar",
        "Open the settings menu",
        "Open the Save button",
        "打开查找",
        "打开查找框然后输入",
        "开启寻找猎",
        "帮我显示查找结果",
        "在页面中查找",
        "不要打开查找栏",
        "打開尋找列並輸入",
        "Buscar en esta página",
        "go back",
        "reload",
    ],
)
def test_document_find_does_not_expand_browser_or_multi_step_phrases(text):
    assert instant.match(text, app="Preview", find_menu=True) is None


def test_document_find_preserves_an_explicit_application_and_key_chord():
    for text, name in [
        ("Open Finder", "Finder"),
        ("Open the Hidden Bar app", "Hidden Bar"),
        ("Open Find My", "Find My"),
        ("Open the Find My app", "Find My"),
        ("Open Find All application", "Find All"),
        ("Open Find Next folder", "Find Next folder"),
        ("Open Find Next.app", "Find Next.app"),
    ]:
        assert instant.match(text, app="Notes", find_menu=True) == instant.Intent("open", text=name)
    assert instant.match("press cmd+f", app="Notes", find_menu=True) == instant.Intent("press", keys=("cmd", "f"))


@pytest.mark.parametrize(
    "text",
    DOCUMENT_SAVE
    + ["保存这份文档", "保存当前文件！", "請儲存當前文檔", "請儲存目前文件", "Save the current document, please."],
)
def test_document_save_needs_a_native_menu_and_a_specific_request(text):
    assert instant.match(text, app="TextEdit") is None
    assert instant.match(text, app="Preview", find_menu=True) is None
    save = instant.match(text, app="TextEdit", save_menu=True)
    assert save and save.keys == ("cmd", "s") and save.shortcut_effect == ("save", "clean")


@pytest.mark.parametrize(
    "text",
    [
        "save",
        "save as",
        "Save this document as Final",
        "save this document and close it",
        "don't save this file",
        "save all",
        "Save this page",
        "Save this file?",
        "save this document\nthen quit",
        "ſave this file",
        "保存",
        "点击保存",
        "请不要保存当前文档",
        "保存到文件",
        "另存为",
        "保存当前文件并关闭",
        "保存当前文档吗？",
        "保存当前草稿",
        "Guardar como",
        "No guardes este documento",
        "press cmd+s",
        "press Save",
        'type "save this file"',
    ],
)
def test_save_menu_does_not_guess(text):
    intent = instant.match(text, app="TextEdit", save_menu=True, find_menu=True)
    assert not intent or not intent.shortcut_effect
    if text == "press cmd+s":
        assert intent == instant.Intent("press", keys=("cmd", "s"))


@pytest.mark.parametrize("text", ["don't save this document", "不要保存当前文档", "save this file, no, close it"])
def test_restate_a_negated_or_changed_save_request(text):
    assert instant.needs_restatement(text)


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize(
    "case",
    ["unverified", "replay", "target", "private", "local", "old", "missing", "unknown", "elsewhere", "dry-run"],
)
def test_document_menu_requires_user_in_verified_screen_session(monkeypatch, case, save):
    net = NoNetwork(monkeypatch)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    async def run():
        async with client("dry-run" if case == "dry-run" else "background") as (_, s):
            menu = "save_menu" if save else "find_menu"
            s.state = dict(frontmost_app="TextEdit", front_revision=3, keys_front=True) | {menu: True}
            if case in ("old", "missing", "unknown"):
                s.state.pop({"old": menu, "missing": "front_revision", "unknown": "keys_front"}[case])
            elif case == "unverified":
                s.owner = False
            elif case == "target":
                s.target_app = "TextEdit"
            elif case == "private":
                s.capture_mode = "app"
            elif case == "local":
                s.local = True
            elif case == "elsewhere":
                s.state["keys_front"] = False
            with pytest.raises(MissingKey):
                await s.start("Save this file" if save else "Open the find bar", user=case != "replay")
            assert not s.pending and not s.acted

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("mode", ["background", "drive"])
@pytest.mark.parametrize("menu, text", [("find_menu", "Open the find bar"), ("save_menu", "保存当前文档")])
def test_document_menu_withdrawn_during_gate_is_never_dispatched(monkeypatch, mode, menu, text):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client(mode) as (ws, s):
            label = s.label

            async def withdraw(value):
                if value == "Working":
                    s.state.pop(menu, None)
                await label(value)

            monkeypatch.setattr(s, "label", withdraw)
            await send(ws, "client.state", frontmost_app="TextEdit", front_revision=4, keys_front=True, **{menu: True})
            await send(ws, "input.text.append", text=text)
            async with asyncio.timeout(2):
                while True:
                    event = json.loads(await ws.recv())
                    assert event["type"] != "computer.commands"
                    if event["type"] == "error":
                        assert event["data"]["code"] == "instant"
                        break
            await s.job
            assert not s.acted

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("scenario", ["declined", "moved", "held", "private"])
def test_direct_save_keeps_confirmation_and_rechecks_the_window(monkeypatch, scenario):
    from letitcook.safety.gate import SafetyGate, Verdict

    net = NoNetwork(monkeypatch)

    async def review(self, cmd, *args, **kwargs):
        assert cmd.raw == "press cmd+s"
        return Verdict("confirm", "Review Save")

    monkeypatch.setattr(SafetyGate, "assess", review)

    async def run():
        async with client("drive") as (ws, s):
            state = dict(frontmost_app="TextEdit", front_revision=7, save_menu=True)
            await send(ws, "client.state", **state)
            await send(ws, "input.text.append", text="保存当前文档")
            review = await until(ws, "confirm.request")
            if scenario == "moved":
                state["front_revision"] += 1
            if scenario == "held":
                state["held"] = ["shift"]
            if scenario == "private":
                state["controls_hidden"] = True
            await send(ws, "client.state", **state)
            await send(ws, "confirm.reply", confirm_id=review["confirm_id"], approved=scenario != "declined")
            result = await until(ws, "task.updated", state="stopped")
            assert result["outcome"] == "stopped" and not s.acted and not s.pending

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("text", DOCUMENT_FIND + DOCUMENT_SAVE)
@pytest.mark.parametrize("mode", ["background", "drive"])
@pytest.mark.parametrize(
    "result",
    [
        "ok",
        "stale_target",
        "no_menu",
        "action_unverified",
        "timeout",
        "hid-events",
        "missing",
        "unconfirmed",
        "withdrawn",
        "wrong",
    ],
)
def test_document_menu_stays_on_the_original_mac_window(monkeypatch, mode, text, result):
    net = NoNetwork(monkeypatch)
    key, menu, effect = ("s", "save", "clean") if text in DOCUMENT_SAVE else ("f", "find", "focused")
    if result == "no_menu":
        result = f"no_{menu}_menu"

    async def run():
        async with client(mode, stt="fake:" + text) as (ws, s):
            await send(
                ws,
                "client.state",
                held=[],
                frontmost_app="Preview",
                front_revision=19,
                frontmost_bundle="com.apple.Preview",
                keys_front=True,
                find_menu=True,
                save_menu=True,
            )
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 24000)
            await send(ws, "input.audio.end")
            events = []
            async with asyncio.timeout(2):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    events.append(kind)
                    if kind == "computer.commands":
                        (c,) = data["cmds"]
                        assert c["line"] == f"press cmd+{key}" and c.get(f"{menu}_menu") is True
                        assert ("save_menu" if menu == "find" else "find_menu") not in c and "browser_only" not in c
                        assert c["front_revision"] == 19
                        if result in ("ok", "hid-events", "unconfirmed", "withdrawn", "wrong"):
                            if result == "withdrawn":
                                await send(
                                    ws,
                                    "client.state",
                                    frontmost_app="Preview",
                                    front_revision=19,
                                    frontmost_bundle="com.apple.Preview",
                                    keys_front=True,
                                )
                            observed = {"via": "hid-events" if result == "hid-events" else "ax-press"}
                            if result != "unconfirmed":
                                observed[menu] = "sent" if result == "wrong" else effect
                            await ack(ws, c, observed=observed)
                        elif result == "missing":
                            await ack(ws, c)
                        elif result == "timeout":
                            s.pending[c["cmd_id"]].set_result(None)
                        else:
                            await ack(ws, c, ok=False, error=result)
                    if kind == "error":
                        assert result != "ok" and "computer.commands" in events, (data, events, s.owner)
                    if kind == "task.updated" and data["state"] in ("stopped", "done"):
                        assert data["state"] == ("done" if result == "ok" else "stopped")
                        if result in (
                            "action_unverified",
                            "timeout",
                            "hid-events",
                            "missing",
                            "unconfirmed",
                            "withdrawn",
                            "wrong",
                        ):
                            assert data["outcome"] == "unverified" and menu in data["notes"][-1].lower()
                        elif result != "ok":
                            assert data["outcome"] == "stopped"
                        break
            await s.job
            assert events.count("computer.safety.started") == events.count("computer.commands") == 1
            assert (
                len(s.acted) == (result in ("ok", "hid-events", "missing", "unconfirmed", "withdrawn", "wrong"))
                and not s.pending
            )

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("front", ["Xcode", "Mail", "Visual Studio Code"])
def test_reload_with_xcode_mail_or_an_editor_in_front_presses_nothing(monkeypatch, front):
    """Over the wire: with the app the client reports in front not a browser,
    "reload" is not an instant cmd+r; it goes to the model (stopped here
    before it is built, so no command is ever sent)."""
    NoNetwork(monkeypatch)
    models, planned = [], []
    monkeypatch.setattr(instant, "plan", lambda *a, **k: planned.append(a) or [])

    def to_the_model(*args, **kwargs):
        models.append(args[:1])
        raise ValueError("test: the phrase reached the model")

    monkeypatch.setattr("letitcook.server.session.get_provider", to_the_model)
    # The session's planner spec (openai:) must pass the missing-key check to
    # reach the stand-in above; nothing is sent.
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app=front)
            await send(ws, "input.text.append", text="reload")
            await until(ws, "error")
            assert models and not s.acted

    asyncio.run(run())
    assert models and planned == []


@pytest.mark.parametrize("text", BROWSER_PHRASES + ["刷新页面"])
@pytest.mark.parametrize("registered", [True, False])
def test_browser_phrase_asks_the_mac_to_verify_the_recipient(monkeypatch, text, registered):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app="Safari")
            await send(ws, "input.text.append", text=text)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == instant.plan(instant.match(text, app="Safari"), 128, 96)[0]
            assert c.get("browser_only") is True
            observed = {"via": "pid-events", "find": "focused"} if c["line"] == "press cmd+f" else None
            if c["line"] == "press cmd+t":
                observed = {"via": "pid-events", "tab": "new"}
            if registered:
                await ack(ws, c, observed=observed)
            else:
                await ack(ws, c, ok=False, error="not_browser", observed={"via": "none"})
            if not registered:
                assert "browser" in (await until(ws, "error", code="instant"))["message"]
            await until(ws, "task.updated", state="done" if registered else "stopped")
            await asyncio.wait_for(s.job, 1)
            assert len(s.acted) == registered and not s.pending

    asyncio.run(run())
    assert net.calls == []


def test_browser_refusal_that_also_reports_a_post_is_unverified(monkeypatch):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app="Safari")
            await send(ws, "input.text.append", text="new tab")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, c, ok=False, error="not_browser", observed={"via": "pid-events", "tab": "new"})
            assert "Check" in (await until(ws, "error", code="unverified"))["message"]
            assert (await until(ws, "task.updated", state="stopped"))["outcome"] == "unverified"
            assert not s.acted

    asyncio.run(run())
    assert net.calls == []


@pytest.mark.parametrize("text", [*BROWSER_PHRASES, "刷新页面"])
@pytest.mark.parametrize("mode", ["background", "drive"])
def test_no_browser_shortcut_for_another_recipient(monkeypatch, text, mode):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client(mode) as (ws, s):
            if mode == "background":
                await send(ws, "client.state", held=[], frontmost_app="Safari", keys_front=False, front_revision=4)
            else:
                s.target_app = "Safari"
                await send(ws, "client.state", held=[], frontmost_app="Mail", front_revision=4)
            await send(ws, "input.text.append", text=text)
            async with asyncio.timeout(1):
                while True:
                    event = json.loads(await ws.recv())
                    assert event["type"] not in ("computer.commands", "task.updated", "confirm.request")
                    if event["type"] == "error":
                        assert "browser" in event["data"]["message"].lower()
                        break
            assert not s.acted

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize(
    "target, text", [(None, 'type "draft"'), (None, "undo"), ("Safari", "reload"), (None, "press cmd+r")]
)
def test_explicit_background_work_can_continue_behind_another_app(monkeypatch, target, text):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            s.target_app = target
            await send(ws, "client.state", held=[], frontmost_app="Mail", keys_front=False, front_revision=4)
            await send(ws, "input.text.append", text=text)
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert "front_revision" not in cmd
            assert cmd.get("browser_only") is (True if text == "reload" else None)
            await ack(ws, cmd)
            await until(ws, "task.updated", state="done")
            await s.job

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("target, front, instant_reload", [("Xcode", "Safari", False), ("Google Chrome", None, True)])
def test_the_target_app_decides_over_the_frontmost_report(monkeypatch, target, front, instant_reload):
    """With a target app, input goes there: a Safari report in front does
    not make reload instant when the target is Xcode, and a browser target
    needs no report."""
    seen, models = [], []
    real = instant.match

    def to_the_model(*args, **kwargs):
        models.append(args[:1])
        raise ValueError("test: the phrase reached the model")

    monkeypatch.setattr("letitcook.server.session.get_provider", to_the_model)
    # The session's planner spec (openai:) must pass the missing-key check to
    # reach the stand-in above; nothing is sent.
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(instant, "match", lambda *a, **k: seen.append(k.get("app")) or real(*a, **k))

    async def run():
        async with client("dry-run") as (ws, s):
            s.target_app = target
            await send(ws, "client.state", held=[], frontmost_app=front)
            await send(ws, "input.text.append", text="reload")
            if instant_reload:
                assert (await until(ws, "computer.safety.finished"))["outcome"] == "allow"
            else:
                await until(ws, "error")

    asyncio.run(run())
    assert seen == [target]
    assert bool(models) is not instant_reload
