"""Accessibility element tables from the client (`ax.elements`, PROTOCOL.md).

The client reads the target app's accessibility tree into a numbered table
(id, role, name, value, enabled, rect in the frame's pixels) and pushes it
when it changes. The planner gets it next to the screenshot and may act on an
element by id (`press #12`, `type #7 "Jev"`, `focus #3`) instead of guessing
pixels. The client re-reads the element before acting and refuses with
`stale_target` when its role, name or frame changed since the table.

Privacy: tables are accepted only from a client that limits capture and input
to one target app; the client reads only that app's process. Elements whose
centre is outside the frame are dropped here as well, so nothing the
screenshot does not show reaches a model through the table.
"""

from __future__ import annotations

import asyncio
import time
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import islice
from typing import Any

from .capture.gate import same_crop
from .commands import element_name, element_role, px_to_grid, quote
from .types import Frame

MAX_ELEMENTS = 150  # what the prompt may carry; the client sends at most this many
MAX_WIRE_ELEMENTS = 300  # a table longer than this is refused outright
MAX_TEXT = 200
PROMPT_VALUE_CHARS = 60
# help: the AX help text (tooltip); ancestor: the nearest named ancestor of an
# element without a name of its own; dialog: the title and text of the dialog,
# sheet or alert around it. The safety gate reads all three.
TEXT_KEYS = ("title", "label", "placeholder", "id", "value", "help", "ancestor", "dialog")
# layer: the open menu, popover, sheet or dialog an element sits in. The
# client lists those elements first; the prompt marks them, so the model
# targets what is on top instead of a control behind it with the same name.
LAYERS = ("menu", "popover", "sheet", "dialog")
# Keep single-line fields explicit. Return in a text area or document can submit a message.
AX_SINGLE_LINE = {"AXTextField", "AXSearchField", "AXComboBox"}
AX_TEXT_ROLES = AX_SINGLE_LINE | {"AXTextArea"}
SINGLE_LINE_ROLES = AX_SINGLE_LINE | {"field", "combobox"}
TEXT_ROLES = SINGLE_LINE_ROLES | {"AXTextArea"}
BUTTON_ROLES = {
    "AXButton",
    "AXCheckBox",
    "AXRadioButton",
    "AXMenuItem",
    "AXMenuButton",
    "AXPopUpButton",
    "AXLink",
    "AXTab",
}
ACTIONABLE = (
    AX_TEXT_ROLES
    | BUTTON_ROLES
    | {"AXDisclosureTriangle", "AXCell", "AXRow", "AXSlider", "AXIncrementor", "AXColorWell"}
)


def _printable_chars(text: str) -> Iterator[str]:
    for ch in text:
        if ch.isprintable():
            yield ch
        elif unicodedata.category(ch) != "Cf":
            yield " "


def _clean_text(v: Any) -> str | None:
    """One line of printable text, capped; None when empty or not a string.
    Format characters (zero-width space and joiners, soft hyphen, direction
    marks) are dropped rather than spaced, so "Se\u200bnd" reads as Send for
    the safety gate instead of "Se nd"."""
    if not isinstance(v, str):
        return None
    # Format characters are never printable. A printable label still needs
    # its spaces collapsed before applying the length cap.
    if not v.isprintable():
        v = "".join(_printable_chars(v))
    return " ".join(v.split())[:MAX_TEXT] or None


def _int(v: Any) -> int | None:
    return v if type(v) is int and -(2**31) <= v < 2**31 else None


def _hit_order(item):
    n, el = item
    return not el.get("layer"), el["role"] not in ACTIONABLE, el["w"] * el["h"], n


@dataclass
class ElementTable:
    table: str  # the client's id for this table; element commands carry it back
    frame_seq: int
    width: int  # the frame size the rects are in
    height: int
    elements: dict[int, dict]
    truncated: bool = False
    t: float = field(default_factory=time.monotonic)
    after_search: str | None = None
    read_seq: int | None = None  # original full read, once a heartbeat advances frame_seq
    unique_buttons: frozenset[int] = frozenset()  # private Mac proof, never included in planner rows
    skipped_read: bool = False  # a busy Mac can coalesce AX reads

    def observed_after(self, mark, frame, ring, *, search=False) -> bool:
        """A newer heartbeat can preserve a timely AX read, never make a stale read fresh."""
        if self.truncated or mark is None or frame.seq != self.frame_seq:
            return False
        if self.read_seq is None:
            return mark.precedes(frame, require_capture=True)
        first = ring.get(self.read_seq)
        return first is not None and ring.still_shows(
            first, after=mark, region_check=self._same_rows if search else None
        )

    def _same_rows(self, first, changed):
        """For a bound search only, protect the full band containing every AX row."""
        rows = self.elements.values()
        if self.skipped_read or not rows or not self.unobstructed or max(self.width, self.height) > 1280:
            return False
        top = max(0, min(el["y"] for el in rows) - 8)
        bottom = min(self.height, max(el["y"] + el["h"] for el in rows) + 8)
        return same_crop(first, changed, (0, top, self.width, bottom))

    def get(self, n: int) -> dict | None:
        return self.elements.get(n)

    def __len__(self) -> int:
        return len(self.elements)

    @property
    def unobstructed(self) -> bool:
        return not self.truncated and not any(e.get("layer") or e.get("dialog") for e in self.elements.values())

    def covering(self, x: int, y: int, *, any_hit: bool = False) -> list[tuple[int, dict]]:
        """Unranked controls under the point. Only membership tests can stop early."""
        hits = []
        for n, el in self.elements.items():
            if (left := el["x"]) <= x < left + el["w"] and (top := el["y"]) <= y < top + el["h"]:
                hits.append((n, el))
                if any_hit:
                    break
        return hits

    def at(self, x: int, y: int) -> list[tuple[int, dict]]:
        """Visible layers and interactive controls first. Keep overlaps for safety checks."""
        hits = self.covering(x, y)
        if len(hits) > 1:
            hits.sort(key=_hit_order)
        return hits

    def search_ref(self, before, current: ElementTable, after) -> dict | None:
        """Only the field value and row numbers may change. The Mac also checks both AX handles."""
        field, button = before
        for n, updated in zip(before, after, strict=True):
            old, new = self.elements[n], current.elements[updated]
            # Older tables can omit the identifier. Never lose or replace a known one.
            if "id" not in old and "id" in new:
                old = dict(old, id=new["id"])
            if n == field and "value" in new:
                old = dict(old, value=new["value"])
            if old != new:
                return None
        return dict(table=self.table, field=field, button=button, current_field=after[0])

    def lines(self, space: str = "pixels", limit: int = MAX_ELEMENTS) -> list[str]:
        """Compact prompt lines: `#2 button "Search" @734,144`.

        The point is the element's centre in the coordinate space the model
        writes (pixels or the 0-1000 grid), so it can match ids to the image.
        """
        out = []
        for n, el in islice(self.elements.items(), limit):
            cx, cy = el["x"] + el["w"] // 2, el["y"] + el["h"] // 2
            if space == "norm1000":
                cx, cy = px_to_grid(cx, self.width), px_to_grid(cy, self.height)
            name = element_name(el)
            line = f"#{n} {element_role(el)}"
            if name:
                line += " " + quote(name[:PROMPT_VALUE_CHARS])
            value = el.get("value")
            if value and value != name:
                line += " = " + quote(value[:PROMPT_VALUE_CHARS])
            if el.get("enabled") is False:
                line += " (disabled)"
            if el.get("inexact"):
                line += " (verify on screen)"
            if el.get("layer"):
                line += f" (in open {el['layer']})"
            out.append(f"{line} @{cx},{cy}")
        return out

    def state_text(self, limit: int = 40) -> str:
        """Names and values for a decision question ("App state ...")."""
        parts = []
        for el in islice(self.elements.values(), limit):
            name, value = element_name(el), el.get("value")
            if not (name or value):
                continue
            s = f"{element_role(el)} {quote(name[:40])}" if name else element_role(el)
            if value and value != name:
                s += f" = {quote(value[:PROMPT_VALUE_CHARS])}"
            parts.append(s)
        return "; ".join(parts)


def parse_table(data: dict, *, private_mac=False) -> ElementTable:
    """Validate an `ax.elements` payload. Raises ValueError when malformed.

    Keeps elements whose centre lies inside the frame and caps the table at
    MAX_ELEMENTS in the client's order (actionable and enabled first).
    """
    table, seq, frame, els = data.get("table"), data.get("frame_seq"), data.get("frame"), data.get("elements")
    if not (isinstance(table, str) and 0 < len(table) <= 64 and table.isprintable()):
        raise ValueError("invalid element table id")
    if _int(seq) is None or seq < 0:
        raise ValueError("invalid element table frame_seq")
    if type(data.get("truncated", False)) is not bool or data.get("unchanged", False) is not False:
        raise ValueError("invalid element table flags")
    if not (isinstance(frame, list) and len(frame) == 2 and all(_int(v) is not None and v > 0 for v in frame)):
        raise ValueError("invalid element table frame size")
    w, h = frame
    out = parse_controls(els, w, h, numbered=True)
    # An unknown overlay or discarded row can hide another matching control.
    capped = len(out) != len(els) or any("layer" in e and e["layer"] not in LAYERS for e in els)
    source = data.get("after_search")
    if source is not None and (not isinstance(source, str) or not 1 <= len(source) <= 128):
        raise ValueError("invalid search command id")
    result = ElementTable(table, seq, w, h, out, truncated=data.get("truncated") is True or capped, after_search=source)
    if private_mac and result.truncated and not capped and list(out) == list(range(1, MAX_ELEMENTS + 1)):
        result.unique_buttons = frozenset(
            e["n"] for e in els if e.get("unique_button") is True and out[e["n"]]["role"] == "AXButton"
        )
    return result


def parse_controls(els, w: int, h: int, *, numbered=False) -> dict[int, dict]:
    """Share the Mac wire checks. Live needs every row for ordinals and never needs values."""
    if not isinstance(els, list) or len(els) > MAX_WIRE_ELEMENTS:
        raise ValueError("invalid or oversized element list")
    out: dict[int, dict] = {}
    seen = set()
    for index, e in enumerate(els, 1):
        if not isinstance(e, dict):
            raise ValueError("invalid element")
        n = _int(e.get("n")) if numbered else index
        if n is None or n < 1 or n in seen:
            raise ValueError("invalid element")
        seen.add(n)  # even hidden and excess rows must not alias a visible control
        if numbered and len(out) >= MAX_ELEMENTS:
            continue
        role = _clean_text(e.get("role"))
        box = [_int(e.get(k)) for k in ("x", "y", "w", "h")]
        if role is None or None in box:
            raise ValueError("invalid element")
        x, y, ew, eh = box
        secure = "secure" in f"{role} {e.get('subrole')}".lower()
        if type(e.get("enabled", True)) is not bool or type(e.get("inexact", False)) is not bool:
            raise ValueError("invalid control flags")
        if not numbered and (
            secure or ("layer" in e and e["layer"] not in LAYERS) or not (0 <= x < x + ew <= w and 0 <= y < y + eh <= h)
        ):
            raise ValueError("incomplete Live controls")
        if ew <= 0 or eh <= 0 or not (0 <= x + ew // 2 < w and 0 <= y + eh // 2 < h):
            continue  # not on the frame: the model cannot see it, so it does not get it
        el: dict[str, Any] = {"role": role[:64], "x": x, "y": y, "w": ew, "h": eh}
        if secure:
            # Keep the protected hit region, never its value or other app text.
            el["role"] = "AXSecureTextField"
            if e.get("enabled") is False:
                el["enabled"] = False
            out[n] = el
            continue
        # Clean text still informs safety checks, but cannot prove an exact match.
        if e.get("inexact") or e["role"] != el["role"]:
            el["inexact"] = True
        for k in TEXT_KEYS:
            if (not numbered and k == "value") or (raw := e.get(k)) is None:
                continue
            v = _clean_text(raw)
            if v:
                el[k] = v
            if raw != (v or ""):
                el["inexact"] = True
        if e.get("enabled") is False:
            el["enabled"] = False
        if e.get("layer") in LAYERS:
            el["layer"] = e["layer"]
        out[n] = el
    return out


class ElementStore:
    """The newest table from the client, and a way to wait for one that
    matches a frame (the client reads AX right after it sends the frame)."""

    def __init__(self) -> None:
        self.latest: ElementTable | None = None
        self._changed = asyncio.Event()  # frame updates, including unchanged tables
        self._replaced = asyncio.Event()  # Live lookups wait for new contents only
        self.expected = False  # the Mac advertised or sent ax.elements

    def put(self, table: ElementTable) -> None:
        if self.latest is not None and table.frame_seq < self.latest.frame_seq:
            return
        self.expected = True
        self.latest = table
        self._changed.set()
        self._replaced.set()

    def receive(self, data: dict, *, private_mac=False) -> None:
        """An `ax.elements` payload: a full table, or `unchanged: true` saying
        the table it names still holds for a newer frame."""
        if data.get("unchanged") is True:
            t, seq, frame = self.latest, data.get("frame_seq"), data.get("frame")
            if (
                t is not None
                and data.get("table") == t.table
                and _int(seq) is not None
                and seq > t.frame_seq
                and frame == [t.width, t.height]
            ):
                if t.read_seq is None:
                    t.read_seq = t.frame_seq
                t.skipped_read |= seq != t.frame_seq + 1
                t.frame_seq = seq
                if (
                    "after_search" in data
                    or "elements" in data
                    or data.get("truncated", False) is not False
                    or (t.unique_buttons and not private_mac)
                ):
                    # Contradictory updates cannot attest or authorize a submission.
                    t.truncated = True
                    t.unique_buttons = frozenset()
                    t.after_search = None
                self._changed.set()
            return
        self.put(parse_table(data, private_mac=private_mac))

    def clear(self) -> None:
        self.latest = None
        self._changed.set()

    def for_frame(self, frame: Frame, *, pending=False) -> ElementTable | None:
        """An older table can identify a candidate only. A command needs the exact frame."""
        t = self.latest
        if t is None or (t.width, t.height) != (frame.width, frame.height):
            return None
        return t if t.frame_seq == frame.seq or (pending and t.frame_seq < frame.seq) else None

    async def next_table(self, previous: ElementTable | None) -> ElementTable:
        """Wait for new contents. An `unchanged` update only advances frame_seq."""
        while self.latest is None or self.latest is previous:
            self._replaced.clear()
            await self._replaced.wait()
        return self.latest

    async def wait_for(self, frame: Frame, timeout: float = 0.3) -> ElementTable | None:
        """Wait for an in-flight read, never substituting a table from a different frame."""
        if not self.expected:
            return None
        if self.latest is not None and self.latest.frame_seq >= frame.seq:
            return self.for_frame(frame)
        try:
            async with asyncio.timeout(timeout if self.latest is not None else min(timeout, 0.12)):
                while self.latest is None or self.latest.frame_seq < frame.seq:
                    self._changed.clear()
                    await self._changed.wait()
                    if self.latest is None:
                        return None  # capture paused
        except TimeoutError:
            return None
        return self.for_frame(frame)
