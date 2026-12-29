"""Agent CLIs signed in on this computer, with fake CLIs in a throwaway home.

No real codex, claude or agy runs: PATH is empty and the fakes sit in the home's
~/.local/bin, which is searched first. Each fake is a tiny shell script."""

from __future__ import annotations

import stat
import subprocess
import time
from pathlib import Path

import pytest

from letitcook import accounts


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(accounts.chatgpt, "_candidate_dirs", lambda h: [str(h / ".local/bin")])
    (tmp_path / ".local/bin").mkdir(parents=True)
    return tmp_path


def fake(home: Path, name: str, script: str) -> None:
    p = home / ".local/bin" / name
    p.write_text('#!/bin/sh\n[ "$1" = --prepare-test ] && exit 0\n' + script + "\n")
    p.chmod(0o755)


def by_id(cli_id: str) -> accounts.AgentCLI:
    return next(c for c in accounts.CLIS if c.id == cli_id)


def only(*ids: str) -> tuple[accounts.AgentCLI, ...]:
    return tuple(by_id(i) for i in ids)


def detect(home: Path, clis=accounts.CLIS, timeout: float = 3, **env: str) -> dict[str, str]:
    results = accounts.detect(clis, env={"HOME": str(home), "PATH": "", **env}, home=home, timeout=timeout)
    return {name: result.state for name, result in results.items()}


def test_signed_in_signed_out_and_missing(home):
    fake(home, "codex", '[ "$1 $2" = "login status" ] && echo "Logged in using ChatGPT" && exit 0; exit 9')
    fake(home, "claude", '[ "$1 $2" = "auth status" ] || exit 9; echo \'{"loggedIn": false}\'')
    # Only fakes under this home may be found: skip agy (a real one may be installed).
    found = detect(home, only("codex", "claude"))
    assert found == {"codex": accounts.SIGNED_IN, "claude": accounts.SIGNED_OUT}


def test_duplicate_requests_and_incomplete_status(home):
    fake(
        home,
        "codex",
        "echo x >> calls; echo 'Logged in with ChatGPT'; /usr/bin/head -c 70000 /dev/zero; echo 'Not logged in'",
    )
    result = detect(home, only("codex", "codex"))
    assert (home / "calls").read_text() == "x\n"
    assert result == {"codex": accounts.UNKNOWN}


def test_missing_cli(home):
    assert detect(home) == {c.id: accounts.MISSING for c in accounts.CLIS}


def prepare(home):
    # Keep macOS's first launch check of a new file outside the measured interval.
    for name in ("codex", "claude", "agy"):
        subprocess.run([home / ".local/bin" / name, "--prepare-test"], env={}, cwd=home, check=True, timeout=30)


def test_every_status_command(home):
    fake(home, "codex", 'echo "Logged in using an API key - sk-***"')
    fake(
        home,
        "claude",
        '[ "$1 $2" = "auth status" ] || exit 9; echo \'note\'; echo \'{"loggedIn": true, "subscriptionType": "max"}\'',
    )
    fake(home, "agy", '[ "$1 $2" = "login --status" ] && exit 0; exit 1')
    prepare(home)
    found = detect(home)
    assert found == {"codex": accounts.API_KEY_ONLY, "claude": accounts.SIGNED_IN, "antigravity": accounts.SIGNED_IN}
    lines = accounts.summary({name: accounts.Status(state) for name, state in found.items()})
    assert not any("max" in line or "sk-" in line for line in lines)  # only categories
    assert "Anthropic API key" in lines[1]


def test_a_hanging_cli_times_out_without_holding_up_the_others(home):
    fake(home, "codex", "exec sleep 30")
    fake(home, "claude", "sleep 30 &\nwait")  # leaves a child holding the pipe
    fake(home, "agy", "exit 0")
    prepare(home)
    timeout = 4
    start = time.monotonic()
    found = detect(home, timeout=timeout)
    took = time.monotonic() - start
    assert found == {"codex": accounts.TIMED_OUT, "claude": accounts.TIMED_OUT, "antigravity": accounts.SIGNED_IN}
    # In turn, the two hanging probes alone would take 2 x timeout.
    assert took < 2 * timeout - 1, f"probes ran in turn or waited past the deadline: {took:.1f}s"


def test_the_child_gets_no_keys(home):
    fake(home, "claude", '[ -z "$ANTHROPIC_API_KEY$OPENAI_API_KEY" ] || exit 3; echo \'{"loggedIn": true}\'')
    found = detect(home, only("claude"), ANTHROPIC_API_KEY="sk-test", OPENAI_API_KEY="sk-test")
    assert found == {"claude": accounts.SIGNED_IN}


def test_only_the_matching_cli_sees_its_config(home):
    fake(home, "codex", '[ "$CODEX_HOME:$CLAUDE_CONFIG_DIR" = "A:" ] || exit 1; echo "Logged in using ChatGPT"')
    fake(home, "claude", """[ "$CODEX_HOME:$CLAUDE_CONFIG_DIR" = ":B" ] || exit 1; echo '{"loggedIn":true}'""")
    fake(home, "agy", '[ -z "$CODEX_HOME$CLAUDE_CONFIG_DIR" ]')
    found = detect(home, CODEX_HOME="A", CLAUDE_CONFIG_DIR="B")
    assert found == {c.id: accounts.SIGNED_IN for c in accounts.CLIS}


def test_an_untrusted_cli_is_never_run(home, monkeypatch):
    marker = home / "ran"
    fake(home, "agy", f"touch {marker}; exit 0")
    folder = home / ".local/bin"
    folder.chmod(folder.stat().st_mode | stat.S_IWOTH)  # world-writable: anyone could swap it
    try:
        assert detect(home, only("antigravity")) == {"antigravity": accounts.MISSING}
    finally:
        folder.chmod(0o755)
    assert not marker.exists()
    # A relative or current-folder PATH entry is never searched.
    monkeypatch.chdir(folder)
    assert accounts.check(by_id("antigravity"), {"PATH": ".:bin"}, home / "nobody", 1).state == accounts.MISSING


def test_classify_keeps_a_category_only():
    claude = by_id("claude").classify
    assert claude(0, '{"loggedIn": true}') == accounts.SIGNED_IN
    for malformed in ("not json", "} warning {", '{"loggedIn":1}', "[" * 2000):
        assert claude(0, malformed) == accounts.UNKNOWN
    assert claude(0, '{"loggedIn": "yes"}') == accounts.UNKNOWN
    assert claude(1, '{"loggedIn": true}') == accounts.SIGNED_OUT
    assert by_id("codex").classify(1, "Not logged in") == accounts.SIGNED_OUT
    assert by_id("antigravity").classify(2, "") == accounts.SIGNED_OUT


def test_doctor_lines_come_from_detect_only():
    lines = accounts.summary({"codex": accounts.Status(accounts.SIGNED_IN)})
    assert lines[0] == "ChatGPT (codex): signed in; use provider chatgpt: (no API key)"
    assert lines[1] == "Claude (claude): not found"
    assert lines[2] == "Antigravity (agy): not found"
