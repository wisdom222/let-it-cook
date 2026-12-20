"""Browser shortcuts (find bar, back, forward, reload, new tab) run locally
only when a known browser is the app input goes to: the target app, else the
app the client reports in front. Elsewhere the same keys do something else
(cmd+r is Run in Xcode and Reply in Mail, cmd+[ outdents in code editors), so
the phrase goes to the model as before. Undo stays global. No TCP, model or
real input."""

import asyncio
import json

import pytest

from test_instant import NoNetwork, ack, client, send, until

from letitcook import instant

BROWSER_PHRASES = ["Open the find bar.", "find", "go back", "go forward", "reload", "refresh", "new tab", "atrás"]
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
    "",
    None,  # the brain does not know the app (no target, nothing reported)
]
BROWSERS = [
    "Safari",
    "Safari Technology Preview",
    "Google Chrome",
    "Google Chrome Canary",
    "Chrome.app",
    "Chromium",
    "Firefox",
    "Firefox Developer Edition",
    "Tor Browser.app",
    "Mullvad Browser",
    "firefox",
    "Microsoft Edge",
    "Microsoft Edge Beta.app",
    "Arc",
    "Brave Browser",
    "Opera",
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


def test_reload_with_a_browser_in_front_runs_locally(monkeypatch):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app="Safari")
            await send(ws, "input.text.append", text="reload")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press cmd+r"
            await ack(ws, c)
            await until(ws, "task.updated", state="done")
            await asyncio.wait_for(s.job, 1)

    asyncio.run(run())
    assert net.calls == []


@pytest.mark.parametrize("text", [*BROWSER_PHRASES, "刷新页面"])
def test_a_browser_in_front_cannot_lend_its_shortcuts_to_another_recipient(monkeypatch, text):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app="Safari", keys_front=False, front_revision=4)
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


@pytest.mark.parametrize("target, text", [(None, 'type "draft"'), (None, "undo"), ("Safari", "reload")])
def test_explicit_background_work_can_continue_behind_another_app(monkeypatch, target, text):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            s.target_app = target
            await send(ws, "client.state", held=[], frontmost_app="Mail", keys_front=False, front_revision=4)
            await send(ws, "input.text.append", text=text)
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert "front_revision" not in cmd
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
