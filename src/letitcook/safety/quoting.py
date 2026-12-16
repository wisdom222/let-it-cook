"""Read possible shell spellings for safety checks. No evaluation or expansion."""

from __future__ import annotations

import bisect
import re
from collections import deque

LINE_BREAKS = frozenset("\n\r\x03\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
ESCAPED_REASON = "types text spelled in escape codes"

# Possessive bodies also bound the work on unfinished pasted text.
_BODY = re.compile(r"(?:[^'\\]++|\\.)*+", re.S)
_TICK = re.compile(r"(?:[^`\\]++|\\.)*+", re.S)
_NUMERIC = r"x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}"
_ESCAPE = re.compile(rf"\\(?:{_NUMERIC}|c(?:\\\\|.)|.)", re.S)
# Check a numeric escape even if a control prefix could consume its backslash.
_SPELLING = re.compile(rf"\\(?:{_NUMERIC}|.)", re.S)
_START = re.compile(r"""\$['"]""")
_DOC = re.compile(r"<<(-?)[ \t]*+([^\s;&|()<>]++)")
_WORD = " \t\n;&|()<>"
_COMMENT = re.compile("[^" + re.escape("".join(sorted(LINE_BREAKS))) + "]*+")


def _decode(m: re.Match) -> str:
    token = m[0][1:]
    head = token[0]
    if head in "xuU" and len(token) > 1:
        code = int(token[1:], 16)
    elif head in "01234567":
        code = int(token, 8) & 255
    elif head == "c" and len(token) > 1:
        code = token[1].encode("utf-8", "surrogatepass")[0] & 31
    elif head in "abeEfnrtv\\'\"?":
        return "_"
    else:
        return m[0]
    if code >= 0x80000000:
        return ""
    char = chr(code) if code <= 0x10FFFF else "_"
    # A decoded separator stays in the word. Preserve NUL for the two readings.
    return char if char.isalnum() or char in "./-\0" else "_"


def ansi_c_spells_command(text: str) -> bool:
    """Check even overlapping starts inside quoted text. Skip punctuation and colours."""
    if "$'" not in text or "\\" not in text:
        return False
    for start in re.finditer(r"\$'", text):
        body = _BODY.match(text, start.end())
        for match in _SPELLING.finditer(text, *body.span()):
            if match[0][1] in "xuU01234567":
                char = _decode(match)
                if len(char) == 1 and char.isascii() and char.isalnum():
                    return True
    return False


_ANSI_C = re.compile(r"\$'((?:[\w./-]|\\x[0-9a-fA-F]{1,2}+|\\[0-7]{1,3}+)*+)'")
_ANSI_C_ESCAPE = re.compile(r"\\x([0-9a-fA-F]{1,2})|\\([0-7]{1,3})")
_ANSI_C_KEEP = re.compile(r"[\w./-]")


def _legacy(body: re.Match) -> str:
    # Preserve every deny produced by the earlier restricted grammar.
    def decode(m: re.Match) -> str:
        ch = chr(int(m[1], 16) if m[1] else int(m[2], 8))
        return ch if ch == "\0" or _ANSI_C_KEEP.fullmatch(ch) else "_"

    return _ANSI_C_ESCAPE.sub(decode, body[1]).partition("\0")[0]


def _line_index(text: str):
    # Look up nested here-document ends without rescanning the remaining input.
    index: tuple[dict, dict] = ({}, {})
    start = 0
    for line in text.split("\n"):
        span = (start, start + len(line))
        for table, key in zip(index, (line, line.lstrip("\t"))):
            table.setdefault(key, []).append(span)
        start = span[1] + 1
    return index


def _edits(text: str, quoted: bool):
    """Yield nonoverlapping replacements. Each scope has a closer, a read
    limit and the position after its delimiter. Nested substitutions open
    new command scopes even inside double quotes and expanding documents."""
    n = len(text)
    stack = [("", n, n)]
    pending = deque()
    lines = None
    i = 0
    while i < n:
        if not quoted:
            marker = _START.search(text, i)
            if marker is None:
                break
            i = marker.start()
        closer, end, after = stack[-1]
        if i >= end:
            stack.pop()
            i = after
            continue
        c = text[i]
        pair = text[i : min(i + 2, end)]
        if pair == "$'" and closer not in ('"', "doc"):
            body = _BODY.match(text, i + 2, end)
            if body.end() == end or text[body.end()] != "'":
                i = end
                continue
            yield i, body.end() + 1, _ESCAPE.sub(_decode, body[0])
            i = body.end() + 1
            continue
        if pair == '$"' and closer not in ('"', "doc", "))"):
            yield i, i + 1, ""
            i += 1
            continue

        word = i == 0 or text[i - 1] in _WORD
        if c == "\\" or pair == "$$":
            i = min(i + 2, end)
            continue
        if c == "`":
            stop = _TICK.match(text, i + 1, end).end()
            stack.append(("`", stop, min(stop + 1, end)))
        elif pair == "$(" or (pair == "((" and word and closer in ("", ")", "`", "case")):
            arithmetic = pair == "((" or text.startswith("$((", i, end)
            stack.append(("))" if arithmetic else ")", end, end))
            i += 2 + (arithmetic and c == "$")
            continue
        elif pair == "${":
            stack.append(("}", end, end))
            i += 2
            continue
        elif closer == "doc":
            pass
        elif closer and (c == closer or (c == ")" and closer == "))")):
            stack.pop()
            i += 2 if closer == "))" and pair == "))" else 1
            continue
        elif closer == '"':
            pass
        elif c == "(" and closer in (")", "))"):
            stack.append((")", end, end))
        elif closer == "))":
            pass
        elif c == "'":
            close = text.find("'", i + 1, end)
            i = end if close < 0 else close + 1
            continue
        elif c == '"':
            stack.append(('"', end, end))
        elif closer == "}":
            pass
        elif word and text.startswith("case", i, end) and text[i + 4 : i + 5].isspace():
            stack.append(("case", end, end))
        elif word and closer == "case" and text.startswith("esac", i, end) and text[i + 4 : i + 5] in _WORD:
            stack.pop()
        elif c == "#" and word:
            i = _COMMENT.match(text, i, end).end()
            continue
        elif pair == "<<" and (doc := _DOC.match(text, i, end)):
            delimiter = doc[2].translate(str.maketrans("", "", "'\"\\"))
            if delimiter:
                pending.append((delimiter, delimiter != doc[2], bool(doc[1])))
            i = doc.end()
            continue
        elif c == "\n" and pending:
            name, literal, strip = pending.popleft()
            if lines is None:
                lines = _line_index(text)
            spans = lines[strip].get(name, [])
            idx = bisect.bisect_right(spans, (i + 1, -1))
            stop, resume = spans[idx] if idx < len(spans) and spans[idx][1] <= end else (end, end)
            if literal:
                i = resume
                continue
            stack.append(("doc", stop, resume))
        i += 1


def quoted_readings(text: str, quoted: bool = True) -> tuple[str, ...]:
    """Read each scope once. Only a NUL requires a second interpretation."""
    parts = []
    uncut = None
    pos = 0
    for start, end, value in _edits(text, quoted):
        prefix = text[pos:start]
        if uncut is None and "\0" in value:
            uncut = parts.copy()
        parts.extend((prefix, value.partition("\0")[0]))
        if uncut is not None:
            uncut.extend((prefix, value.replace("\0", "_")))
        pos = end
    tail = text[pos:]
    first = "".join(parts) + tail
    return (first,) if uncut is None else (first, "".join(uncut) + tail)


def spellings(text: str):
    """Check both shell-aware and literal quote boundaries after the legacy reading."""
    return dict.fromkeys((_ANSI_C.sub(_legacy, text), *quoted_readings(text), *quoted_readings(text, quoted=False)))
