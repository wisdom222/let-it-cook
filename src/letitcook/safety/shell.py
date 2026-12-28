"""Recognize disallowed shell text without running it or reading the filesystem."""

import re

_SHELL = r"(?:(?:ba|z|da|k|a|c|tc|mk|ya)?sh|fish)\b"
_FETCH = r"\b(?:curl|wget)\b"
_DECODER = r"\b(?:base64|xxd|openssl|uudecode)\b"
_FLAGS = rf"(?:(?!{_DECODER})[^\r\n;&|])*?"
_DECODE = (
    rf"\b(?:base64{_FLAGS}\s(?:-[a-z]*d[a-z]*|--decode)\b|xxd{_FLAGS}\s-[a-z]*r[a-z]*\b"
    rf"|openssl\s++(?:base64|enc)\b{_FLAGS}\s-d\b|uudecode\b)"
)
# An interpreter may read the pipe as data. Only a program from stdin counts here.
_INTERP = r"(?:python[0-9.]*|perl[0-9.]*|ruby|node(?:js)?|php[0-9.]*|osascript)\b"
_PS = r"(?:pwsh|powershell)(?:\.exe)?\b"
_STDIN = r"(?:-|/dev/stdin|/dev/fd/0|/proc/self/fd/0)(?=\s|$|[;&|)])"
_END = r"(?=\s*+(?:[;&|)#\r\n]|[0-9]*+>(?!=)|$))"
_STDIN_INTERP = (
    rf"{_INTERP}(?:\s++(?:-(?![a-z0-9]*[cemrp])[a-z0-9]++|--(?!eval|print|command)[\w-]++))*+"
    rf"(?:(?:\s++--)?\s++{_STDIN}|{_END})"
    rf"|{_PS}(?:\s++-(?!(?:c|command|commandwithargs|cwa|e|ec|encodedcommand|f|file)\b)\w++"
    r"(?:\s++(?!-)[^\s;&|()<>]++)?)*+"
    rf"(?:\s++(?:-(?:c|command|f|file)\s++)?{_STDIN}|{_END})"
)
_WRAP = (
    r"(?:env|command|exec|nohup|xargs|busybox|nice|setsid|time|stdbuf|timeout|sudo|doas|"
    r"caffeinate|unbuffer|arch|ionice|chrt|flock|parallel)"
)
_PIPE = r"(?<!\|)(?<!\|\s)\|(?!\|)&?"
_PATH = r"[^\s|;&()<>`]*/"
# Shells, wrappers and globbed executables. Never backtrack over pipe padding.
_TARGET = (
    r"(?:[({]\s*+)*+"
    rf"(?:(?:(?:{_PATH})?{_WRAP}\b[^|;&()\r\n]*?\s)?"
    rf"(?:(?:{_PATH})?{_SHELL}|[\"']?\$\{{?SHELL\b"
    r"|(?:source|\.)\s++(?:/dev/stdin|/dev/fd/0|/proc/self/fd/0|-)(?=\s|$|[;&|)])"
    rf"|\"[^\"\r\n]*/{_SHELL}\"|'[^'\r\n]*/{_SHELL}'"
    rf"|(?:`|\$\()[^`)|;&\r\n]*?\b{_SHELL})"
    rf"|(?:(?:{_PATH})?{_WRAP}\b(?:\s++(?:-[^\s]++|[0-9.]++|(?!-)[^\s/|;&()]*+/[^\s]*+))*\s++)?"
    rf"(?:{_PATH})?[\w.-]*+(?:[?*]|\[[^\]\s/]++\])[\w.?*\[\]-]*+(?=\s|$|[;&|)]))"
)
_INTERP_TARGET = (
    r"(?:[({]\s*+)*+"
    rf"(?:(?:{_PATH})?{_WRAP}\b[^|;&()\r\n]*?\s)?(?:{_PATH})?(?:{_STDIN_INTERP})"
)
_OPEN = r"(?:\$\(|<\(|(?<![\w\]])=\(|`)"
_STARTER = rf"(?:\b{_SHELL}|\beval\b|\bsource\b|(?:^|(?<=[\s;&|(]))\.(?=\s))"
# Keep option scans disjoint and stop at the next possible starter.
_INTERP_RUNS = (
    rf"(?<!-)\b(?:{_INTERP}|{_PS})(?:\s++-[\w-]++)*+"
    rf"(?:\s++-(?=\s|<))?(?:\s++|\s*+<(?:<<)?\s*+)[\"']?{_OPEN}"
)
_NEXT = re.compile(rf"(?:(?!{_OPEN}|{_STARTER})[^;&|\r\n])*+{_OPEN}", re.I | re.M)
_PROGRAM = re.compile(rf"({_STARTER}{_NEXT.pattern})|{_INTERP_RUNS}", re.I | re.M)
_BODY = re.compile(r"[^)`]*+")
_SOURCE = re.compile(rf"{_FETCH}|{_DECODE}", re.I)
_DOWNLOAD = re.compile(_FETCH, re.I)
_REMOTE_SCRIPT = re.compile(
    rf"{_FETCH}(?:(?!{_FETCH})[^\r\n])*?(?:{_PIPE}|>\()\s*+{_TARGET}"
    rf"|{_FETCH}\s++[^|\s](?:(?!{_FETCH})[^\r\n])*?(?:{_PIPE}|>\()\s*+{_INTERP_TARGET}"
    rf"|(?>{_DECODE})(?:(?!{_DECODER})[^\r\n])*?(?:{_PIPE}|>\()\s*+(?:{_TARGET}|{_INTERP_TARGET})"
    rf"""|(?:^|[;&|({{]|\b(?:then|do|else|exec|command)\s)\s*+["']?\$\(\s*+(?:{_PATH})?{_FETCH}""",
    re.I | re.M,
)


def _substitution(text: str) -> bool:
    # Nested openers share the same first closing delimiter. Inspect that
    # span once, even if the proposed text ends before any delimiter.
    checked = 0
    for start in _PROGRAM.finditer(text):
        if start.end() <= checked:
            continue
        group = start
        while group:
            checked = _BODY.match(text, group.end()).end()
            if _SOURCE.search(text, group.end(), checked):
                return True
            group = start[1] and _NEXT.match(text, checked + 1)
    return False


_LINES = re.compile(r"[\r\n]++")
_WORDS = re.compile(r"""[^\s|<>'"]++""")
_SAVE = re.compile(
    r"""(?:(?<!\S)(?:--output(?:-document)?[=\s]|-[a-np-z0-9]*+o)|(?<!>)>++)\s*+['"]?([^\s|<>'"]++)""", re.I
)
_SKIP = re.compile(rf"{_WRAP}|-.*|\d+(?:\.\d+)?|\w+=.*", re.I)
_RUN = re.compile(rf"{_SHELL}|{_INTERP}|source|\.", re.I)


def _runs_saved(line: str) -> bool:
    """Compare only program names, never arbitrary arguments or file contents."""
    saved = set()
    for command in re.split(r"[;&]+", line.lower()):
        writing = False
        for stage in command.split("|"):
            args = iter(_WORDS.findall(stage))
            first = next((w for w in args if not _SKIP.fullmatch(w.rpartition("/")[2])), "")
            name = first.rpartition("/")[2]
            if saved and "/" in first and name in saved:
                return True
            if saved and _RUN.fullmatch(name):
                program = next((w for w in args if not w.startswith("-")), "")
                if program.rpartition("/")[2] in saved:
                    return True
            fetch = name in ("curl", "wget")
            writing |= fetch
            if writing:
                paths = _SAVE.findall(stage)
                if (fetch and not paths) or name == "tee":
                    paths.extend(w for w in args if not w.startswith("-") and (name == "tee" or "/" in w))
                for path in paths:
                    if leaf := path.partition("?")[0].partition("#")[0].rpartition("/")[2]:
                        saved.add(leaf)
    return False


_KEY = re.compile(r"\.ssh/(?:(?:id_[\w-]++|[\w.-]*_key|identity)(?:\.pem)?(?![\w.-])|\*)", re.I)
_SEND = re.compile(rf"{_FETCH}|\b(?:ncat|nc|netcat|socat|telnet)\b|/dev/(?:tcp|udp)/", re.I)
_LOCAL_DENY = re.compile(
    r"rm\s++-(?=[a-z]*r)[a-z]*f|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|"
    r"\bdiskutil\s+erase|csrutil\s+disable",
    re.I | re.M,
)

# Match recursive deletion or every entry in a directory. Preserve the
# existing hard block on combined recursive and force flags even after git.
_RECURSIVE = r"(?:-[a-qs-z]*+r[a-z]*+|--recursive)\b"
_REMOVE = re.compile(
    r"(?:(\bgit)[ \t]++|(?<![^\s;&|(`/]))rm\s++(?:-(?:[a-qs-z]*+|-(?!recursive\b)[a-z-]*+)\s++)*+"
    rf"(?:{_RECURSIVE}|(?:[^\s;&|'\"`/]*+/)*+\*(?=[\s;&|)`]|$))",
    re.I,
)
_HOME = r"""['"]?(?:/|~/?|\$(?:HOME|\{HOME\})/?)"""
_OWNER = r"\b(?:chmod|chown|chgrp)\b"
# Stop before another command of the same kind so repeated input stays linear.
_ARGS = rf"(?:(?!{_OWNER})[^\s;&|]++\s++)*?"
_END_CMD = r"(?=[ \t]*+(?:$|[;&|)#]))"
_SYSTEM = re.compile(
    rf"{_OWNER}\s++(?>{_ARGS}{_RECURSIVE}\s++){_ARGS}{_HOME}\*?['\"]?(?=[\s;&|)`]|$)"
    rf"|\bfind\s++(?:-[hlp]\s++)*+(?:{_HOME}|['\"]?/Users/?)['\"]?\s"
    r"(?:(?!\bfind\b)[^;&|\r\n])*?(?<!\S)-(?:delete\b|exec(?:dir)?\s++(?:[^\s;&|]*/)?rm\b)"
    r"|\bdd\b(?:(?!\bdd\b)[^;&|\r\n])*?\sof=['\"]?/dev/(?!null\b|zero\b|std(?:in|out|err)\b|tty|fd/)"
    r"|(?:^|[;&|(`{])[ \t]*+(?:[^\s;&|()<>`'\"{]*/)?"
    rf"(?:shutdown(?:\s++(?:-[a-z]++|now\b|\+?\d++\b)|{_END_CMD})|(?:reboot|halt|poweroff)(?:\s++-|{_END_CMD}))",
    re.I | re.M,
)
# Most proposed text is prose. Keep the same Unicode matching as the rules.
_TOOLS = re.compile(
    r"rm\s|csrutil|:\(\)|\b(?:sudo|mkfs|diskutil|chmod|chown|chgrp|find|dd|shutdown|halt|reboot|poweroff)\b"
    rf"|{_FETCH}|{_DECODER}|\.ssh/"
)
_UNICODE_TOOLS = re.compile(_TOOLS.pattern, re.I)


def dangerous_text(normalized: str) -> bool:
    if not (_TOOLS.search(normalized.lower()) if normalized.isascii() else _UNICODE_TOOLS.search(normalized)):
        return False
    if (
        _LOCAL_DENY.search(normalized)
        or _SYSTEM.search(normalized)
        or any(not m[1] for m in _REMOVE.finditer(normalized))
    ):
        return True
    if _KEY.search(normalized) and any(_KEY.search(line) and _SEND.search(line) for line in _LINES.split(normalized)):
        return True
    if not _SOURCE.search(normalized):
        return False
    return (
        bool(_REMOTE_SCRIPT.search(normalized))
        or (("(" in normalized or "`" in normalized) and _substitution(normalized))
        or any(_DOWNLOAD.search(line) and _runs_saved(line) for line in _LINES.split(normalized))
    )
