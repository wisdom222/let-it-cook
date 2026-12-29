"""Key names -> macOS virtual key codes (ANSI layout) and modifier flags.

Pure data, no pyobjc import, so the parser and tests can use it anywhere.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# Contiguous runs of Apple's virtual key codes. Gaps are deliberately
# unsupported. The full map and aliases are checked against Swift Keys.
KEY_CODES = {
    name: code
    for start, names in (
        (0, "a s d f h g z x c v"),
        (11, "b q w e r y t"),
        (18, "1 2 3 4 6 5 = 9 7 - 8 0 ] o u [ i p"),
        (36, r"return l j ' k ; \ , / n m ."),
        (48, "tab space ` delete"),
        (53, "escape rightcmd cmd shift capslock option control rightshift rightoption rightcontrol fn"),
        (72, "volumeup volumedown mute"),
        (96, "f5 f6 f7 f3 f8 f9"),
        (103, "f11"),
        (109, "f10"),
        (111, "f12"),
        (114, "help home pageup forwarddelete f4 end f2 pagedown f1 left right down up"),
    )
    for code, name in enumerate(names.split(), start)
}
KEY_CODES["+"] = KEY_CODES["="]

ALIASES = {
    alias: key
    for key, names in {
        "cmd": "command meta super win ⌘",
        "rightcmd": "rightwin",
        "rightoption": "rightalt",
        "rightcontrol": "rightctrl",
        "option": "alt opt ⌥",
        "control": "ctrl ctl ⌃",
        "shift": "⇧",
        "return": "enter ret ↩",
        "escape": "esc",
        "delete": "backspace bksp",
        "forwarddelete": "del",
        "pageup": "pgup page_up",
        "pagedown": "pgdn page_down",
        "left": "arrowleft",
        "right": "arrowright",
        "up": "arrowup",
        "down": "arrowdown",
        "space": "spacebar",
        "-": "minus",
        "=": "equal equals",
        ",": "comma",
        ".": "period",
        "/": "slash",
        "\\": "backslash",
        ";": "semicolon",
        "'": "quote ‘ ’",
        "`": "backtick grave",
        "+": "plus",
    }.items()
    for alias in names.split()
}

MODIFIER_FLAGS = {"shift": 0x20000, "control": 0x40000, "option": 0x80000, "cmd": 0x100000}
MODIFIER_FLAGS.update({"right" + key: flag for key, flag in MODIFIER_FLAGS.items()})
MODIFIER_FLAGS["fn"] = 0x800000
MODIFIERS = frozenset(MODIFIER_FLAGS)


_NAMES = {key: key for key in KEY_CODES} | ALIASES


def normalize_key(name: str) -> str | None:
    """Return the canonical key name, or None if unknown."""
    return _NAMES.get(name.strip().lower())


_LINE_BREAK = re.compile(r"[\n-\r\x1c-\x1f\x85\u2028\u2029]")


def parse_combo(combo: str) -> list[str] | None:
    """Resolve every component. A trailing double plus means the plus key."""
    if _LINE_BREAK.search(combo):
        return None
    parts = combo.strip().lower().split("+")
    if len(parts) >= 3 and not parts[-1] and not parts[-2].strip():
        parts[-2:] = ["+"]
    try:
        return [_NAMES[part.strip()] for part in parts]
    except KeyError:
        return None


_WIRE = {"+": "plus", ",": "comma", "`": "backtick"}


def format_combo(keys: Iterable[str]) -> str:
    """Name keys that double as command punctuation."""
    return "+".join(_WIRE.get(k, k) for k in keys)


def flags_for(keys: Iterable[str]) -> int:
    f = 0
    for k in keys:
        f |= MODIFIER_FLAGS.get(k, 0)
    return f


# macOS applies the modifiers to each main key separately. Other letters
# must never hide a session control, even if posted to just one process.
_SESSION = {
    flags_for(("cmd", "control")): {"q"},
    flags_for(("cmd", "shift")): {"q"},
    flags_for(("cmd", "option")): {"escape"},
    flags_for(("cmd", "option", "shift")): {"q", "escape"},
}
_APP_ONLY = {
    flags_for(("cmd",)): {"space", "tab", "f5"},
    flags_for(("cmd", "option")): {"space", "d", "f5"},
    flags_for(("cmd", "shift")): {"tab", "3", "4", "5"},
    flags_for(("cmd", "shift", "control")): {"3", "4", "5"},
    flags_for(("control",)): {"f2", "f3", "f8"},
}


class UnavailableKey(ValueError):
    """The active layout cannot deliver the requested key safely."""


def restricted_chord(
    keys: list[str], app_only: bool = False, *, flags: int = 0, stroke: tuple[int, int] | None = None
) -> bool:
    """Check the requested keys and, when available, the layout's actual position and modifiers."""
    mask = (flags | flags_for(keys)) & ~MODIFIER_FLAGS["fn"]
    for rules in (_SESSION, _APP_ONLY) if app_only else (_SESSION,):
        if mask in rules and not rules[mask].isdisjoint(keys):
            return True
        if stroke and (reserved := rules.get(mask | stroke[1])):
            if not reserved.isdisjoint(keys) or any(KEY_CODES[k] == stroke[0] for k in reserved):
                return True
    return False
