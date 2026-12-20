"""Key names -> macOS virtual key codes (ANSI layout) and modifier flags.

Pure data, no pyobjc import, so the parser and tests can use it anywhere.
"""

from __future__ import annotations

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


def normalize_key(name: str) -> str | None:
    """Return the canonical key name, or None if unknown."""
    key = name.strip().lower()
    key = ALIASES.get(key, key)
    return key if key in KEY_CODES else None


def parse_combo(combo: str) -> list[str] | None:
    """Resolve every component. A trailing double plus means the plus key."""
    parts = combo.strip().split("+")
    if len(parts) >= 3 and not parts[-1] and not parts[-2].strip():
        parts[-2:] = ["+"]
    keys = []
    for part in parts:
        if (key := normalize_key(part)) is None:
            return None
        keys.append(key)
    return keys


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


def restricted_chord(keys: list[str], app_only: bool = False) -> bool:
    flags = flags_for(keys) & ~MODIFIER_FLAGS["fn"]
    return (flags in _SESSION and not _SESSION[flags].isdisjoint(keys)) or (
        app_only and flags in _APP_ONLY and not _APP_ONLY[flags].isdisjoint(keys)
    )
