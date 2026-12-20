"""Literal text and numbers shared by command lines and drawings."""

import re

QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’", "„": "“"}
NUMBER = r"-?\d+(?:\.\d+)?"
_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}
_ESCAPED = re.compile(r"""\\([nt"'\\])""")


def unquote(text: str, *, required=False) -> str | None:
    """A quote at the start requires a matching, unescaped quote at the end."""
    s = text.strip()
    if not s or s[0] not in QUOTES:
        return None if required else s
    if len(s) < 2 or s[-1] != QUOTES[s[0]]:
        return None
    body = s[1:-1]
    if "\\" not in body:
        return body
    if (len(body) - len(body.rstrip("\\"))) % 2:
        return None
    return _ESCAPED.sub(lambda m: _ESCAPES[m[1]], body)


def quote(text: str) -> str:
    """Double-quoted, with the escapes `unquote` (and the Swift parser) read."""
    s = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{s}"'


def number(token: str) -> int | None:
    if len(token) <= 9 and token.isdecimal():
        return int(token)
    if not re.fullmatch(NUMBER, token):
        return None
    value = float(token)
    return round(value) if -(2**31) <= value <= 2**31 - 1 else None
