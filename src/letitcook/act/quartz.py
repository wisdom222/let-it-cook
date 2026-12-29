"""Live input injection with Quartz CGEvent. Only used with --live.

Every event we post carries OUR_TAG in kCGEventSourceUserData so the
listen-only tap in `interrupt.py` can tell agent input from user input.
"""

from __future__ import annotations

import time

from ..capture.displays import require_desktop
from .events import OSEvent
from .keys import KEY_CODES, MODIFIER_FLAGS, UnavailableKey, restricted_chord

OUR_TAG = 0x05C7D1FE  # "letitcook" marker in kCGEventSourceUserData


class QuartzBackend:
    name = "quartz"

    def __init__(self) -> None:
        import Quartz as Q

        self.Q = Q
        self.source = Q.CGEventSourceCreate(Q.kCGEventSourceStateHIDSystemState)
        # Let our events through even right after real user input.
        Q.CGEventSourceSetLocalEventsSuppressionInterval(self.source, 0.0)
        self.buttons_down: set[str] = set()
        self.down_strokes: dict[str, tuple[int, int]] = {}

    def _tag(self, ev) -> None:
        self.Q.CGEventSetIntegerValueField(ev, self.Q.kCGEventSourceUserData, OUR_TAG)

    def _post(self, ev, flags: int, *, release: bool = False) -> None:
        Q = self.Q
        Q.CGEventSetFlags(ev, flags)
        self._tag(ev)
        if not release:
            require_desktop()
        Q.CGEventPost(Q.kCGHIDEventTap, ev)

    def _cursor(self) -> tuple[float, float]:
        p = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return p.x, p.y

    def _mouse_types(self, button: str):
        Q = self.Q
        return {
            "left": (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGEventLeftMouseDragged, Q.kCGMouseButtonLeft),
            "right": (
                Q.kCGEventRightMouseDown,
                Q.kCGEventRightMouseUp,
                Q.kCGEventRightMouseDragged,
                Q.kCGMouseButtonRight,
            ),
            "middle": (
                Q.kCGEventOtherMouseDown,
                Q.kCGEventOtherMouseUp,
                Q.kCGEventOtherMouseDragged,
                Q.kCGMouseButtonCenter,
            ),
        }[button]

    def _probe_char(self, code: int, flags: int) -> str:
        """The character `code` types with `flags` on the active layout (never posted)."""
        from AppKit import NSEvent, NSEventTypeKeyDown

        probe = self.Q.CGEventCreateKeyboardEvent(self.source, code, True)
        self.Q.CGEventSetFlags(probe, flags)
        event = NSEvent.eventWithCGEvent_(probe)
        if not event or event.type() != NSEventTypeKeyDown:
            return ""
        return (event.characters() or "").lower()

    def character_stroke(self, key: str, flags: int = 0) -> tuple[int, int]:
        """Probe the active Command or typing layer. Never post the probe."""
        cmd = flags & MODIFIER_FLAGS["cmd"]
        # One verified probe on common layouts. No sampled fingerprint that can miss a change.
        preferred = KEY_CODES.get(key)
        shift, option = MODIFIER_FLAGS["shift"], MODIFIER_FLAGS["option"]
        if preferred is not None:
            base = self._probe_char(preferred, cmd)
            if base == key:
                return preferred, 0
            if key == "+" and base == "=":
                shifted = self._probe_char(preferred, cmd | shift)
                if shifted == key or (
                    shifted == self._probe_char(preferred, 0) == base and self._probe_char(preferred, shift) == key
                ):
                    return preferred, shift
        for layer in (0, shift, option, shift | option):
            for code in (*range(51), 93, 94):  # main keyboard and JIS punctuation, never the keypad
                if self._probe_char(code, cmd | layer) == key:
                    return code, layer
        if cmd:
            # Some layouts suppress Shift under Command, including US Command-plus.
            code, extra = self.character_stroke(key)
            base = self._probe_char(code, 0)
            if base and extra == shift and base == self._probe_char(code, cmd) == self._probe_char(code, cmd | shift):
                return code, extra
        raise UnavailableKey("unavailable key in active layout")

    def post(self, e: OSEvent) -> None:
        Q = self.Q
        if e.kind == "sleep":
            time.sleep(e.ms / 1000.0)
            return
        if e.kind in {"mouse_move", "mouse_down", "mouse_up", "mouse_drag"}:
            x, y = (e.x, e.y) if e.x is not None else self._cursor()
            down_t, up_t, drag_t, btn = self._mouse_types(e.button)
            if e.kind == "mouse_move":
                etype = drag_t if self.buttons_down else Q.kCGEventMouseMoved
            elif e.kind == "mouse_down":
                etype = down_t
            elif e.kind == "mouse_up":
                etype = up_t
            else:
                etype = drag_t
            ev = Q.CGEventCreateMouseEvent(self.source, etype, (x, y), btn)
            if e.kind in {"mouse_down", "mouse_up"}:
                Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, e.click_state)
            self._post(ev, e.flags, release=e.kind == "mouse_up")
            if e.kind == "mouse_down":
                self.buttons_down.add(e.button)
            elif e.kind == "mouse_up":
                self.buttons_down.discard(e.button)
            return
        if e.kind in {"key_down", "key_up"}:
            down = e.kind == "key_down"
            # A key goes up with the code and layer flags it went down with,
            # even if the layout changed while it was held.
            held = self.down_strokes.get(e.key)
            if down or held is None:
                code, extra = self.character_stroke(e.key, e.flags) if len(e.key) == 1 else (e.keycode, 0)
                if held and held != (code, extra):
                    raise UnavailableKey("keyboard layout changed")
                remapped = code != e.keycode or bool(extra & ~e.flags)
                if down and restricted_chord([e.key], remapped, flags=e.flags, stroke=(code, extra)):
                    raise UnavailableKey("system chord refused for this keyboard layout")
            else:
                code, extra = held
            ev = Q.CGEventCreateKeyboardEvent(self.source, code, down)
            self._post(ev, e.flags | extra, release=not down)
            if down:
                self.down_strokes[e.key] = code, extra
            else:
                self.down_strokes.pop(e.key, None)
            return
        if e.kind == "unicode":
            units = len(e.text.encode("utf-16-le")) // 2
            for down in (True, False):
                ev = Q.CGEventCreateKeyboardEvent(self.source, 0, down)
                Q.CGEventKeyboardSetUnicodeString(ev, units, e.text)
                self._post(ev, e.flags, release=not down)
            time.sleep(0.004)
            return
        if e.kind == "scroll":
            ev = Q.CGEventCreateScrollWheelEvent(self.source, Q.kCGScrollEventUnitLine, 2, e.dy, e.dx)
            self._post(ev, e.flags)
            return
        raise ValueError(f"unknown event kind {e.kind}")


class DryRunBackend:
    """Records events instead of posting them. Injects nothing."""

    name = "dry-run"

    def __init__(self) -> None:
        self.posted: list[OSEvent] = []

    def post(self, e: OSEvent) -> None:
        self.posted.append(e)
