"""Resolve a spoken target ("the search field", "the second result") to a point.

Order, cheapest first:
1. the accessibility tree from the client (zero model cost, a few ms);
2. a grounding model on the newest frame (configurable: Gemini computer use,
   any vision model through a provider spec, or a local MLX/LM Studio server
   through `openai-compatible:` / `lmstudio:`).

The live model never sends raw coordinates it is unsure of: it names the
target and this module finds it.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..brain.stream_guard import StreamGuard
from ..capture.ring import FrameRing
from ..commands import GRID, NAME_KEYS, NORM1000, Command, coordinate_space, element_name, grid_to_frame, parse_line
from ..decide.base import Question
from ..decide.local import LocalDecider
from ..decide.structured import number, screen_answer
from ..elements import AX_TEXT_ROLES as TEXT_ROLES
from ..elements import ACTIONABLE, ElementStore, ElementTable
from ..instant import ZH_CLICK, _quoted
from ..providers.base import Message
from ..types import Frame

ROLE_WORDS: dict[str, set[str]] = {
    "field": TEXT_ROLES,
    "box": TEXT_ROLES,
    "input": TEXT_ROLES,
    "textbox": TEXT_ROLES,
    "searchbox": {"AXSearchField"},
    "bar": TEXT_ROLES,
    "button": {"AXButton", "AXMenuButton", "AXPopUpButton"},
    "link": {"AXLink"},
    "checkbox": {"AXCheckBox"},
    "tab": {"AXTab", "AXRadioButton"},
    "menu": {"AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXMenuBarItem"},
}
ORDINALS = {w: i for i, w in enumerate("first second third fourth fifth sixth seventh eighth ninth tenth".split(), 1)}
ORDINALS.update({w: i for i, w in enumerate("1st 2nd 3rd 4th 5th 6th 7th 8th 9th 10th".split(), 1)})
ORDINALS["last"] = -1
_ZH_NUMBERS = "一二三四五六七八九十"
_ZH_ORDER = re.compile(rf"^(?:第(10|[1-9{_ZH_NUMBERS}])(?![\d{_ZH_NUMBERS}])|最[后後]一?)[个個条條项項]?\s*")
_ZH_ROLE = {
    "按钮": "button",
    "按鈕": "button",
    "输入框": "field",
    "輸入框": "field",
    "框": "field",
    "链接": "link",
    "連結": "link",
    "标签页": "tab",
    "分頁": "tab",
    "复选框": "checkbox",
    "核取方塊": "checkbox",
}
_ROLE = re.compile(r"(?:(?:^|\s+)(" + "|".join(ROLE_WORDS) + r")|(" + "|".join(_ZH_ROLE) + r"))$")
_PREFIX = re.compile(rf"^(?:[请請]?\s*{ZH_CLICK}|(?:please )?(?:(?:click|tap|press) )?(?:the )?)")


def _reading_order(c):
    return c["y"] // 8, c["x"]


RAW_TOLERANCE_PX = 16
_KEYS = frozenset((*NAME_KEYS, "role", "dialog", "ancestor", "layer", "x", "y", "w", "h", "enabled", "inexact"))


def _nearby(x, y, rows):
    """Keep local evidence within the click tolerance. Never retain a control value."""
    d = RAW_TOLERANCE_PX
    left, right, top, bottom = x - d, x + d, y - d, y + d
    return tuple(
        {k: c[k] for k in _KEYS.intersection(c)}
        for c in rows
        if c["y"] <= bottom and c["y"] + c["h"] > top and c["x"] <= right and c["x"] + c["w"] > left
    )


@dataclass
class Found:
    x: int
    y: int
    label: str
    via: str  # "ax" | "grounder:<name>"
    ms: float
    score: float = 1.0
    role: str = ""
    nearby: tuple[dict, ...] = field(default=(), repr=False)

    def hits(self, x, y):
        return [c for c in self.nearby if c["x"] <= x < c["x"] + c["w"] and c["y"] <= y < c["y"] + c["h"]]

    def covers(self, x, y):
        if (x, y) == (self.x, self.y):
            return True
        if max(abs(self.x - x), abs(self.y - y)) > RAW_TOLERANCE_PX:
            return False
        # A small offset can already be the next row or a different icon.
        hits = self.hits(x, y)
        return bool(hits) and hits == self.hits(self.x, self.y)

    def unchanged(self, rows):
        return self.nearby == _nearby(self.x, self.y, rows)

    def as_dict(self) -> dict[str, Any]:
        return {"x": self.x, "y": self.y, "label": self.label, "via": self.via, "ms": round(self.ms, 1)}


def describe(c: dict) -> str:
    return f"{c.get('role', '')} '{element_name(c)}'".strip()


def _usable(c):
    return c.get("w", 0) > 0 and c.get("h", 0) > 0 and c.get("enabled") is not False and not c.get("inexact")


def _select(target, candidates, *, unique=True):
    """Return a control and whether the Mac has enough evidence to rule out guessing."""
    text = target.strip().casefold().rstrip("。.!！")
    name = _PREFIX.sub("", text).strip()
    suffix = _ROLE.search(name)
    roles = ROLE_WORDS[suffix[1] or _ZH_ROLE[suffix[2]]] if suffix else None
    label = (name[: suffix.start()] if suffix else name).strip()
    quoted = _quoted(label)
    if quoted is not None:
        label = quoted
    # Keep disabled rows in the count. Skip field values and secondary names.
    rows = [c for c in candidates if c.get("role") in roles] if roles else candidates
    if label:
        names = [((c.get("title") or "").strip() or element_name(c)).casefold() for c in rows]
        exact = []
        if label in names or name in names:
            aliases = label, name
            exact = [c for c, n in zip(rows, names) if n in aliases]
        # "Copy Link" can name a button or a link called Copy. Never choose between the two.
        if suffix and suffix[1] in ("link", "tab", "menu") and quoted is None:
            exact.extend(c for c in candidates if c.get("role") == "AXButton" and element_name(c).casefold() == name)
        if not exact and roles is TEXT_ROLES and label in ("search", "搜索", "搜尋") and quoted is None:
            rows = [c for c in rows if c.get("role") == "AXSearchField"]
            label = ""
        if exact:
            top = [c for c in exact if c.get("layer")] or exact
            top = [c for c in top if c.get("role") in ACTIONABLE] or top
            if unique and len(top) != 1:
                return None, True
            return min(top, key=_reading_order), True
    if quoted is not None:
        return None, True

    first, _, rest = label.partition(" ")
    ordinal = ORDINALS.get(first)
    if ordinal:
        label = rest.removesuffix(" in the list").strip()
    elif m := _ZH_ORDER.match(label):
        n = m[1]
        ordinal = -1 if not n else int(n) if n.isdecimal() else _ZH_NUMBERS.index(n) + 1
        label = label[m.end() :]
    if not ordinal:
        if label:
            if roles or re.search(r"\d|^第|^(?:eleven|twelf|\w+teen|\w+tie)th\b", label):
                return None, True
            return None, any(label in n for n in names)
        if not roles:
            return None, True
    elif not (roles or label):
        return None, True
    if label:
        phrase = re.escape(label)
        pattern = re.compile(rf"(?<!\w){phrase}s?(?!\w)" if label.isascii() else phrase)
        rows = [c for c, n in zip(rows, names) if c.get("role") in ACTIONABLE and pattern.search(n)]
    rows = [c for c in rows if c.get("layer")] or rows
    if not rows or (ordinal is None and len(rows) != 1) or (ordinal and ordinal > len(rows)):
        return None, True
    rows.sort(key=_reading_order)
    return rows[-1 if ordinal == -1 else (ordinal or 1) - 1], True


def match_ax(target: str, candidates: list[dict], threshold: float = 0.5) -> tuple[dict, float] | None:
    """For previews, prefer the first equally named control. Actions require a unique match."""
    c, _ = _select(target, candidates, unique=False)
    return (c, 1.0) if c and threshold <= 1 and _usable(c) else None


class ProviderGrounder:
    """Ask a vision model for one `click X Y` line on the newest frame.

    Works with `gemini-computer-use:<model>` (native computer-use actions on
    a 0-999 grid, mapped back to frame pixels by the adapter), any provider
    that takes images, and local servers (MLX via `mlx_vlm.server` or LM
    Studio) through `openai-compatible:` / `lmstudio:` specs.
    """

    def __init__(self, spec: str, config):
        from ..providers import get_provider

        self.spec = spec
        self.provider = get_provider(spec, config)
        self.name = spec
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    async def locate(self, target: str, frame: Frame) -> tuple[int, int] | None:
        grid = coordinate_space(self.provider) == NORM1000  # e.g. Gemini models point on a 0-1000 grid
        units = (
            f"on a 0-{GRID} grid (0 0 top-left, {GRID} {GRID} bottom-right)"
            if grid
            else f"in screenshot pixels (the screenshot is {frame.width}x{frame.height})"
        )
        prompt = (
            f"Click the center of: {target}.\n"
            f'Reply with exactly one line `click X Y` {units}, or `say "not found"` if it is not visible.'
        )
        msgs = [
            Message("system", "You are a GUI grounding model. Output one command line only."),
            Message("user", prompt),
        ]
        reply = StreamGuard()
        self.calls += 1
        async for chunk in self.provider.stream(msgs, images=[frame], max_tokens=200):
            if len(chunk) > 256:
                return None
            reply.feed(chunk)
            if reply.diverged or len(reply) > 256:
                return None
        t = getattr(self.provider, "timing", None)
        self.input_tokens += getattr(t, "input_tokens", 0) or 0
        self.output_tokens += getattr(t, "output_tokens", 0) or 0
        line = reply.text.strip()
        if reply.missing or not re.fullmatch(r"click[ \t]+[0-9]+[ \t]+[0-9]+", line, re.I):
            return None
        w, h = (GRID + 1, GRID + 1) if grid else (frame.width, frame.height)
        p = parse_line(line, width=w, height=h)
        if not isinstance(p, Command):
            return None
        if grid:
            p = grid_to_frame(p, frame.width, frame.height)
        return p.args["x"], p.args["y"]


AxQuery = Callable[[], Awaitable[list[dict] | None]]
AX_POLL_S = 0.25


class Resolver:
    """Try Mac labels first, then a choice over control names, then the screen."""

    def __init__(
        self,
        ax_query: AxQuery | None,
        grounder: ProviderGrounder | None,
        ring: FrameRing,
        chooser=None,
        max_choices: int = 40,
        *,
        elements: ElementStore | None = None,
    ):
        self.ax_query = ax_query
        self.elements = elements
        self.grounder = grounder
        self.ring = ring
        # The offline word matcher has no evidence beyond the AX names already checked.
        self.chooser = None if isinstance(chooser, LocalDecider) else chooser
        self.max_choices = max_choices
        self.stats = {"ax": 0, "ax_choice": 0, "grounder": 0, "miss": 0}

    def context(self):
        """Invalidate locations on a different screen, crop or AX tree. Keep no image."""
        frame = self.ring.visible()
        table = self.elements.latest if self.elements else None
        return self.ring.changes, frame.layout if frame else None, table.table if table else None

    def _found(self, c: dict, rows: list[dict], t0: float, *, chosen=False) -> Found:
        x, y = c["x"] + c["w"] // 2, c["y"] + c["h"] // 2
        self.stats["ax_choice" if chosen else "ax"] += 1
        return Found(
            x,
            y,
            describe(c),
            "ax+choice" if chosen else "ax",
            (time.perf_counter() - t0) * 1000,
            0.8 if chosen else 1,
            c.get("role", ""),
            _nearby(x, y, rows),
        )

    async def _choose(self, target: str, cands: list[dict]) -> dict | None:
        usable = [c for c in cands if _usable(c)][: self.max_choices]
        if not usable:
            return None
        # Reading order, numbered, so "second" and "below X" are answerable.
        usable.sort(key=_reading_order)
        options = [f"{i + 1}. {describe(c)}" for i, c in enumerate(usable)]
        options.append("none of these")
        q = Question(
            name="target",
            kind="choice",
            instructions=f"Elements of the app on screen, in reading order (top to bottom). Which one does the user mean by: {target!r}?",
            options=options,
        )
        try:
            async with asyncio.timeout(6):
                answer = screen_answer(q, await self.chooser.decide([q]))
            if answer.choice == options[-1]:
                return None
            scores = answer.probabilities
            if scores is not None:
                if set(scores) != set(options) or number(scores[answer.choice]) <= 0.5:
                    return None
                if any(number(v) >= scores[answer.choice] for k, v in scores.items() if k != answer.choice):
                    return None
            if answer.confidence is not None or scores is None:
                if number(answer.confidence) <= 0.5:
                    return None
            return usable[options.index(answer.choice)]
        except Exception:
            return None

    async def _wait_for_retry(self, target: str, previous: ElementTable | None, changes: int, delay: float):
        """One wait for changed pixels or a matching AX push. Re-query for live coordinates."""
        ring = self.ring
        end = time.perf_counter() + delay

        def changed(_):
            return ring.held or ring.changes != changes or self.elements and self.elements.latest is not previous

        while await ring.wait_for(changed, end - time.perf_counter()):
            if ring.held or ring.changes != changes:
                return
            previous = self.elements.latest
            if previous and match_ax(target, list(previous.elements.values())):
                return

    async def find(self, target: str, *, wait_s: float = 1.5) -> Found | None:
        """AX first (retrying briefly: the element may be about to appear),
        then the grounder."""
        t0 = time.perf_counter()
        deadline = t0 + wait_s
        cands: list[dict] | None = None
        generation = self.ring.generation
        if not isinstance(target, str) or not target.strip() or len(target) > 512:
            return None
        while self.ax_query is not None:
            # Both can arrive while the client is answering ax.query.
            scope = self.context()
            previous = self.elements.latest if self.elements is not None else None
            try:
                cands = await self.ax_query()
            except ValueError:
                return None  # A damaged reply could hide a duplicate or shift the requested row.
            if self.ring.blocked(generation):
                return None
            if cands is None:  # client cannot answer AX queries
                break
            if scope != self.context():
                if time.perf_counter() >= deadline:
                    return None
                continue
            c, explicit = _select(target, cands)
            if c:
                if _usable(c):
                    return self._found(c, cands, t0)
                self.stats["miss"] += 1
                return None  # Do not wait for a disabled control to become actionable.
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            await self._wait_for_retry(target, previous, scope[0], min(AX_POLL_S, remaining))
            if self.ring.blocked(generation):
                return None
        if cands and explicit:
            self.stats["miss"] += 1
            return None
        if cands and self.chooser is not None:
            c = await self._choose(target, cands)
            if self.ring.blocked(generation) or scope != self.context():
                return None
            if c is not None:
                return self._found(c, cands, t0, chosen=True)
        frame = self.ring.visible()
        if self.grounder is not None and frame is not None:
            scope = self.context()
            try:
                async with asyncio.timeout(15):
                    pt = await self.grounder.locate(target, frame)
            except Exception:
                pt = None
            if pt and self.ring.current(frame) and scope == self.context():
                self.stats["grounder"] += 1
                return Found(
                    pt[0],
                    pt[1],
                    target,
                    f"grounder:{self.grounder.name}",
                    (time.perf_counter() - t0) * 1000,
                    0.7,
                    nearby=_nearby(*pt, cands or ()),
                )
        self.stats["miss"] += 1
        return None
