"""Exercise the Mac device boundaries without opening any device or posting events."""

import asyncio
import sys
from types import SimpleNamespace

import pytest

from letitcook.act.executor import Executor
from letitcook.act.quartz import QuartzBackend
from letitcook.capture import backends, displays
from letitcook.clock import SessionClock
from letitcook.commands import parse_line
from letitcook.types import DisplayGeometry, Frame


@pytest.mark.parametrize(
    "info,active",
    [
        (dict(console=True, login=True), True),
        (dict(console=True, login=True, CGSSessionScreenIsLocked=False), True),
        (dict(console=True, login=True, CGSSessionScreenIsLocked=True), False),
        (dict(console=True, login=True, CGSSessionScreenIsLocked="unknown"), False),
        (dict(console=True, login=False), False),
        (dict(console=False, login=True), False),
        ({}, False),
        (None, False),
    ],
)
def test_session_must_be_active(monkeypatch, info, active):
    q = SimpleNamespace(
        kCGSessionOnConsoleKey="console", kCGSessionLoginDoneKey="login", CGSessionCopyCurrentDictionary=lambda: info
    )
    monkeypatch.setattr(displays, "_quartz", lambda: q)
    assert displays.desktop_active() is active
    if not active:
        with pytest.raises(displays.DesktopUnavailable):
            displays.pick_display()


@pytest.mark.parametrize("when", ["start", "filter", "image"])
def test_screen_loss_discards_in_flight_images(monkeypatch, when):
    from unittest.mock import MagicMock

    sck = MagicMock()
    monkeypatch.setitem(sys.modules, "ScreenCaptureKit", sck)
    stage = "start"
    monkeypatch.setattr(displays, "desktop_active", lambda: stage != when)

    def content(_):
        nonlocal stage
        stage = "filter"

    def grab(filt, cfg, callback):
        nonlocal stage
        stage = "image"
        callback(object(), None)

    sck.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_.side_effect = grab
    backend = backends.SCKBackend()
    backend._get_filter = content
    monkeypatch.setattr(backends, "_cgimage_to_pil", lambda _: pytest.fail("inactive image escaped"))
    with pytest.raises(displays.DesktopUnavailable):
        backend.grab(DisplayGeometry(1, 0, 0, 16, 16), 16)
    assert stage == when


def recording_quartz(monkeypatch, stop):
    sent = []
    backend = QuartzBackend.__new__(QuartzBackend)
    backend.Q = SimpleNamespace(
        CGEventCreateKeyboardEvent=lambda _, code, down: (code, down),
        CGEventKeyboardSetUnicodeString=lambda *_: None,
        CGEventCreateMouseEvent=lambda _, kind, point, button: (kind, point),
        kCGMouseEventClickState=0,
        kCGEventMouseMoved="move",
        CGEventSetFlags=lambda *_: None,
        CGEventSetIntegerValueField=lambda *_: None,
        CGEventPost=lambda _, e: sent.append(e),
        kCGEventSourceUserData=0,
        kCGHIDEventTap=0,
    )
    backend.source = None
    backend.buttons_down = set()
    backend._mouse_types = lambda _: ("down", "up", "drag", 0)
    backend.down_strokes = {}
    monkeypatch.setattr(displays, "desktop_active", lambda: len(sent) < stop)
    return Executor(backend, SessionClock(), live=True), sent


@pytest.mark.parametrize("stop", [0, 1, 2, 3])
def test_losing_desktop_during_quartz_chord_only_releases_sent_keys(monkeypatch, stop):
    executor, sent = recording_quartz(monkeypatch, stop)
    result = asyncio.run(executor.execute(parse_line("press cmd+shift+option+tab"), None))
    assert result.error and not result.injected and executor.killswitch.stopped
    assert len(result.events) == stop
    assert len(sent) == 2 * stop and not executor.backend.down_strokes and not executor.held.keys
    assert sent[stop:] == [(code, False) for code, down in reversed(sent[:stop]) if down]


@pytest.mark.parametrize(
    "stop,expected", [(1, ["move"]), (2, ["move", "down", "up"]), (3, ["move", "down", "drag", "up"])]
)
def test_interrupted_drag_cannot_post_more_moves(monkeypatch, stop, expected):
    executor, sent = recording_quartz(monkeypatch, stop)
    result = asyncio.run(executor.execute(parse_line("drag 1 1 49 49"), Frame(b"", 50, 50, 0)))
    assert result.error and not result.injected and executor.killswitch.stopped
    assert [kind for kind, _ in sent] == expected
    assert sent[-1][1] == sent[0][1]
    assert not executor.backend.buttons_down and not executor.held.button


def test_unicode_completes_only_the_pair_it_started(monkeypatch):
    executor, sent = recording_quartz(monkeypatch, 1)
    result = asyncio.run(executor.execute(parse_line('type "' + "早" * 60 + '"'), None))
    assert result.error and len(result.events) == 1 and sent == [(0, True), (0, False)]


@pytest.mark.parametrize("when", ["open", "chunk"])
def test_lock_before_or_during_a_microphone_read(monkeypatch, when):
    from letitcook.audio.sources import mic_chunks

    events = []
    monkeypatch.setattr(displays, "desktop_active", lambda: when == "chunk" and not events)

    class Input:
        def __init__(self, *, callback, **options):
            self.callback = callback

        def __enter__(self):
            events.append("open")
            self.callback(b"audio", 2, 0, 0)

        def __exit__(self, *args):
            events.append("close")

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(RawInputStream=Input))

    async def run():
        async for _ in mic_chunks():
            pytest.fail("inactive audio escaped")

    with pytest.raises(displays.DesktopUnavailable):
        asyncio.run(run())
    assert events == ([] if when == "open" else ["open", "close"])
