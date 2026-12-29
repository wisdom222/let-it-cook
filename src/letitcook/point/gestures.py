"""Dexter step rows to Let it Cook command lines (pure, no I/O).

A Dexter step is a few mouse rows 33 ms apart, all aimed at one cursor
target: (x, y) in 0..1 of the capture, left and right button levels, and a
scroll level. The model picks one gesture per step (move, hold, click, double
click, right click, scroll up, scroll down); `classify` reads it back from the
rows. `Lane` turns gestures into ordinary Let it Cook lines (`move`, `click`,
`double`, `click X Y right`, `scroll`, `drag`), so they go through the same
safety gate, modes and client executor as any planner line.

A hold is never sent as a raw button press. It is remembered and sent as one
`drag X1 Y1 X2 Y2` when Dexter lets go (or a `click` when it did not move), so
a run that stops mid-hold leaves no button down in the target app.
"""

from __future__ import annotations

from dataclasses import dataclass

from .wire import Rect

MOVE_MIN_PX = 3  # smaller moves are not worth a command
DRAG_MIN_PX = 4  # a hold released closer than this is a click
SCROLL_PX = 40  # one wheel line in Let it Cook's scroll grammar (EventPlan.scrollPxPerLine)


@dataclass(frozen=True)
class Gesture:
    kind: str  # move | hold | release | click | double | right | scroll
    x: float  # 0..1 of the capture
    y: float
    ticks: int = 0  # scroll: + up, - down (wheel lines)


def classify(
    rows, held: bool, button_threshold: float = 0.5, scroll_threshold: float = 0.5, scroll_gain: float = 1.0
) -> Gesture:
    """The gesture one step's rows perform, given whether left was held before."""
    x, y = rows[-1][0], rows[-1][1]
    left = [r[2] > button_threshold for r in rows]
    if any(r[3] > button_threshold for r in rows):
        return Gesture("right", x, y)
    scroll = sum(r[4] for r in rows if abs(r[4]) >= scroll_threshold) * scroll_gain
    if scroll:
        ticks = int(scroll) or (1 if scroll > 0 else -1)
        return Gesture("scroll", x, y, ticks)
    presses = sum(1 for before, now in zip([held, *left[:-1]], left) if now and not before)
    if presses >= 2:
        return Gesture("double", x, y)
    if all(left):
        return Gesture("hold", x, y)
    if held:
        return Gesture("release", x, y)
    if left[0] or presses:
        return Gesture("click", x, y)
    return Gesture("move", x, y)


def to_px(x: float, y: float, capture: Rect) -> tuple[int, int]:
    """0..1 of the capture to frame pixels (same rule as Dexter's own client)."""
    px = round(capture.x + min(max(x, 0.0), 1.0) * capture.w)
    py = round(capture.y + min(max(y, 0.0), 1.0) * capture.h)
    return min(px, capture.x + capture.w - 1), min(py, capture.y + capture.h - 1)


@dataclass
class Lane:
    """Gesture to command lines, with the hold and last-commanded-point state."""

    capture: Rect
    cursor: tuple[int, int] | None = None  # last commanded point, frame px
    hold_from: tuple[int, int] | None = None

    @property
    def held(self) -> bool:
        return self.hold_from is not None

    def lines(self, g: Gesture) -> list[str]:
        x, y = to_px(g.x, g.y, self.capture)
        start, self.hold_from = self.hold_from, None
        if g.kind == "move" and self.cursor:
            # Compare jitter to the last move actually sent.
            if abs(self.cursor[0] - x) + abs(self.cursor[1] - y) < MOVE_MIN_PX:
                return []
        self.cursor = x, y
        if g.kind == "hold":
            self.hold_from = start or self.cursor
        elif g.kind == "release" and start:
            sx, sy = start
            if abs(sx - x) + abs(sy - y) < DRAG_MIN_PX:
                return [f"click {sx} {sy}"]
            return [f"drag {sx} {sy} {x} {y}"]
        elif g.kind in ("click", "double", "move"):
            return [f"{g.kind} {x} {y}"]
        elif g.kind == "right":
            return [f"click {x} {y} right"]
        elif g.kind == "scroll":
            return [f"scroll {x} {y} 0 {-g.ticks * SCROLL_PX}"]
        return []


def presses_twice(rows, threshold: float = 0.5) -> bool:
    """A double click: wait for the whole step before asking again."""
    for column in (2, 3):
        down = [r[column] >= threshold for r in rows]
        if sum(1 for before, now in zip([False, *down[:-1]], down) if now and not before) >= 2:
            return True
    return False
