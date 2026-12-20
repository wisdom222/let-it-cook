"""Control the tap's lifecycle without installing an input monitor."""

import sys
import threading
from unittest.mock import MagicMock

import pytest

from letitcook.act.interrupt import UserInputMonitor
from letitcook.safety.killswitch import KillSwitch


@pytest.fixture
def tap(monkeypatch):
    q = MagicMock()
    monkeypatch.setitem(sys.modules, "Quartz", q)
    q.CGEventMaskBit.return_value = 1
    q.CGEventTapIsEnabled.return_value = True
    stopped = threading.Event()

    def run():
        if q.CFRunLoopPerformBlock.called:
            q.CFRunLoopPerformBlock.call_args.args[-1]()
        stopped.wait(2)

    q.CFRunLoopRun.side_effect = run
    q.CFRunLoopStop.side_effect = lambda _: stopped.set()
    monitor = UserInputMonitor(KillSwitch())
    yield monitor, q
    stopped.set()
    monitor.stop()
    monitor._thread.join(1)
    assert not monitor._thread.is_alive()


def test_timeout_discards_a_late_tap_without_starting_its_loop(tap, monkeypatch):
    monitor, q = tap
    resume = threading.Event()
    q.CGEventTapCreate.side_effect = lambda *_: resume.wait(2) and object()
    monkeypatch.setattr(monitor._ready, "wait", lambda _: False)
    monitor.start()
    assert "timed out" in monitor.error
    resume.set()
    monitor._thread.join(0.5)
    assert not monitor._thread.is_alive()
    q.CGEventTapEnable.assert_not_called()
    q.CFRunLoopRun.assert_not_called()
    q.CFMachPortInvalidate.assert_called_once()


def test_a_disabled_monitor_never_becomes_ready(tap):
    monitor, q = tap
    q.CGEventTapIsEnabled.return_value = False
    monitor.start()
    assert monitor.error
    q.CFRunLoopRun.assert_not_called()
    q.CFMachPortInvalidate.assert_called_once()


def test_losing_the_tap_while_running_trips_the_stop(tap):
    monitor, q = tap
    monitor.on_kill = MagicMock()
    monitor.start()
    assert not monitor.error and not monitor.killswitch.stopped
    callback = q.CGEventTapCreate.call_args.args[-2]
    callback(None, q.kCGEventTapDisabledByTimeout, None, None)
    assert not monitor.killswitch.stopped
    q.CGEventTapIsEnabled.return_value = False
    callback(None, q.kCGEventTapDisabledByUserInput, None, None)
    assert monitor.killswitch.stopped
    monitor._thread.join(0.5)
    assert not monitor._thread.is_alive()
    monitor.on_kill.assert_called_once_with()
    assert monitor.killswitch.reason == monitor.error == "input monitor disconnected"


def test_a_dead_run_loop_cannot_resume_from_a_late_callback(tap):
    monitor, q = tap
    monitor.start()
    q.CFRunLoopStop(monitor._loop)
    monitor._thread.join(0.5)
    assert monitor.killswitch.stopped
    q.CGEventTapEnable.reset_mock()
    q.CGEventTapCreate.call_args.args[-2](None, q.kCGEventTapDisabledByTimeout, None, None)
    q.CGEventTapEnable.assert_not_called()
    assert monitor.start().error


def test_normal_close_suppresses_late_events_and_reactivation(tap):
    monitor, q = tap
    monitor.start()
    callback = q.CGEventTapCreate.call_args.args[-2]
    monitor.stop()
    monitor._thread.join(0.5)
    assert not monitor._thread.is_alive() and not monitor.killswitch.stopped
    q.CGEventTapEnable.reset_mock()
    callback(None, q.kCGEventTapDisabledByTimeout, None, None)
    callback(None, q.kCGEventKeyDown, None, None)
    q.CGEventTapEnable.assert_not_called()
    assert not monitor.user_events
    q.CFMachPortInvalidate.assert_called_once()
    assert monitor.start().error


def test_live_requires_an_input_monitor_before_confirmation_or_capture(monkeypatch, capsys):
    from letitcook import cli

    monkeypatch.setattr(cli, "_run_async", lambda *_: pytest.fail("must not open any devices"))
    rc = cli.main(["run", "--text", "test", "--live", "--yes-live", "--no-tap", "--provider", "openai:test"])
    assert rc == 2 and "input monitor" in capsys.readouterr().out
