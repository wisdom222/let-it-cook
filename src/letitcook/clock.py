"""Monotonic session clock and the six per-action clocks.

The six clocks for one action (all milliseconds):

  observation   frame captured -> request sent (age of the newest frame the
                model sees, includes encode time)
  transport     request sent -> response headers received
  inference     response headers -> first token of this command's line
                (for the first command of a turn this is time to first token)
  dispatch      line complete -> OS event posted (or mapped, in dry-run);
                includes the safety gate and any risk decision
  app_response  event posted -> first changed frame after it (screen reacted)
  feedback      that changed frame -> next planner request that includes it

`line_ms` (first token of the line -> newline) is also recorded because it
shows how long the model took to write the command itself.
"""

from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass, field

COLUMNS = dict(
    obs="observation",
    net="transport",
    inf="inference",
    line="line",
    disp="dispatch",
    app="app_response",
    fb="feedback",
    total="total",
)
CLOCKS = tuple(v for k, v in COLUMNS.items() if k not in ("line", "total"))


def client_seconds(value) -> float | None:
    """Mac uptime relative to session start. Check bounds before converting large JSON integers."""
    return float(value) if type(value) in (int, float) and 0 <= value <= sys.float_info.max else None


class SessionClock:
    """Seconds since session start on the monotonic clock."""

    def __init__(self) -> None:
        self.t0_mono = time.monotonic()
        self.t0_wall = time.time()

    def now(self) -> float:
        return time.monotonic() - self.t0_mono

    def from_mono(self, mono: float) -> float:
        return mono - self.t0_mono

    def wall(self, t: float) -> float:
        return self.t0_wall + t


def ms(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return round((b - a) * 1000.0, 1)


def replay_line(line: str) -> str:
    """Older runs may have numbered, quoted or unparsed input lines."""
    return "type" if re.match(r"(?i)[^a-z_]*(?:write|type|el_type)\b", line) else line


@dataclass(slots=True)
class ActionTiming:
    """Session-clock marks (seconds) for one command. Derived ms via clocks()."""

    turn: int
    index: int
    command: str
    frame_t: float | None = None
    request_t: float | None = None
    headers_t: float | None = None
    line_start_t: float | None = None
    line_done_t: float | None = None
    dispatched_t: float | None = None
    app_response_t: float | None = None
    feedback_t: float | None = None
    extra: dict = field(default_factory=dict)
    label: str | None = None

    def __post_init__(self):
        if self.label is None:
            self.label = replay_line(self.command or "")

    @property
    def accepted(self) -> bool:
        step = self.extra
        return step.get("verdict") in ("allow", "confirm") and not step.get("skipped") and not step.get("error")

    @property
    def denied(self) -> bool:
        return self.extra.get("verdict") == "deny" and not self.extra.get("soft")

    def report(self) -> dict[str, float | None]:
        headers = self.headers_t if self.headers_t is not None else self.request_t
        return dict(
            obs=ms(self.frame_t, self.request_t),
            net=ms(self.request_t, self.headers_t),
            inf=ms(headers, self.line_start_t),
            line=ms(self.line_start_t, self.line_done_t),
            disp=ms(self.line_done_t, self.dispatched_t),
            app=ms(self.dispatched_t, self.app_response_t),
            fb=ms(self.app_response_t, self.feedback_t),
        )

    def clocks(self) -> dict[str, float | None]:
        return {COLUMNS[key]: v for key, v in self.report().items()} | {"total": ms(self.frame_t, self.dispatched_t)}

    def cells(self) -> dict[str, str]:
        values = self.clocks()
        return {k: "-" if (v := values[name]) is None else f"{v:.0f}" for k, name in COLUMNS.items()}

    def format(self) -> str:
        return " ".join(f"{k}={v}" for k, v in self.cells().items()) + " ms"

    def to_dict(self) -> dict:
        # Keep the exact command and client error in memory for the executor only.
        row = {k: getattr(self, k) for k in self.__slots__ if k not in ("command", "label", "extra")}
        row["command"] = self.label
        row["extra"] = {k: v for k, v in self.extra.items() if k != "error"}
        return dict(row, clocks=self.clocks())
