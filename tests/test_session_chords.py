"""macOS lock, log out, Force Quit and power chords: loginwindow handles them
even when the keys are posted to one process, so Private Drive and Background
refuse them with the rest of their turn, like the other system shortcuts."""

import asyncio

import pytest
from test_brain import make

from letitcook.brain.loop import global_shortcut, private_drive_shortcut
from letitcook.commands import parse_line


def press(keys):
    return parse_line(f"press {keys}", width=100, height=100)


SESSION_CHORDS = [
    "ctrl+cmd+q",
    "cmd+control+q",
    "cmd+shift+q",
    "cmd+option+shift+q",
    "cmd+option+escape",
    "cmd+opt+esc",
    "cmd+option+shift+escape",
    "rightcmd+ctrl+q",
    "fn+ctrl+cmd+q",
    # The Dock, VoiceOver and the keyboard focus keys.
    "cmd+option+d",
    "cmd+f5",
    "option+cmd+f5",
    "ctrl+f2",
    "fn+ctrl+f2",
    "ctrl+f3",
    "ctrl+f8",
]


@pytest.mark.parametrize("keys", SESSION_CHORDS)
def test_session_chords_are_system_shortcuts_on_macos(keys):
    assert global_shortcut(press(keys)), keys
    assert private_drive_shortcut(press(keys)), keys


@pytest.mark.parametrize("keys", SESSION_CHORDS + ["cmd+tab", "cmd+shift+4"])
def test_an_extra_letter_cannot_hide_a_shortcut(keys):
    assert global_shortcut(press("a+" + keys))
    assert global_shortcut(press(keys + "+a"))
    assert global_shortcut(press(keys), held=["a"])
    *modifiers, main = press(keys).args["keys"]
    assert global_shortcut(press(main), held=["a", *modifiers])
    assert global_shortcut(press("a+rightctrl+rightcmd+q"), app_only=False)
    assert not global_shortcut(press("a+cmd+tab"), app_only=False)


@pytest.mark.parametrize(
    "keys", ["cmd+q", "ctrl+q", "cmd+option+q", "cmd+escape", "option+escape", "cmd+shift+t", "f5", "cmd+d", "fn+f2"]
)
def test_ordinary_quit_and_escape_chords_still_run(keys):
    assert not global_shortcut(press(keys)), keys
    assert not private_drive_shortcut(press(keys)), keys


@pytest.mark.parametrize("mode", ["private_drive", "background"])
@pytest.mark.parametrize("line", ["press space", "hold tab", "press shift+4", "press option+escape"])
def test_a_held_modifier_cannot_hide_an_app_wide_shortcut(mode, line):
    brain, _, backend, _ = make(f"hold rightcmd\n{line}\npress a\n", max_turns=1, **{mode: True})
    asyncio.run(brain.run("edit"))
    assert [(e.kind, e.key) for e in backend.posted] == [("key_down", "rightcmd"), ("key_up", "rightcmd")]
    assert not brain.gate.held


@pytest.mark.parametrize("mode", ["private_drive", "background"])
def test_a_lock_chord_is_refused_with_the_rest_of_its_turn(monkeypatch, mode):
    brain, provider, backend, _ = make(
        ['press ctrl+cmd+q\ntype "x"\ndone "locked"\n', 'done "ok"\n'],
        app_client=True,
        app_response_timeout_s=0.05,
        early_done_threshold=None,
        **{mode: True},
    )
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("lock the screen"))
    assert backend.posted == []
    assert result.turns == 2
    ctx2 = provider.calls[1]["messages"][1].content
    assert "ctrl+cmd+q refused" in ctx2
    assert "(skipped: an earlier line was refused)" in ctx2
