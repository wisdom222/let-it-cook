"""Issue #86: Background mode never plans global shortcuts, and in Drive mode
`done` after `open "App"` is checked against the frontmost app. (The prompt
side, open "Name" for the macOS app client, is in test_background_recovery.)"""

import asyncio

from letitcook.brain.loop import global_shortcut, same_app
from letitcook.commands import parse_line
from letitcook.decide.fake import FakeDecider

from test_brain import make


def keys_down(backend):
    return [e.key for e in backend.posted if e.kind == "key_down"]


def press(keys):
    return parse_line(f"press {keys}", width=100, height=100)


def test_global_shortcuts_are_recognised_per_platform():
    for keys in ("cmd+space", "cmd+tab", "cmd+shift+tab", "option+cmd+space"):
        assert global_shortcut(press(keys)), keys
    for keys in ("cmd+l", "space", "ctrl+space"):  # ctrl+space: an editor's completion
        assert not global_shortcut(press(keys)), keys
    assert not global_shortcut(parse_line('type "cmd+space"', width=100, height=100))


def test_background_refuses_spotlight_and_skips_the_rest_of_the_turn(monkeypatch):
    scripts = [
        'press cmd+space\ntype "Google Chrome"\npress return\ndone "Opened Google Chrome."\n',
        'open "Google Chrome"\ndone "Opened Google Chrome."\n',
    ]
    brain, provider, backend, _ = make(
        scripts,
        background=True,
        app_client=True,
        app_response_timeout_s=0.05,
        early_done_threshold=None,
    )
    brain.cfg.dry_run = False
    brain.frontmost_app = lambda: "Google Chrome"
    result = asyncio.run(brain.run("Can you open up Google Chrome?"))
    # Nothing from the Spotlight turn reached the app, and its done was not taken.
    assert backend.posted == []
    assert result.status == "done" and result.turns == 2
    ctx2 = provider.calls[1]["messages"][1].content
    assert "refused: in Background mode" in ctx2 and 'open "App Name"' in ctx2
    assert "only the app in front" not in ctx2
    assert "(skipped: an earlier line was refused)" in ctx2


def test_spotlight_still_runs_outside_background_mode():
    brain, provider, backend, _ = make(['press cmd+space\ndone "ok"\n'])
    asyncio.run(brain.run("t"))
    assert "space" in keys_down(backend)


def test_same_app_matching():
    assert same_app("Google Chrome", "Google Chrome")
    assert same_app("Chrome", "Google Chrome")
    assert same_app("Downloads", "Finder")  # a folder opens in Finder
    assert not same_app("Google Chrome", "Safari")


def test_done_after_open_is_refused_while_another_app_is_in_front():
    scripts = [
        'open "Google Chrome"\ndone "Opened Google Chrome."\n',
        'open "Google Chrome"\ndone "Opened Google Chrome."\n',
    ]
    decider = FakeDecider({"risk": 0, "step_done": 0.95})  # the pixel judge alone would pass it
    brain, provider, backend, _ = make(
        scripts, decider=decider, max_turns=2, app_response_timeout_s=0.05, early_done_threshold=None
    )
    brain.cfg.dry_run = False
    brain.frontmost_app = lambda: "Safari"
    result = asyncio.run(brain.run("open Google Chrome"))
    assert result.status == "unverified" and result.verified_p == 0.0
    ctx2 = provider.calls[1]["messages"][1].content
    assert '"Google Chrome" is not in front (the frontmost app is "Safari")' in ctx2


def test_background_done_after_open_is_not_checked_against_the_front_app(monkeypatch):
    # Background opens the app without bringing it forward: the user's own app
    # stays in front, and that must not fail the task or keep it acting.
    decider = FakeDecider({"risk": 0, "step_done": 0.95})
    brain, provider, backend, _ = make(
        ['open "Google Chrome"\ndone "Opened Google Chrome."\n'],
        decider=decider,
        background=True,
        app_client=True,
        max_turns=3,
        app_response_timeout_s=0.05,
        early_done_threshold=None,
    )
    brain.cfg.dry_run = False
    brain.frontmost_app = lambda: "Safari"
    result = asyncio.run(brain.run("open Google Chrome"))
    assert result.status == "done" and result.turns == 1
    assert len(provider.calls) == 1
    assert brain._app_check() is None


def test_done_after_open_passes_when_the_app_is_in_front():
    brain, provider, backend, _ = make(['open "Chrome"\ndone "Opened Chrome."\n'], app_response_timeout_s=0.05)
    brain.cfg.dry_run = False
    brain.frontmost_app = lambda: "Google Chrome"
    result = asyncio.run(brain.run("open Chrome"))
    assert result.status == "done" and result.turns == 1


def test_done_check_is_skipped_when_the_front_app_is_unknown_or_dry_run():
    for dry, front in ((False, None), (True, "Safari")):
        brain, provider, backend, _ = make(['open "Google Chrome"\ndone "ok"\n'], app_response_timeout_s=0.05)
        brain.cfg.dry_run = dry
        brain.frontmost_app = lambda front=front: front
        result = asyncio.run(brain.run("open Google Chrome"))
        assert result.status == "done"


def test_session_brain_knows_background_mode_and_the_reported_front_app():
    from letitcook.config import Config
    from letitcook.server.session import Session

    s = Session(Config(provider="fake:demo", decider="fake"))
    try:
        s.mode = "background"
        b = s.brain()
        assert b.cfg.background and b.frontmost_app() is None
        s.state["frontmost_app"] = "Google Chrome"
        assert b.frontmost_app() == "Google Chrome"
        s.mode = "drive"
        assert not s.brain().cfg.background
    finally:
        s.tasks.close()


def test_only_exact_mac_names_aliases_and_folder_targets_pass():
    assert same_app("Music", "Music", reported=True)
    assert not same_app("Music", "Finder", reported=True)
    assert not same_app("Chrome", "Google Chrome", reported=True)
    assert same_app("Music", "音樂")
    assert same_app("Music folder", "Finder")
    assert same_app("Home", "Finder")
    assert same_app("Home.app", "Home")
    assert same_app("Home app", "Home")
    assert same_app("Sample App.app", "Sample App")
    assert not same_app("Sample App.app", "Sample")
    assert not same_app("Music", "Finder")
    assert not same_app("Music folder", "Music")
    assert not same_app("Home.app", "Finder")
    for app, front in (
        ("Mail", "MailMate"),
        ("Safari", "Finder"),
        ("Safari.app", "Safari Technology Preview"),
        ("Preview", "Safari Technology Preview"),
        ("Google Chrome Canary", "Google Chrome"),
        ("Code", "Xcode"),
        ("Downloads.app", "Finder"),
        ("Notes", "Quick Notes"),
        ("", "Finder"),
        (".app", "Finder"),
    ):
        assert not same_app(app, front), (app, front)
    for app, front in (
        ("Safari.app", "SAFARI"),
        ("Notes", "備忘錄"),
        ("行事曆", "Calendar"),
        ("Text Edit", "TextEdit"),
        ("Área", "A\u0301rea"),
        ("~/Projects", "Finder"),
        ("/Applications", "访达"),
    ):
        assert same_app(app, front), (app, front)


def test_foreground_check_uses_the_report_after_a_capture_pause():
    brain, _, _, decider = make([], dry_run=False)
    brain._opened = "Notes"
    brain.task = "Open Notes"
    brain.frontmost_app = lambda: "Notes"
    brain._frames_held_now = lambda: True

    async def resume():
        brain.frontmost_app = lambda: "Mail"

    brain._wait_frames = resume
    assert asyncio.run(brain._verify_done("Opened Notes.")) == 0.0
    assert not decider.calls
