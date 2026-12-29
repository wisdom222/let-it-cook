"""Line-command grammar, incremental parser and validation.

One command per line; a line is executed as soon as its newline arrives.

    move X Y            click X Y [left|right|middle] [xN]     double X Y
    drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
    press KEY[+KEY]     hold KEY | release KEY                  wait MS
    hold mouse [left|right|middle] | release mouse
    inspect X Y W H     say "short spoken reply"                done "summary"
    task add "..." | task activate ID | task done ID | note "..."
    point "Click the Apply button"   (hand one mouse step to the pointer lane)
    open "Safari" | open "Downloads"  (open or bring forward an app, or open a
                                       folder; the client resolves the name)
    copy X Y W H        (copy that part of the screenshot to the clipboard as
                         an image; the brain crops the frame, the client only
                         puts the picture on the clipboard)
    press #N | click #N  type #N "text"  focus #N   (act on element N of the
                                                     accessibility table)
    point X Y ["label"] | point #N ["label"]        (Guide: show, never act)
    circle X Y R    arrow X1 Y1 X2 Y2    highlight X Y W H    clear
    box, ellipse, line, stroke, step, label, card, text, pen, marker, erase,
    answer                                          (drawings and the answer
                                                     card on the overlay, see
                                                     draw.py; an `ink ` prefix
                                                     is accepted)

Coordinates are screenshot pixels. Element lines are valid only when the
parser has the element table the model was shown (`elements=`); the id must
be in it. They carry no coordinates: the client acts on the element itself. The parser is lenient with what models
actually write: bullets, numbering, backticks, code fences, commas between
numbers, `click(10, 20)` and smart quotes are accepted. Prose lines that do
not start with a verb are ignored (kept in `LineParser.prose`). Lines in
explicit think, thinking and analysis blocks never reach the command queue.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Union

from . import draw
from .act.keys import MODIFIERS, normalize_key, parse_combo
from .literals import NUMBER, number, quote, unquote
from .open_links import link_error

# Every drawing verb (draw.py); the `ink ` prefix takes any of them.
INK_VERBS = draw.DRAW_VERBS
# Parsing and grid conversion must agree on the order of every coordinate.
_COORDS = {
    "move": ("x", "y"),
    "double": ("x", "y"),
    "click": ("x", "y"),
    "drag": ("x1", "y1", "x2", "y2"),
    "scroll": ("x", "y", "dx", "dy"),
    "inspect": ("x", "y", "w", "h"),
    "copy": ("x", "y", "w", "h"),
}
STRING_VERBS = {"type", "say", "done", "note", "point", "open"}
VERBS = set(_COORDS) | STRING_VERBS | INK_VERBS | {"press", "hold", "release", "wait", "task", "focus", "ink"}
VERB_ALIASES = {
    "doubleclick": "double",
    "double_click": "double",
    "dblclick": "double",
    "rightclick": "click",
    "right_click": "click",
    "mouse_move": "move",
    "hover": "move",
    "key": "press",
    "hotkey": "press",
    "keypress": "press",
    "sleep": "wait",
    "finish": "done",
    "write": "type",
} | draw.DRAW_ALIASES
# Commands that change the outside world (used by safety and timing).
# Element commands (internal verbs; the wire line is `press #N`, `type #N "..."`,
# `focus #N`). They act on an accessibility element by its id in the table.
ELEMENT_VERBS = {"el_press", "el_type", "el_focus"}
MUTATING = {"click", "double", "drag", "type", "press", "hold", "scroll", "open", "copy"} | ELEMENT_VERBS
POINTER = set(_COORDS) - {"copy"}
# Mouse drawing in one turn, enforced by the brain where lines run (not only
# said in the prompt): at most this many strokes (a `drag` line, or a `hold
# mouse` ... `release mouse` path), and at most this many `move` points while
# the button is held. Past either, the rest of the turn is skipped (a release
# that lets go of a held button still runs) and the model goes on next turn.
MAX_STROKES_PER_TURN = 6
MAX_STROKE_POINTS = 40
ACT_LINE_LIMIT = 12
# Guide mode shows, it never acts: `point X Y` (point_at), `point #N`
# (el_point), drawings and the answer card only draw on the client's overlay.
SHOW_VERBS = {"point_at", "el_point"} | draw.ALL_DRAW_VERBS
# Element-id lines the client resolves in its table (acting or not).
ELEMENT_REF_VERBS = ELEMENT_VERBS | {"el_point"} | draw.ELEMENT_DRAW_VERBS
# Lines with screenshot coordinates (grid conversion, stale checks).
COORD_VERBS = set(_COORDS) | {"point_at", "circle", "arrow", "highlight"}
# Everything Guide mode lets through. Anything else (including `open`) is
# refused in code (brain and client), so a verb added later is refused until
# it is listed here.
GUIDE_VERBS = {"say", "done", "note", "task", "wait", "inspect"} | SHOW_VERBS
MAX_WAIT_MS = 10_000
MIN_COPY_PX = 8  # copy X Y W H: smaller than this is a slip, not a picture
MAX_TYPE_CHARS = 2_000
MAX_POINT_CHARS = 200
MAX_OPEN_CHARS = 200
MAX_LABEL_CHARS = 120
MAX_ELEMENT_ID = 100_000
_ELEMENT = re.compile(r"#(\d{1,6})\b(.*)$", re.S)


NAME_KEYS = ("title", "label", "placeholder", "help", "id")


def element_name(el: dict) -> str:
    """The element's visible name: title, label, placeholder, help (tooltip),
    then id."""
    for k in NAME_KEYS:
        v = el.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def element_role(el: dict) -> str:
    """AXButton -> button, AXTextField -> textfield."""
    r = str(el.get("role") or "")
    return (r[2:] if r.startswith("AX") else r).lower() or "element"


def element_describe(el: dict) -> str:
    """`button "Send"`; an unnamed element by its nearest named ancestor
    (`button in "Message actions"`). Untrusted app text, name capped at 80."""
    name = element_name(el)
    if name:
        return f"{element_role(el)} {quote(name[:80])}"
    ancestor = el.get("ancestor")
    if isinstance(ancestor, str) and ancestor.strip():
        return f"{element_role(el)} in {quote(ancestor.strip()[:80])}"
    return element_role(el)


def element_names(el: dict) -> list[str]:
    """Every distinct name the element goes by, for the safety gate's name floor: all
    of title, label, placeholder, help and id (an icon button titled "🗑"
    may have id "delete-button"), and the nearest named ancestor when the
    element has no name of its own."""
    out = [v.strip() for k in NAME_KEYS if isinstance(v := el.get(k), str) and v.strip()]
    if not out and isinstance(a := el.get("ancestor"), str) and a.strip():
        out.append(a.strip())
    return list(dict.fromkeys(out)) if len(out) > 1 else out


def element_dialog(el: dict) -> str:
    """The title and text of the dialog, sheet or alert the element
    sits in (`Delete "Report 12"? This cannot be undone.`), or ""."""
    d = el.get("dialog")
    return d.strip() if isinstance(d, str) else ""


def command_element(cmd: "Command") -> dict | None:
    return cmd.args.get("element") if cmd.verb in ELEMENT_REF_VERBS else None


def element_text(cmd: "Command") -> str:
    """What an element id stands for: `button "Send"` (name capped at 80
    characters), or "" for other commands. Role and name come from the
    target app, so callers treat this as untrusted app text."""
    el = command_element(cmd)
    return element_describe(el) if el else ""


def describe_command(cmd: "Command") -> str:
    """The line plus what an element id stands for, for the confirmation pill
    and logs: `press #12 (button "Send")`."""
    what = element_text(cmd)
    return f"{cmd.raw} ({what})" if what else cmd.raw


@dataclass(slots=True)
class Command:
    verb: str
    args: dict[str, Any]
    raw: str
    index: int = 0
    # The line as the model wrote it, when `raw` was rewritten (coordinates
    # converted from the model's grid). Shown back to that model.
    source: str | None = None
    # Planned position, even if later streamed lines have already moved the pointer.
    activation: tuple[int, int] | None = field(default=None, compare=False, repr=False)
    password_field: bool = field(default=False, compare=False, repr=False)
    edit_only: bool = field(default=False, compare=False, repr=False)

    @property
    def uses_button(self) -> bool:
        return self.verb in ("click", "double", "drag") or (
            self.verb in ("hold", "release") and self.args.get("key") in ("mouse", "all")
        )

    def summary(self) -> str:
        """Local diagnostics. Text, labels and URLs belong only in the live command."""
        return self.verb if self.password_field or "text" in self.args or "label" in self.args else self.raw

    @property
    def as_written(self) -> str:
        return self.source or self.raw


@dataclass(slots=True)
class Rejected:
    raw: str
    reason: str
    index: int = 0


Parsed = Union[Command, Rejected]

_PREFIX = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?")
_CLICK = re.compile(r"^(double|right)(?:[ \t]+|-)click\b", re.I | re.ASCII)
_VERB = re.compile(r"([A-Za-z_]+)\b(.*)$")
# A model may copy the prompt's brackets. Keep each option whole for the usual checks.
_MOUSE_OPTION = re.compile(r"(?<=[\s,\]])\[\s*([A-Za-z]+|[xX][1-3])\s*\](?=$|[\s,\[])")


def command_line(line: str) -> tuple[str, str, str] | None:
    """Read one verb and its arguments before resolving Live targets or parsing actions."""
    s = line.strip()
    if s and not s[0].isalpha():
        s = _PREFIX.sub("", s, count=1)
    s = s.rstrip("`").strip()
    if s and s[0] in "dDrR" and ("c" in s or "C" in s) and (m := _CLICK.match(s)):
        s = m[1] + "click" + s[m.end() :]
    if "(" in s:
        s = re.sub(r"^([A-Za-z_]+)\((.*)\)\s*;?$", r"\1 \2", s)
    word, _, rest = s.partition(" ")
    if word.isascii() and word.isalpha() and "\n" not in rest:
        return s, word, rest.strip()
    if m := _VERB.match(s):
        return s, m[1], m[2].strip()
    return None


def _nums(tokens: list[str], n: int) -> list[int] | None:
    if len(tokens) != n:
        return None
    values = [number(t) for t in tokens]
    return values if None not in values else None


def _label(tail: str) -> str | None:
    """An optional quoted label after a point: "" when absent, None when the
    tail is not one short quoted string."""
    tail = tail.strip()
    if tail.startswith(":"):
        tail = tail[1:].strip()
    if not tail:
        return ""
    if (value := unquote(tail, required=True)) is None:
        return None
    text = " ".join(value.split())
    if len(text) > MAX_LABEL_CHARS or not text.isprintable():
        return None
    return text


def _element_line(verb: str, verb_raw: str, verb_word: str, rest: str, raw: str, index: int, elements) -> Parsed | None:
    """`press #N`, `click #N`, `type #N "text"`, `focus #N`, `point #N "label"`."""

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    m = _ELEMENT.match(rest)
    if not m:
        return None if verb_word[0].isupper() else bad(f"{verb} needs #N (an element id from the table)")
    n, tail = int(m.group(1)), m.group(2).strip()
    if not 1 <= n <= MAX_ELEMENT_ID:
        return bad(f"no element #{n} in the table")
    text = None
    label = None
    if verb == "point":
        label = _label(tail)
        if label is None:
            return bad('point #N takes an optional quoted label: point #N "label"')
        kind = "el_point"
    elif verb in {"press", "click"}:
        if verb_raw in {"rightclick", "right_click"} or tail:
            return bad("press #N takes no options; use coordinates for right or multiple clicks")
        kind = "el_press"
    elif verb == "focus":
        if tail:
            return bad("focus #N takes no options")
        kind = "el_focus"
    else:
        if tail.startswith(":"):
            tail = tail[1:].strip()
        text = unquote(tail, required=True)
        if text is None:
            return bad('type #N needs quoted text: type #N "text"')
        if not text:
            return bad("type needs text")
        if len(text) > MAX_TYPE_CHARS:
            return bad(f"type text longer than {MAX_TYPE_CHARS} chars")
        kind = "el_type"
    if elements is None:
        return bad("no element table this turn; use coordinates")
    el = elements.get(n)
    if not isinstance(el, dict):
        return bad(f"no element #{n} in the table")
    if kind not in {"el_focus", "el_point"} and el.get("enabled") is False:
        return bad(f"element #{n} is disabled")
    args: dict[str, Any] = {"el": n, "element": el, "table": getattr(elements, "table", None)}
    if kind == "el_point":
        args["label"] = label or element_name(el)[:MAX_LABEL_CHARS]
        line = f"point #{n}" + (f" {quote(label)}" if label else "")
    elif text is None:
        line = f"{'focus' if kind == 'el_focus' else 'press'} #{n}"
    else:
        args["text"] = text
        line = f"type #{n} {quote(text)}"
    return Command(kind, args, line, index, source=raw if raw != line else None)


def parse_line(
    line: str, *, width: int | None = None, height: int | None = None, index: int = 0, elements=None
) -> Parsed | None:
    """Parse one line. Returns None for blank lines and prose.

    `elements`: the element table the model was shown this turn (anything
    with `.get(n) -> dict`, optionally `.table` for its id). Without it,
    element lines are rejected so the model falls back to coordinates.
    """
    if not (m := command_line(line)):
        return None
    raw, verb_word, rest = m
    verb_raw = verb_word.lower()
    verb = VERB_ALIASES.get(verb_raw, verb_raw)
    if verb not in VERBS:
        return None

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    def in_bounds(x: int, y: int) -> bool:
        if width is None or height is None:
            return x >= 0 and y >= 0
        return 0 <= x < width and 0 <= y < height

    if verb == "ink":
        sub = _VERB.match(rest)
        name = sub[1].lower() if sub else ""
        verb = draw.DRAW_ALIASES.get(name, name)
        if verb not in INK_VERBS:
            return None if verb_word[0].isupper() else bad("ink needs a shape: box, circle, arrow, line, pen, clear...")
        rest = sub[2].strip()

    if verb == "focus" or (verb in {"press", "click", "type", "point"} and rest.startswith("#")):
        return _element_line(verb, verb_raw, verb_word, rest, raw, index, elements)

    if verb == "point" and re.match(NUMBER, rest):
        # Guide mode: show a place (the pointer overlay flies there with a label).
        pm = re.match(rf"({NUMBER})[\s,]+({NUMBER})(.*)$", rest, re.S)
        xy = _nums([pm.group(1), pm.group(2)], 2) if pm else None
        if xy is None:
            return bad('point needs X Y: point X Y "label"')
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        label = _label(pm.group(3))
        if label is None:
            return bad('point X Y takes an optional quoted label: point X Y "label"')
        return Command("point_at", {"x": xy[0], "y": xy[1], "label": label}, raw, index)

    if verb in INK_VERBS:
        return draw.parse(verb, verb_word, rest, raw, index, in_bounds, (width, height), elements, Command)

    if verb in STRING_VERBS:
        prose = verb_word[0].isupper()
        if not prose and rest.startswith(":"):
            rest = rest[1:].strip()
        # A malformed Guide coordinate must never become an instruction to act.
        text = unquote(rest, required=prose or verb == "point")
        if text is None:
            if prose:
                return None
            return bad(
                "point needs X Y, #N or a quoted instruction" if verb == "point" else "unterminated quoted string"
            )
        if verb == "type" and not text:
            return bad("type needs text")
        if verb == "type" and len(text) > MAX_TYPE_CHARS:
            return bad(f"type text longer than {MAX_TYPE_CHARS} chars")
        if verb == "point" and not (text.strip() and len(text) <= MAX_POINT_CHARS and text.isprintable()):
            return bad(f"point needs one short instruction (1-{MAX_POINT_CHARS} printable chars)")
        if verb == "open":
            if not (text.strip() and len(text) <= MAX_OPEN_CHARS and text.isprintable()):
                return bad(f"open needs an app, folder or link (1-{MAX_OPEN_CHARS} printable chars)")
            if error := link_error(text):
                return bad(error)
        return Command(verb, {"text": text}, raw, index)

    if verb == "press":
        if not rest:
            return bad("press needs KEY[+KEY]")
        combo = parse_combo(rest)
        return Command(verb, {"keys": combo}, raw, index) if combo else bad(f"unknown key in {rest!r}")

    bracketed = "[" in rest and (verb == "click" or (verb in {"hold", "release"} and rest[:5].lower() == "mouse"))
    if bracketed:
        rest = _MOUSE_OPTION.sub(r" \1", rest)
    tokens = rest.replace(",", " ").split(None, 4)
    if fields := _COORDS.get(verb):
        v = _nums(tokens[:2] if verb == "click" and len(tokens) > 2 else tokens, len(fields))
        if v is None:
            if verb == "double" and rest.startswith("#"):
                return bad("double needs X Y coordinates")
            if len(fields) == 2 and not (tokens and re.match(NUMBER, tokens[0])):
                return None
            return bad(f"{verb} needs {' '.join(fields).upper()}")
        x, y = v[0], v[1]
        if len(fields) == 2 and not in_bounds(x, y):
            return bad(f"point {x},{y} outside screenshot")
        if verb == "drag" and not (in_bounds(x, y) and in_bounds(v[2], v[3])):
            return bad("drag point outside screenshot")
        if verb == "scroll" and not in_bounds(x, y):
            return bad("scroll point outside screenshot")
        if verb == "copy":
            if min(v[2], v[3]) < MIN_COPY_PX:
                return bad(f"copy needs W and H of at least {MIN_COPY_PX}")
            if not in_bounds(x, y):
                return bad("copy region starts outside screenshot")
        if verb == "inspect" and min(v[2], v[3]) <= 0:
            return bad("inspect needs positive W H")
        args = {"x": x, "y": y} if len(v) == 2 else dict(zip(fields, v))
        if verb == "click":
            button = count = None
            for t in tokens[2:]:
                option = t.lower()
                if button is None and option in {"left", "right", "middle"}:
                    button = option
                elif count is None and option in {"x1", "x2", "x3"}:
                    count = int(option[1])
                else:
                    return bad("invalid or repeated click option")
            if verb_raw in {"rightclick", "right_click"}:
                if button and not (bracketed and button == "right"):
                    return bad("conflicting or repeated right click")
                button = "right"
            args["button"], args["count"] = button or "left", count or 1
            if bracketed:
                cmd = Command(verb, args, raw, index, source=raw)
                cmd.raw = format_command(cmd)
                return cmd
        return Command(verb, args, raw, index)

    if verb in {"hold", "release"}:
        if not tokens or len(tokens) > (2 if tokens[0].lower() == "mouse" else 1):
            return bad(f"{verb} needs KEY")
        if tokens[0].lower() == "mouse":
            # hold mouse [left|right|middle] / release mouse: press or release a
            # button at the current pointer (pair with move for drags).
            button = tokens[1].lower() if len(tokens) > 1 else "left"
            if button not in {"left", "right", "middle"}:
                return bad(f"unknown mouse button {tokens[1]!r}")
            args = {"key": "mouse", "button": button, "modifier": False}
            if bracketed:
                return Command(verb, args, f"{verb} mouse {button}", index, source=raw)
            return Command(verb, args, raw, index)
        key = normalize_key(tokens[0])
        if key is None:
            if verb == "release" and tokens[0].lower() == "all":
                return Command("release", {"key": "all"}, raw, index)
            return bad(f"unknown key {tokens[0]!r}")
        return Command(verb, {"key": key, "modifier": key in MODIFIERS}, raw, index)

    if verb == "wait":
        if len(tokens) != 1 or (ms := number(tokens[0])) is None:
            return bad("wait needs MS")
        if not 0 <= ms <= MAX_WAIT_MS:
            return bad(f"wait must be 0-{MAX_WAIT_MS} ms")
        return Command(verb, {"ms": ms}, raw, index)

    if verb == "task":
        sub, _, tail = rest.partition(" ")
        sub = sub.lower()
        if sub == "add":
            if (text := unquote(tail)) is None:
                return bad("unterminated quoted string")
            if not text:
                return bad("task add needs text")
            return Command("task", {"op": "add", "text": text}, raw, index)
        if sub in {"activate", "done"}:
            tid = tail.strip().strip('"')
            if not re.fullmatch(r"[0-9]{1,18}", tid):
                return bad(f"task {sub} needs a numeric ID")
            return Command("task", {"op": sub, "id": int(tid)}, raw, index)
        return bad("task needs add|activate|done")

    return None


# --------------------------------------------------------------- coordinates
# How a model writes X and Y. "pixels": screenshot pixels (the grammar's
# native space). "norm1000": a 0-1000 grid over the screenshot, x then y,
# used by Gemini and Qwen3-VL. Lines in "norm1000" are
# validated on the grid, then converted to the frame's pixels (the whole
# display or the app crop, whichever the frame is) and rewritten, so the
# safety gate, the logs and the client only ever see pixels.
PIXELS, NORM1000 = "pixels", "norm1000"
COORDINATE_SPACES = (PIXELS, NORM1000)
GRID = 1000


def px_to_grid(pixel: int, size: int) -> int:
    """Choose a grid point inside the pixel, or nearest its center on wider screens."""
    if size <= GRID:
        return (pixel * GRID + size - 1) // max(1, size)
    return round((pixel + 0.5) * GRID / size)


def grid_to_px(value: int | float, size: int) -> int:
    """The text grid includes 1000, which always means the last pixel."""
    return max(0, min(size - 1, int(value * size / GRID)))


def grid_len_to_px(value: int | float, size: int) -> int:
    return max(1, round(max(0, min(GRID, value)) * size / GRID))


def format_command(cmd: Command) -> str:
    """Canonical line for a pointer command (used after a coordinate change)."""
    if cmd.verb in draw.ALL_DRAW_VERBS:
        return draw.format_line(cmd)
    a = cmd.args
    if fields := _COORDS.get(cmd.verb):
        line = cmd.verb + " " + " ".join(str(a[key]) for key in fields)
        if cmd.verb == "click":
            line += f" {a['button']}" + (f" x{a['count']}" if a["count"] > 1 else "")
        return line
    if cmd.verb == "point_at":
        return f"point {a['x']} {a['y']}" + (f" {quote(a['label'])}" if a.get("label") else "")
    return cmd.raw


def grid_to_frame(cmd: Command, width: int, height: int) -> Parsed:
    """Map positions and ink together. Keep scroll deltas and element IDs unchanged."""
    if cmd.verb not in COORD_VERBS and cmd.verb not in draw.DRAW_VERBS:
        return cmd
    a = dict(cmd.args)
    for kx, ky in (("x", "y"), ("x1", "y1"), ("x2", "y2")):
        if kx in a:
            a[kx], a[ky] = grid_to_px(a[kx], width), grid_to_px(a[ky], height)
    if cmd.verb in ("line", "arrow") and (a["x1"], a["y1"]) == (a["x2"], a["y2"]):
        return Rejected(cmd.as_written, f"{cmd.verb} needs two different points in pixels", cmd.index)
    if "w" in a:
        a["w"], a["h"] = grid_len_to_px(a["w"], width), grid_len_to_px(a["h"], height)
        if cmd.verb in draw.DRAW_VERBS:
            # A rounded extent can cross the last pixel. Keep ink inside the frame.
            a["w"], a["h"] = min(a["w"], width - a["x"]), min(a["h"], height - a["y"])
    if "r" in a:
        a["r"] = grid_len_to_px(a["r"], round((width + height) / 2))
    if "pts" in a:
        a["pts"] = [[grid_to_px(x, width), grid_to_px(y, height)] for x, y in a["pts"]]
    if "moves" in a:
        # Scale each endpoint before taking differences. Rounding individual
        # steps loses small moves and lets the path drift outside the frame.
        gx, gy = cmd.args["x"], cmd.args["y"]
        x, y = a["x"], a["y"]
        moves = []
        for dx, dy in a["moves"]:
            gx, gy = gx + dx, gy + dy
            nx, ny = grid_to_px(gx, width), grid_to_px(gy, height)
            moves.append([nx - x, ny - y])
            x, y = nx, ny
        if not any(dx or dy for dx, dy in moves):
            # A tiny frame (1x1, say) or tiny moves: the stroke would be a dot.
            return Rejected(cmd.as_written, f"{cmd.verb} needs a path longer than one pixel", cmd.index)
        a["moves"] = moves
    out = Command(cmd.verb, a, cmd.raw, cmd.index, source=cmd.as_written)
    out.raw = format_command(out)
    return out


_DRAFT = re.compile(r'"(?:[^"\\]|\\.)*"|<(/?)(think(?:ing)?|analysis)\s*>', re.I | re.ASCII)


def _visible(line: str, draft: list[str]) -> str:
    """Only leading tags start drafts. Quoted examples cannot open or close them."""
    if "<" not in line:
        return "" if draft else line
    end = 0
    for tag in _DRAFT.finditer(line):
        if tag[2] is None:
            continue
        if (
            not draft
            and tag.start() != end
            and not _PREFIX.fullmatch(line[end : tag.start()].lstrip().lstrip("\ufeff"))
        ):
            break
        name = tag[2].lower()
        if not tag[1]:
            draft.append(name)
        elif draft and draft[-1] == name:
            draft.pop()
        end = tag.end()
    return "" if draft else line[end:]


def visible_reply(text: str) -> str:
    """Read-only replies keep their formatting and never enter the command parser."""
    draft = []
    reply = "".join(_visible(line, draft) for line in text.splitlines(keepends=True)) if "<" in text else text
    return "" if draft else reply.strip()


@dataclass
class LineParser:
    """Feed streamed text; get complete, validated commands back immediately.

    `width`/`height` are the frame's pixel size. With `space="norm1000"` the
    model's numbers are read on a 0-1000 grid and converted to that size.
    """

    width: int | None = None
    height: int | None = None
    _parts: list[str] = field(default_factory=list, init=False)
    _draft: list[str] = field(default_factory=list, init=False)
    count: int = 0
    prose: list[str] = field(default_factory=list)
    space: str = PIXELS
    elements: Any = None  # the element table shown to the model this turn

    def __post_init__(self) -> None:
        if self.space not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {self.space!r}; use one of {COORDINATE_SPACES}")
        if self.space == NORM1000 and not (self.width and self.height and self.width > 0 and self.height > 0):
            # Without the frame size, grid points cannot be converted and
            # would reach the client as if they were pixels.
            raise ValueError(f"{NORM1000} needs the frame width and height, got {self.width}x{self.height}")

    @property
    def buffer(self) -> str:
        return "".join(self._parts)

    def feed(self, chunk: str) -> list[Parsed]:
        return list(self.lines(chunk))

    def lines(self, chunk: str):
        """Let a streaming caller stop at a terminal line, even inside a large chunk."""
        if "\n" not in chunk:
            self._parts.append(chunk)
            return ()
        return self._complete(chunk)

    def _complete(self, chunk: str):
        start = 0
        while (end := chunk.find("\n", start)) >= 0:
            line = chunk[start:end]
            if self._parts:
                line = self.buffer + line
                self._parts.clear()
            if parsed := self._line(line):
                yield parsed
            start = end + 1
        if start < len(chunk):
            self._parts.append(chunk[start:])

    def flush(self) -> list[Parsed]:
        line, self._parts = self.buffer, []
        if line and (p := self._line(line)) is not None:
            return [p]
        if self._draft:
            self._draft.clear()
            self.count += 1
            return [Rejected("draft", "unfinished draft block, reply with final command lines only", self.count - 1)]
        return []

    def _line(self, line: str) -> Parsed | None:
        if not (stripped := _visible(line, self._draft).strip()):
            return None
        line = stripped
        if stripped.startswith("```"):
            rest = stripped.lstrip("`").strip()
            # ```text  -> language tag, ignore; ```click 1 2``` -> command
            if not rest or re.fullmatch(r"[A-Za-z0-9_-]+", rest) and rest.lower() not in VERBS:
                return None
            line = rest
        grid = self.space == NORM1000
        w, h = (GRID + 1, GRID + 1) if grid else (self.width, self.height)
        p = parse_line(line, width=w, height=h, index=self.count, elements=self.elements)
        if p is None:
            self.prose.append(stripped)
            return None
        self.count += 1
        return grid_to_frame(p, self.width, self.height) if grid and isinstance(p, Command) else p


def command_batch(lines, *, tool: str | None = None) -> tuple[str, ...]:
    """Freeze direct input before waiting for a screen or a control. Live also accepts multiline text."""
    if tool and isinstance(lines, str):
        lines = [line for line in lines.splitlines() if line.strip()]
    if not lines:
        error = "no lines"
    elif not isinstance(lines, (list, tuple)):
        error = "Expected command lines. No lines ran."
    elif len(lines) > ACT_LINE_LIMIT:
        error = f"{tool or 'act'} accepts at most {ACT_LINE_LIMIT} lines. No lines ran."
    else:
        batch = tuple(lines)
        if all(isinstance(line, str) and line.strip() and "\n" not in line and "\r" not in line for line in batch):
            return tuple(line.strip() for line in batch) if tool else batch
        error = "Expected one command per item. No lines ran."
    raise ValueError(error if tool else f"invalid command batch: {error}")


def parse_all(
    text: str, *, width: int | None = None, height: int | None = None, space: str = PIXELS, elements=None
) -> list[Parsed]:
    p = LineParser(width=width, height=height, space=space, elements=elements)
    return p.feed(text) + p.flush()


def coordinate_space(provider, override: str | None = None) -> str:
    """The space a planner writes coordinates in: `override` (config) when it
    names a space, else the provider's own `coordinate_space`, else pixels."""
    if override and override != "auto":
        if override not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {override!r}; use auto or one of {COORDINATE_SPACES}")
        return override
    space = getattr(provider, "coordinate_space", PIXELS)
    return space if space in COORDINATE_SPACES else PIXELS


def model_space(model: str) -> str:
    """Convention by model id, for adapters that serve many vendors' models."""
    model = model.lower()
    # Match the final model name only. Older Qwen2.5-VL uses pixels.
    name = model.rsplit("/", 1)[-1]
    if re.match(r"(?:qwen3(?:-vl|\.5)|holo-?3(?:\.\d+)?)(?:$|[:-])", name):
        return NORM1000
    return NORM1000 if "gemini" in model else PIXELS
