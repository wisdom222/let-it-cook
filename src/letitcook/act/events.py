"""Command -> list of OS input events. Pure, so dry-run and tests see exactly
what live mode would post."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import pairwise

from ..commands import Command
from .keys import KEY_CODES, MODIFIER_FLAGS, MODIFIERS, flags_for
from .mapping import Mapping


@dataclass
class OSEvent:
    kind: str  # mouse_move | mouse_down | mouse_up | mouse_drag | key_down | key_up | scroll | unicode | sleep
    x: float | None = None
    y: float | None = None
    button: str = "left"
    click_state: int = 1
    keycode: int | None = None
    key: str | None = None
    flags: int = 0
    text: str | None = None
    dx: int = 0
    dy: int = 0
    ms: int = 0

    def describe(self) -> str:
        if self.kind in {"mouse_move", "mouse_down", "mouse_up", "mouse_drag"}:
            extra = f" {self.button}" if self.kind != "mouse_move" else ""
            cs = f" n={self.click_state}" if self.kind in {"mouse_down", "mouse_up"} and self.click_state > 1 else ""
            fl = f" flags=0x{self.flags:x}" if self.flags else ""
            where = "cursor" if self.x is None or self.y is None else f"{self.x:.1f},{self.y:.1f}"
            return f"{self.kind}({where}){extra}{cs}{fl}"
        if self.kind in {"key_down", "key_up"}:
            fl = f" flags=0x{self.flags:x}" if self.flags else ""
            return f"{self.kind}({self.key}=0x{self.keycode:02x}){fl}"
        if self.kind == "scroll":
            return f"scroll({self.x:.1f},{self.y:.1f} dx={self.dx} dy={self.dy})"
        if self.kind == "unicode":
            return f"unicode({len(self.text or '')} chars)"
        if self.kind == "sleep":
            return f"sleep({self.ms}ms)"
        return self.kind


@dataclass
class HeldState:
    keys: list[str] = field(default_factory=list)  # in press order
    button: str | None = None

    @property
    def flags(self) -> int:
        return flags_for(self.keys)

    def describe(self) -> str:
        parts = list(self.keys)
        if self.button:
            parts.append(f"mouse:{self.button}")
        return ", ".join(parts) if parts else "none"


# Pixels per scroll "line" in the screenshot space the model sees.
SCROLL_PX_PER_LINE = 40
TYPE_CHUNK = 20  # CGEventKeyboardSetUnicodeString handles up to 20 UTF-16 units


def _type_chunks(text: str):
    # Plain ASCII, Han and common CJK punctuation need one unit each.
    if len(text) <= TYPE_CHUNK // 2 or re.fullmatch(r"[\x20-\x7e\u3000-\u301f\u3400-\u9fff\uff01-\uff5e]*", text):
        for i in range(0, len(text), TYPE_CHUNK):
            yield text[i : i + TYPE_CHUNK]
        return
    raw = text.encode("utf-16-le")
    size, breaks = len(raw) // 2, [0]
    if size > TYPE_CHUNK:
        from Foundation import NSRegularExpression

        # Match the Mac client's extended graphemes in UTF-16 coordinates.
        glyphs, _ = NSRegularExpression.regularExpressionWithPattern_options_error_(r"\X", 0, None)
        for match in glyphs.matchesInString_options_range_(text, 0, (0, size)):
            pos, length = match.range()
            if pos + length - breaks[-1] > TYPE_CHUNK:
                breaks.append(pos)
    breaks.append(size)
    for start, stop in pairwise(breaks):
        while start < stop:
            end = min(stop, start + TYPE_CHUNK)
            if end < stop and 0xDC <= raw[2 * end + 1] <= 0xDF:  # oversized glyph, keep surrogate pairs intact
                end -= 1
            yield raw[2 * start : 2 * end].decode("utf-16-le")
            start = end


def _lines(delta: int) -> int:
    """Quartz uses the opposite direction. Round ties away from zero like Swift."""
    if not delta:
        return 0
    count = max(1, (abs(delta) + SCROLL_PX_PER_LINE // 2) // SCROLL_PX_PER_LINE)
    return -count if delta > 0 else count


def plan_events(cmd: Command, mapping: Mapping | None, held: HeldState) -> list[OSEvent]:
    """Translate one command. Mutates `held` for hold/release."""
    a = cmd.args
    f = held.flags
    v = cmd.verb
    if v in {"move", "click", "double", "scroll", "drag"} and mapping is None:
        raise ValueError("pointer command without a frame mapping")

    if v == "move":
        x, y = mapping.to_global(a["x"], a["y"])
        if held.button:  # moving with a held button is a drag
            return [OSEvent("mouse_drag", x, y, button=held.button, flags=f)]
        return [OSEvent("mouse_move", x, y, flags=f)]

    if v in {"click", "double"}:
        x, y = mapping.to_global(a["x"], a["y"])
        button = a.get("button", "left")
        count = 2 if v == "double" else a.get("count", 1)
        evs = [OSEvent("mouse_move", x, y, flags=f)]
        for n in range(1, count + 1):
            evs.append(OSEvent("mouse_down", x, y, button=button, click_state=n, flags=f))
            evs.append(OSEvent("mouse_up", x, y, button=button, click_state=n, flags=f))
        return evs

    if v == "drag":
        x1, y1 = mapping.to_global(a["x1"], a["y1"])
        x2, y2 = mapping.to_global(a["x2"], a["y2"])
        evs = [OSEvent("mouse_move", x1, y1, flags=f), OSEvent("mouse_down", x1, y1, flags=f), OSEvent("sleep", ms=50)]
        steps = 8
        for i in range(1, steps + 1):
            evs.append(OSEvent("mouse_drag", x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps, flags=f))
            evs.append(OSEvent("sleep", ms=12))
        evs.append(OSEvent("mouse_up", x2, y2, flags=f))
        return evs

    if v == "scroll":
        x, y = mapping.to_global(a["x"], a["y"])
        scroll = OSEvent("scroll", x, y, dx=_lines(a["dx"]), dy=_lines(a["dy"]), flags=f)
        return [OSEvent("mouse_move", x, y, flags=f), scroll]

    if v == "type":
        return [OSEvent("unicode", text=chunk, flags=f) for chunk in _type_chunks(a["text"])]

    if v == "press":
        keys = a["keys"]
        mods = [k for k in keys if k in MODIFIERS and k not in held.keys]
        evs = []
        acc = f
        for m in mods:
            acc |= MODIFIER_FLAGS[m]
            evs.append(OSEvent("key_down", keycode=KEY_CODES[m], key=m, flags=acc))
        for k in keys:
            if k not in MODIFIERS:
                evs.append(OSEvent("key_down", keycode=KEY_CODES[k], key=k, flags=acc))
                if k not in held.keys:
                    evs.append(OSEvent("key_up", keycode=KEY_CODES[k], key=k, flags=acc))
        for m in reversed(mods):
            acc &= ~MODIFIER_FLAGS[m] | f
            evs.append(OSEvent("key_up", keycode=KEY_CODES[m], key=m, flags=acc))
        return evs

    if v == "hold" and a["key"] == "mouse":
        if held.button:
            return []
        held.button = a.get("button", "left")
        return [OSEvent("mouse_down", button=held.button, flags=f)]

    if v == "release" and a["key"] == "mouse":
        if not held.button:
            return []
        button, held.button = held.button, None
        return [OSEvent("mouse_up", button=button, flags=f)]

    if v == "hold":
        k = a["key"]
        if k in held.keys:
            return []
        held.keys.append(k)
        return [OSEvent("key_down", keycode=KEY_CODES[k], key=k, flags=held.flags)]

    if v == "release":
        k = a["key"]
        if k == "all":
            return release_all(held)
        if k not in held.keys:
            return []
        held.keys.remove(k)
        return [OSEvent("key_up", keycode=KEY_CODES[k], key=k, flags=held.flags)]

    if v == "wait":
        return [OSEvent("sleep", ms=a["ms"])]

    return []  # say, done, note, task, inspect: no OS input


def release_all(held: HeldState) -> list[OSEvent]:
    evs = []
    if held.button:
        evs.append(OSEvent("mouse_up", button=held.button))
        held.button = None
    while held.keys:
        k = held.keys.pop()
        evs.append(OSEvent("key_up", keycode=KEY_CODES[k], key=k, flags=held.flags))
    return evs
