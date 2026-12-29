"""Drive the standalone planner with generated frames and a recording backend."""

import asyncio
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from letitcook import cli, providers
from letitcook.act import backend
from letitcook.act.quartz import DryRunBackend
from letitcook.capture import backends, displays
from letitcook.config import Config
from letitcook.providers.fake import FakeProvider
from letitcook.telemetry import read_run
from letitcook.types import DisplayGeometry


@pytest.fixture(autouse=True)
def synthetic_login(monkeypatch):
    monkeypatch.setattr(displays, "desktop_active", lambda: True)


@pytest.mark.parametrize("provider_timeout", [False, True])
def test_cli_time_limit_covers_silence_with_a_key_held(tmp_path, monkeypatch, capsys, provider_timeout):
    recorder, closed = DryRunBackend(), asyncio.Event()

    async def stream(*args, **kwargs):
        try:
            yield "hold shift\n"
            while not recorder.posted:
                await asyncio.sleep(0)
            if provider_timeout:
                raise TimeoutError("model timeout")
            await asyncio.Future()
        finally:
            closed.set()

    fake = SimpleNamespace(name="synthetic", grab=lambda *_: Image.new("RGB", (64, 48)))
    monkeypatch.setattr(displays, "pick_display", lambda _: DisplayGeometry(1, 0, 0, 64, 48))
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))
    monkeypatch.setattr(backends, "make_backend", lambda *_: fake)
    monkeypatch.setattr(backend, "make_input_backend", lambda live: recorder)
    monkeypatch.setattr(FakeProvider, "stream", stream)
    cfg = Config(provider="fake", decider="local", max_seconds=0.25, data_dir=str(tmp_path), runs_dir=str(tmp_path))
    args = cli.build_parser().parse_args(["run", "--accept-whole-screen", "--no-tap", "--text", "test"])
    assert asyncio.run(asyncio.wait_for(cli._run_async(args, cfg), 2)) == 1
    status = "error" if provider_timeout else "timeout"
    assert closed.is_set() and f"result: {status}" in capsys.readouterr().out
    assert [(e.kind, e.key) for e in recorder.posted] == [("key_down", "shift"), ("key_up", "shift")]
    log = read_run(next(tmp_path.glob("*.jsonl")))
    assert [e["status"] for e in log if e["type"] == "run_done"] == [status]
    assert not any(t.name == "letitcook-capture" for t in threading.enumerate())


@pytest.mark.parametrize("source", ["voice", "planner"])
@pytest.mark.parametrize("stop", ["desktop", "escape", "capture"])
def test_cli_stop_cancels_silent_microphone_and_stalled_planner(tmp_path, monkeypatch, capsys, source, stop):
    from letitcook import audio
    from letitcook.act.interrupt import ESC_KEYCODE, UserInputMonitor

    running, closed, first = threading.Event(), threading.Event(), threading.Event()
    monitor = []

    def grab(*_):
        if first.is_set() and running.is_set() and stop == "capture":
            raise OSError("display lost")
        first.set()
        return Image.new("RGB", (64, 48))

    async def stalled(*args, **kw):
        running.set()
        if stop == "escape":
            for _ in range(2):
                monitor[0].handle("key_down", ESC_KEYCODE, False)
        try:
            await asyncio.Future()
        finally:
            closed.set()
        yield

    monkeypatch.setattr(displays, "desktop_active", lambda: not (running.is_set() and stop == "desktop"))
    monkeypatch.setattr(displays, "pick_display", lambda _: DisplayGeometry(1, 0, 0, 64, 48))
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))
    monkeypatch.setattr(backends, "make_backend", lambda *_: SimpleNamespace(name="synthetic", grab=grab))
    monkeypatch.setattr(UserInputMonitor, "start", lambda self: monitor.append(self) or self)
    monkeypatch.setattr(audio, "mic_chunks", stalled)
    monkeypatch.setattr(FakeProvider, "stream", stalled)
    cfg = Config(
        provider="fake:demo", decider="local", stt="fake:word", fps=50, runs_dir=str(tmp_path), data_dir=str(tmp_path)
    )
    args = cli.build_parser().parse_args(
        ["run", "--accept-whole-screen", *(["--voice"] if source == "voice" else ["--text", "fixture"])]
    )

    async def run():
        return await asyncio.wait_for(cli._run_async(args, cfg), 1.5)

    assert asyncio.run(run()) == 1
    assert running.is_set() and closed.is_set()
    assert "KILL SWITCH" in capsys.readouterr().out
    assert monitor[0]._stopped.is_set()
    assert not any(t.name == "letitcook-capture" for t in threading.enumerate())
    log = read_run(next(tmp_path.glob("*.jsonl")))
    assert [e["status"] for e in log if e["type"] == "run_done"] == ["stopped"]


def test_startup_failure_does_not_leave_a_display_worker_or_log_open(monkeypatch, tmp_path):
    from unittest.mock import Mock

    from letitcook.capture.capturer import Capturer

    display = DisplayGeometry(1, 0, 0, 64, 48)
    log = Mock()
    captures = []
    monkeypatch.setattr("letitcook.telemetry.Telemetry", log)
    monkeypatch.setattr(displays, "pick_display", lambda _: display)
    monkeypatch.setattr(backends, "make_backend", lambda *_: SimpleNamespace(name="synthetic"))
    monkeypatch.setattr(Capturer, "start", lambda self: captures.append(self))
    monkeypatch.setattr("letitcook.tasks.TaskStore", Mock(side_effect=OSError("no storage")))
    args = cli.build_parser().parse_args(["run", "--accept-whole-screen", "--text", "test", "--no-tap"])
    with pytest.raises(OSError, match="no storage"):
        asyncio.run(cli._run_async(args, Config(provider="fake", decider="local", data_dir=str(tmp_path))))
    assert captures == []  # storage must be ready before capture starts
    log.return_value.close.assert_called_once_with()


def test_local_control_cannot_reuse_a_frame_across_a_capture_error(monkeypatch, tmp_path):
    from letitcook.server.session import Session

    display = DisplayGeometry(1, 0, 0, 64, 48)
    lose, resume, lost = threading.Event(), threading.Event(), threading.Event()

    def grab(*_):
        if lose.is_set() and not resume.is_set():
            lost.set()
            raise OSError("display unavailable")
        return Image.new("RGB", (64, 48))

    monkeypatch.setattr(displays, "pick_display", lambda _: display)
    monkeypatch.setattr(backends, "make_backend", lambda *_: SimpleNamespace(name="synthetic", grab=grab))

    async def run():
        s = Session(Config(provider="fake", decider="local", data_dir=str(tmp_path), fps=60, heartbeat_s=60))
        try:
            seen = await s.call("observe")
            lose.set()
            assert await asyncio.to_thread(lost.wait, 1)
            await asyncio.sleep(0.06)
            assert s.ring.visible() is None
            pending = asyncio.create_task(s.call("observe"))
            await asyncio.sleep(0.06)
            assert not pending.done()
            resume.set()
            current = await asyncio.wait_for(pending, 1)
            assert current["seq"] > seen["seq"] and current["jpeg"] == seen["jpeg"]
            assert len(s.ring.latest(8)) == 1
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("detected", ["capture", "request"])
def test_mac_lock_expires_local_capture_until_a_new_request(monkeypatch, tmp_path, detected):
    from letitcook.server.session import Session

    locked = threading.Event()
    monkeypatch.setattr(displays, "desktop_active", lambda: not locked.is_set())
    monkeypatch.setattr(displays, "pick_display", lambda _: DisplayGeometry(1, 0, 0, 64, 48))

    def grab(*_):
        displays.require_desktop()
        return Image.new("RGB", (64, 48))

    monkeypatch.setattr(backends, "make_backend", lambda *_: SimpleNamespace(name="synthetic", grab=grab))

    async def run():
        s = Session(
            Config(provider="fake", decider="local", data_dir=str(tmp_path), fps=60 if detected == "capture" else 0.1)
        )
        try:
            seen = await s.call("observe")
            s.job = asyncio.create_task(asyncio.sleep(60))
            locked.set()
            if detected == "request":
                with pytest.raises(ValueError, match="Mac inactive"):
                    await s.call("observe")
            async with asyncio.timeout(1):
                while s.capture or not s.job.done():
                    await asyncio.sleep(0.005)
            assert s.job.cancelled() and s.ring.visible() is None
            locked.clear()
            await asyncio.sleep(0.05)
            assert s.capture is None and s.ring.visible() is None
            current = await asyncio.wait_for(s.call("observe"), 1)
            assert current["seq"] > seen["seq"] and current["jpeg"] == seen["jpeg"]
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("when", ["startup", "between turns", "during turn", "input monitor"])
def test_capture_or_input_monitor_loss(monkeypatch, tmp_path, capsys, when):
    display = DisplayGeometry(1, 0, 0, 64, 48)
    provider = FakeProvider()
    turns = []
    held = threading.Event()
    retried = threading.Event()
    attempts = failures = 0

    class Recorder(DryRunBackend):
        def post(self, event):
            super().post(event)
            if event.kind == "key_down":
                held.set()

    recorder = Recorder()
    monitors = []

    def listen(monitor):
        monitor._ready.set()
        monitors.append(monitor)
        return monitor

    monkeypatch.setattr("letitcook.act.interrupt.UserInputMonitor.start", listen)

    def grab(*_):
        nonlocal attempts, failures
        attempts += 1
        if when == "startup" and attempts == 1:
            raise OSError("starting")
        if held.is_set():
            if when == "input monitor":
                monitors[0]._unavailable()
                return Image.new("RGB", (64, 48))
            failures += 1
            if failures > 1:
                retried.set()
            raise OSError("display lost")
        return Image.new("RGB", (64, 48))

    async def stream(*args, images, **kwargs):
        turns.append(images[-1].seq)
        if len(turns) == 1 and when != "startup":
            yield "hold shift\n"
            # If capture blindly retries, let the model try the stale click.
            async with asyncio.timeout(2):
                while len(recorder.posted) < 2 and not retried.is_set():
                    await asyncio.sleep(0.005)
            if when == "between turns":
                return
        yield 'click 10 10\ndone "ok"\n'

    provider.stream = stream
    monkeypatch.setattr(providers, "get_provider", lambda *_: provider)
    monkeypatch.setattr(backend, "make_input_backend", lambda live: recorder)
    monkeypatch.setattr(displays, "pick_display", lambda _: display)
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))
    monkeypatch.setattr(backends, "make_backend", lambda *_: SimpleNamespace(name="fake", grab=grab))
    cfg = Config(provider="fake:demo", decider="local", fps=100, runs_dir=str(tmp_path), data_dir=str(tmp_path))
    monkeypatch.setattr(cli, "load_config", lambda *_: cfg)
    rc = cli.main(["run", "--accept-whole-screen", "--text", "test"])
    output = capsys.readouterr().out
    assert turns == [1]
    if when == "startup":
        assert rc == 0 and "result: done" in output
        assert any(e.kind == "mouse_down" for e in recorder.posted)
    else:
        reason = "input monitor disconnected" if when == "input monitor" else "screen capture failed"
        assert rc == 1 and reason in output
        assert failures == (0 if when == "input monitor" else 1)
        assert [(e.kind, e.key) for e in recorder.posted] == [("key_down", "shift"), ("key_up", "shift")]
        log = read_run(next(tmp_path.glob("*.jsonl")))
        assert [e["status"] for e in log if e["type"] == "run_done"] == ["stopped"]
