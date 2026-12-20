"""Listen-only OS input monitor: real user input interrupts the agent, Esc x2 kills.

A listen-only CGEvent tap observes input without blocking events. Our own
injected events carry OUR_TAG and are ignored. On macOS the tap needs Input
Monitoring permission. Live input requires a working tap throughout the run.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from ..safety.killswitch import KillSwitch
from .quartz import OUR_TAG

ESC_KEYCODE = 53


class UserInputMonitor:
    def __init__(
        self,
        killswitch: KillSwitch,
        # (kind, keycode, at): `at` is the event's time.monotonic.
        on_user_input: Callable[[str, int | None, float], None] | None = None,
        on_kill: Callable[[], None] | None = None,
    ):
        self.killswitch = killswitch
        self.on_user_input = on_user_input
        self.on_kill = on_kill
        self.last_user_input: float | None = None  # time.monotonic
        self.user_events = 0
        self.error: str | None = None
        self._loop = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stopped = threading.Event()

    # Exposed for tests: feed a synthetic event description.
    def handle(self, kind: str, keycode: int | None, tagged: bool, now: float | None = None) -> None:
        if tagged or self._stopped.is_set():
            return
        now = time.monotonic() if now is None else now
        if kind == "key_down" and keycode == ESC_KEYCODE:
            if self.killswitch.on_escape(now) and self.on_kill:
                self.on_kill()
                return
        self.last_user_input = now
        self.user_events += 1
        if self.on_user_input:
            # The event's own time, not when its callback runs: the brain
            # judges a confirmation's answer keys by it (Brain._answers_prompt).
            self.on_user_input(kind, keycode, now)

    def idle_for(self) -> float:
        if self.last_user_input is None:
            return float("inf")
        return time.monotonic() - self.last_user_input

    def _unavailable(self) -> None:
        if self._stopped.is_set():
            return
        self.error = self.error or "input monitor disconnected"
        self.stop()
        if self._ready.is_set():
            self.killswitch.trigger(self.error)
            if self.on_kill:
                self.on_kill()

    def _run(self) -> None:
        try:
            import Quartz as Q

            self._listen(Q)
        except Exception:
            self.error = self.error or "input monitor unavailable"
        finally:
            self._unavailable()
            self._ready.set()

    def _listen(self, Q):
        kinds = {
            Q.kCGEventKeyDown: "key_down",
            Q.kCGEventLeftMouseDown: "mouse_down",
            Q.kCGEventRightMouseDown: "mouse_down",
            Q.kCGEventOtherMouseDown: "mouse_down",
            Q.kCGEventScrollWheel: "scroll",
            Q.kCGEventMouseMoved: "mouse_move",
            Q.kCGEventLeftMouseDragged: "mouse_drag",
            Q.kCGEventRightMouseDragged: "mouse_drag",
            Q.kCGEventOtherMouseDragged: "mouse_drag",
        }
        mask = sum(Q.CGEventMaskBit(t) for t in kinds)

        def enable():
            Q.CGEventTapEnable(tap, True)
            return Q.CGEventTapIsEnabled(tap)

        def callback(proxy, etype, event, refcon):
            if self._stopped.is_set():
                return event
            try:
                if etype in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
                    if not enable():
                        self._unavailable()
                elif kind := kinds.get(etype):
                    tagged = Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData) == OUR_TAG
                    code = (
                        Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode) if kind == "key_down" else None
                    )
                    self.handle(kind, code, tagged)
            except Exception:
                self._unavailable()
            return event

        tap = Q.CGEventTapCreate(
            Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly, mask, callback, None
        )
        if tap is None:
            self.error = "could not create event tap (grant Input Monitoring to your terminal app)"
            return
        try:
            if self._stopped.is_set():
                return
            src = Q.CFMachPortCreateRunLoopSource(None, tap, 0)
            self._loop = Q.CFRunLoopGetCurrent()
            Q.CFRunLoopAddSource(self._loop, src, Q.kCFRunLoopCommonModes)
            if not enable():
                self.error = "could not enable the input monitor"
                return

            # A stop just before CFRunLoopRun would otherwise be lost.
            def started():
                if self._stopped.is_set():
                    Q.CFRunLoopStop(self._loop)
                else:
                    self._ready.set()

            Q.CFRunLoopPerformBlock(self._loop, Q.kCFRunLoopDefaultMode, started)
            Q.CFRunLoopRun()
        finally:
            self._loop = None
            Q.CFMachPortInvalidate(tap)
            tap = None

    def start(self) -> "UserInputMonitor":
        if self._stopped.is_set():
            self.error = self.error or "input monitor stopped"
            return self
        if not self._thread:
            self._thread = threading.Thread(target=self._run, name="letitcook-input-tap", daemon=True)
            self._thread.start()
        if not self._ready.wait(2.0):
            self.error = "input monitor startup timed out"
            self.stop()
        elif self._stopped.is_set():
            self.error = self.error or "input monitor stopped"
        return self

    def stop(self) -> None:
        self._stopped.set()
        if (loop := self._loop) is not None:
            import Quartz as Q

            Q.CFRunLoopStop(loop)
