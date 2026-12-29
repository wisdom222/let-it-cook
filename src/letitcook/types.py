"""Shared value types used across providers, deciders, capture and the brain.

Kept dependency-free so every module (and every provider adapter) can import it.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any, Literal


class LiveResult(list[str]):
    """Keep the dispatch outcome local. Only the printable lines cross the wire."""

    def __init__(self, status: Literal["ok", "error", "denied", "unverified"], lines: list[str]):
        super().__init__(lines)
        self.status = status


@dataclass
class Message:
    """One chat message. `content` is plain text; images travel separately."""

    role: Literal["system", "user", "assistant"]
    content: str
    cache_prefix: bool = False  # Local hint for fixed planner instructions only.


@dataclass
class DisplayGeometry:
    """Where a captured display sits in global screen space.

    The main display starts at (0, 0) and Y grows downward. Geometry is in
    Quartz points.
    """

    display_id: int
    x: float
    y: float
    width_pt: float
    height_pt: float
    scale: float = 2.0  # backing pixels per point (Retina = 2)
    is_main: bool = True


@dataclass
class Frame:
    """One captured, downscaled, JPEG-encoded screen frame."""

    jpeg: bytes
    width: int  # screenshot pixel space the model sees (<= 1280 long edge)
    height: int
    t: float  # session clock seconds at capture
    seq: int = 0
    display: DisplayGeometry | None = None
    changed: bool = True  # passed the change gate
    diff: float = 0.0  # change score vs previous kept frame (0..255)
    label: str = ""  # e.g. "screen 1 of 2 (cursor here)"
    meta: dict[str, Any] = field(default_factory=dict)
    generation: int = 0  # local capture lifetime, independent of client sequence numbers
    sample: Any = field(default=None, repr=False, compare=False)  # local grayscale pixels from JPEG validation

    @property
    def viewport(self):
        """Pixel coordinates are reusable only within the same Mac display and crop."""
        m = self.meta
        return self.width, self.height, self.display, m.get("display"), m.get("scale"), m.get("region")

    @property
    def layout(self):
        return self.generation, self.viewport, self.meta.get("windows"), self.meta.get("window_revision")

    def same_view(self, other: Frame) -> bool:
        return self.layout == other.layout and self.meta.get("front") == other.meta.get("front")

    @property
    def changed_rect(self) -> list[int] | None:
        """A heartbeat is []. Missing or invalid bounds cannot rule out a new target."""
        r = self.meta.get("changed_rect")
        if r == []:
            return r
        if isinstance(r, list) and len(r) == 4 and all(type(v) is int and v >= 0 for v in r):
            x, y, w, h = r
            if w and h and x + w <= self.width and y + h <= self.height:
                return r
        return None

    @property
    def mime(self) -> str:
        return "image/jpeg"

    def b64(self) -> str:
        return base64.b64encode(self.jpeg).decode("ascii")

    def data_url(self) -> str:
        return f"data:image/jpeg;base64,{self.b64()}"


@dataclass
class ToolSpec:
    """Optional function/tool description. The MVP drives models with the
    line-command grammar, so most adapters ignore tools."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)
