"""Exercise the Mac device boundaries without opening any device or posting events."""

import asyncio
import plistlib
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


def test_password_panes_use_only_the_system_display_names(tmp_path):
    assert "密码" in backends._pane_titles(tmp_path / "missing")
    for tag, content in {
        "broken": b'<?xml version="1.0"?><plist><string>truncated',
        "fr": plistlib.dumps(
            {"CFBundleDisplayName": "Mots de passe", "AutoFill & Passwords": "Remplissage…", "other": "About"}
        ),
        "empty": plistlib.dumps({"CFBundleDisplayName": "…", "AutoFill & Passwords": 0}),
    }.items():
        folder = tmp_path / f"{tag}.lproj"
        folder.mkdir()
        (folder / "InfoPlist.strings").write_bytes(content)
    names = backends._pane_titles(tmp_path)
    assert {"motsdepasse", "remplissage", "passwords"} <= names and not {"", "about", "0"} & names


def test_window_owner_key_contains_only_pids_and_password_pane_flags(monkeypatch):
    rows = [
        {"pid": 5, "title": "Private note"},
        {"pid": 7, "title": " 密 碼…"},
        {"pid": 7},
        {"pid": 9, "title": "AutoFill & Passwords"},
        {"pid": 11, "title": "自动填充与密码"},
    ]
    q = SimpleNamespace(
        kCGWindowListOptionOnScreenOnly=1,
        kCGNullWindowID=0,
        kCGWindowOwnerPID="pid",
        kCGWindowName="title",
        CGWindowListCopyWindowInfo=lambda *_: rows,
    )
    monkeypatch.setitem(sys.modules, "Quartz", q)
    assert backends._window_owners() == {(5, False), (7, True), (7, False), (9, True), (11, True)}
    rows = None
    with pytest.raises(backends.CaptureError):
        backends._window_owners()


def test_screenshot_filter_always_excludes_password_managers(monkeypatch):
    from unittest.mock import MagicMock

    def app(bundle, name):
        return SimpleNamespace(bundleIdentifier=lambda: bundle, applicationName=lambda: name)

    sck = MagicMock()
    monkeypatch.setitem(sys.modules, "ScreenCaptureKit", sck)
    monkeypatch.setattr(backends, "_window_owners", lambda: frozenset({(4, True)}))
    capture = backends.SCKBackend(["com.example.Excluded"])
    private = [
        app("com.example.Excluded", "User choice"),
        app("com.apple.Passwords", "Renamed"),
        app("com.apple.Passwords-Settings.extension", "Renamed"),
        app("COM.AGILEBITS.ONEPASSWORD7", "Renamed"),
        app("com.apple.SecurityAgent", "System"),
        app("com.bitwarden.desktop", "Other"),
        app("com.markmcguill.strongbox.mac", "Renamed"),
        app("com.markmcguill.strongbox", "Renamed"),
        app("com.hicknhacksoftware.MacPass", "Renamed"),
        app("com.keepassium.mac", "Renamed"),
        app("com.keepassium.ios", "Renamed"),
        app(None, "Strongbox Pro"),
        app(None, "Mac-Pass"),
        app(None, "Proton Pass"),
        SimpleNamespace(bundleIdentifier=lambda: "com.apple.systempreferences", processID=lambda: 4),
    ]
    display = SimpleNamespace(displayID=lambda: 7)
    capture._content = lambda: SimpleNamespace(
        displays=lambda: [display], applications=lambda: [*private, app("com.apple.Safari", "Safari")]
    )
    capture._get_filter(SimpleNamespace(display_id=7))
    make = sck.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_
    make.assert_called_once_with(display, private, [])


@pytest.mark.parametrize("churn", [False, True])
def test_new_owner_during_capture_discards_the_image_and_refreshes_the_filter(monkeypatch, churn):
    from unittest.mock import MagicMock

    sck = MagicMock()
    monkeypatch.setitem(sys.modules, "ScreenCaptureKit", sck)
    monkeypatch.setattr(displays, "desktop_active", lambda: True)
    owners = {(1, False)}
    monkeypatch.setattr(backends, "_window_owners", lambda: frozenset(owners))
    decoded, images = [], []

    def grab(filt, cfg, callback):
        if len(images) == 1:
            owners.add((2, False))
        if churn and len(images) > 1:
            owners.add((3, False))
        images.append(len(images))
        callback(images[-1], None)

    sck.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_.side_effect = grab
    monkeypatch.setattr(backends, "_cgimage_to_pil", decoded.append)
    capture = backends.SCKBackend()
    display = SimpleNamespace(displayID=lambda: 7)
    vault = SimpleNamespace(bundleIdentifier=lambda: "com.apple.Passwords")
    capture._content = lambda: SimpleNamespace(
        displays=lambda: [display], applications=lambda: [vault] if (2, False) in owners else []
    )
    screen = DisplayGeometry(7, 0, 0, 16, 16)
    capture.grab(screen, 16)
    if churn:
        with pytest.raises(backends.CaptureError):
            capture.grab(screen, 16)
        assert decoded == [0] and len(images) == 3
    else:
        capture.grab(screen, 16)
        capture.grab(screen, 16)
        assert decoded == [0, 2, 3]
    make = sck.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_
    assert [args.args[1] for args in make.call_args_list] == [[], [vault]]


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
