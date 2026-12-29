"""Agent CLIs signed in on this computer ("Signed in on this Mac").

Runs each CLI's own status command, all at once, each with its own
deadline: `codex login status`, `claude auth status`, `agy login --status`.
Same boundary as the ChatGPT plan provider (providers/chatgpt.py):

- The CLI is found in the usual install folders, then absolute PATH folders
  (never empty, relative or current-folder entries), and run only if
  `trusted_executable` passes, with a trimmed environment (no API keys) and the
  home folder as working folder.
- Let it Cook never reads, copies or opens another tool's credential files or
  tokens; the CLI keeps its own state. The output is reduced to a category and
  dropped (it can hold an email address or a masked key).

Only a ChatGPT sign-in can be used as a model today (`chatgpt:`). Anthropic's
terms do not let other apps route requests through a Claude Free, Pro, Max or
Ultra plan, so a signed-in Claude Code leads to an Anthropic API key instead.
There is no Antigravity route yet. Kept in step with
app/Sources/LetItCookCore/AgentAccounts.swift.
"""

from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .providers import chatgpt

TIMEOUT = 5.0  # seconds per status command
LIMIT = 64 * 1024  # retain this many bytes while draining the pipe

SIGNED_IN, API_KEY_ONLY, SIGNED_OUT, UNKNOWN, TIMED_OUT, MISSING = (
    "signed-in",
    "api-key-only",
    "signed-out",
    "unknown",
    "timed-out",
    "missing",
)


def _classify_codex(code: int, text: str) -> str:
    t = text.lower()
    if code != 0 or "not logged in" in t:
        return SIGNED_OUT
    if "api key" in t:
        return API_KEY_ONLY
    if any(line.strip() in ("logged in using chatgpt", "logged in with chatgpt") for line in t.splitlines()):
        return SIGNED_IN
    return UNKNOWN


def _classify_claude(code: int, text: str) -> str:
    if code != 0:
        return SIGNED_OUT
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start : end + 1]) if 0 <= start < end else None
    except (ValueError, RecursionError):
        return UNKNOWN
    logged_in = data.get("loggedIn") if isinstance(data, dict) else None
    if not isinstance(logged_in, bool):
        return UNKNOWN
    return SIGNED_IN if logged_in else SIGNED_OUT


def _classify_exit(code: int, text: str) -> str:
    return SIGNED_IN if code == 0 else SIGNED_OUT


@dataclass(frozen=True)
class AgentCLI:
    id: str
    binary: str
    args: tuple[str, ...]
    account: str  # what the account is called
    route: str  # what using it means in Let it Cook
    classify: Callable[[int, str], str]


CLIS = (
    AgentCLI("codex", "codex", ("login", "status"), "ChatGPT", "provider chatgpt: (no API key)", _classify_codex),
    AgentCLI(
        "claude",
        "claude",
        ("auth", "status"),
        "Claude",
        "an Anthropic API key (other apps may not use a Claude plan)",
        _classify_claude,
    ),
    AgentCLI(
        "antigravity",
        "agy",
        ("login", "--status"),
        "Antigravity",
        "a Gemini API key (no Antigravity route yet)",
        _classify_exit,
    ),
)


@dataclass(frozen=True)
class Status:
    state: str
    path: str | None = None


def run_status(argv: list[str], env: dict[str, str], cwd: str, timeout: float = TIMEOUT) -> tuple[int, str] | None:
    """(exit code, output) or None when it could not start or ran past `timeout`.
    The CLI runs in its own process group, so a child it left behind is stopped too."""
    try:
        p = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
    except OSError:
        return None
    deadline = time.monotonic() + timeout
    data = bytearray()
    with p.stdout:
        poll = select.poll()
        poll.register(p.stdout, select.POLLIN)
        try:
            while (remaining := deadline - time.monotonic()) > 0 and poll.poll(remaining * 1000):
                block = os.read(p.stdout.fileno(), 8192)
                if not block:
                    code = p.wait(timeout=max(0, deadline - time.monotonic()))
                    return code, data.decode("utf-8", "replace")
                if len(data) < LIMIT:
                    data.extend(block[: LIMIT - len(data)])
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        p.kill()
    p.wait()
    return None


def check(cli: AgentCLI, env: dict[str, str], home: Path, timeout: float) -> Status:
    explicit = env.get("LET_IT_COOK_CODEX_BIN", "") if cli.id == "codex" else ""
    exe = chatgpt.find_cli(cli.binary, env, home, explicit)
    if not exe:
        return Status(MISSING)
    child = chatgpt.child_env(exe, env, home)
    if cli.id != "codex":
        child.pop("CODEX_HOME", None)
    if cli.id == "claude" and "CLAUDE_CONFIG_DIR" in env:
        child["CLAUDE_CONFIG_DIR"] = env["CLAUDE_CONFIG_DIR"]
    r = run_status([exe, *cli.args], child, str(home), timeout)
    if r is None:
        return Status(TIMED_OUT, exe)
    # A full buffer may be missing a later sign-out or API-key status.
    state = UNKNOWN if len(r[1].encode()) >= LIMIT else cli.classify(*r)
    return Status(state, exe)


def detect(
    clis: tuple[AgentCLI, ...] = CLIS,
    env: dict[str, str] | None = None,
    home: Path | None = None,
    timeout: float = TIMEOUT,
    codex_bin: str = "",
) -> dict[str, Status]:
    """Run each status command once. Keep only its category and trusted path."""
    env = dict(os.environ if env is None else env)
    if codex_bin:
        env["LET_IT_COOK_CODEX_BIN"] = codex_bin
    home = home or Path.home()
    clis = tuple(dict.fromkeys(clis))
    out: dict[str, Status] = {}
    threads = [
        threading.Thread(target=lambda c=c: out.__setitem__(c.id, check(c, env, home, timeout)), daemon=True)
        for c in clis
    ]
    for t in threads:
        t.start()
    deadline = time.monotonic() + timeout + 3
    for t in threads:
        t.join(max(0, deadline - time.monotonic()))
    return {c.id: out.get(c.id, Status(TIMED_OUT)) for c in clis}


def summary(found: dict[str, Status]) -> list[str]:
    """Plain lines for `let-it-cook doctor`: what is signed in and what Let it Cook does with it."""
    words = {
        SIGNED_IN: "signed in",
        API_KEY_ONLY: "signed in with an API key",
        SIGNED_OUT: "not signed in",
        UNKNOWN: "sign-in state unknown",
        TIMED_OUT: f"no answer within {TIMEOUT:g} s",
        MISSING: "not found",
    }
    lines = []
    for c in CLIS:
        state = found.get(c.id, Status(MISSING)).state
        line = f"{c.account} ({c.binary}): {words[state]}"
        if state == SIGNED_IN:
            line += f"; use {c.route}"
        lines.append(line)
    return lines
