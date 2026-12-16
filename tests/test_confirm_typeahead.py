"""Issue #328: a terminal confirmation never reads keys that were waiting
before it opened. A `y` and Return typed into the terminal earlier (the agent
typing while the terminal was in front, or the user typing ahead) must not
approve the next prompt. Keys typed after the prompt opens still answer it,

Pseudo-terminals stand in for the user's terminal; no real app is touched."""

from __future__ import annotations

import asyncio
import io
import os
import select
import sys
import threading
import time
from unittest.mock import AsyncMock

import pytest

from letitcook import cli
from letitcook.commands import parse_line
from letitcook.safety import terminal_confirm
from letitcook.safety.gate import Verdict


@pytest.fixture
def tty(monkeypatch):
    """stdin and stdout on the slave side of a pty; yields the master fd,
    the keyboard side the test types on. Returns a function the test calls
    to switch stdin and stdout over: pytest's own capture sets sys.stdout
    again when the test body starts, so a fixture cannot do it."""
    master, slave = os.openpty()
    stdin = os.fdopen(slave, "r")
    stdout = os.fdopen(os.dup(slave), "w")

    def attach() -> int:
        monkeypatch.setattr(sys, "stdin", stdin)
        monkeypatch.setattr(sys, "stdout", stdout)
        return master

    yield attach
    monkeypatch.undo()
    stdin.close()
    stdout.close()
    os.close(master)


def answer_when_prompted(master: int, marker: bytes, reply: bytes) -> threading.Thread:
    """Type `reply` on the terminal once `marker` (the prompt) is on screen,
    so it lands after the prompt opened."""

    def run() -> None:
        seen = b""
        deadline = time.monotonic() + 10
        try:
            while marker not in seen and time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    seen += os.read(master, 1024)
            if marker in seen:
                os.write(master, reply)
        except (OSError, ValueError):
            return  # the test ended and closed the terminal

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def confirm_send() -> bool:
    cmd = parse_line("press return")
    assert cmd.verb == "press"
    return asyncio.run(terminal_confirm(cmd, Verdict("confirm", reason="sends a message")))


@pytest.mark.parametrize("reply", [b"\n", b"n\n"])
def test_a_yes_typed_before_the_prompt_opens_does_not_approve(tty, reply):
    master = tty()
    os.write(master, b"y\n")  # waiting in the terminal before the prompt
    reader = answer_when_prompted(master, b"[y/N] ", reply)
    assert confirm_send() is False
    reader.join(5)


def test_a_yes_typed_after_the_prompt_opens_approves(tty):
    reader = answer_when_prompted(tty(), b"[y/N] ", b"y\n")
    assert confirm_send() is True
    reader.join(5)


def test_only_the_keys_before_the_prompt_are_dropped(tty):
    master = tty()
    os.write(master, b"n\n")  # an earlier no is dropped too; the answer after the prompt counts
    reader = answer_when_prompted(master, b"[y/N] ", b"yes\n")
    assert confirm_send() is True
    reader.join(5)


def test_a_flush_that_fails_does_not_approve(tty, monkeypatch):
    import termios

    def broken(*_):
        raise termios.error(5, "Input/output error")

    monkeypatch.setattr(termios, "tcflush", broken)
    master = tty()
    os.write(master, b"y\n")
    assert confirm_send() is False


def test_piped_stdin_is_read_as_before(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    import termios

    monkeypatch.setattr(termios, "tcflush", lambda *_: pytest.fail("flushed a pipe"))
    assert confirm_send() is True
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert confirm_send() is False  # EOF still means no


def test_the_live_prompt_ignores_live_typed_before_it(tty, monkeypatch):
    start = AsyncMock(return_value=0)
    monkeypatch.setattr(cli, "_run_async", start)
    master = tty()
    os.write(master, b"live\n")
    reader = answer_when_prompted(master, b"to continue: ", b"\n")
    assert cli.main(["run", "--provider", "ollama:test", "--live", "--text", "hi"]) == 2
    reader.join(5)
    start.assert_not_awaited()


def test_the_live_prompt_still_takes_live_typed_after_it(tty, monkeypatch):
    start = AsyncMock(return_value=0)
    monkeypatch.setattr(cli, "_run_async", start)
    reader = answer_when_prompted(tty(), b"to continue: ", b"live\n")
    assert cli.main(["run", "--provider", "ollama:test", "--live", "--text", "hi"]) == 0
    reader.join(5)
    start.assert_awaited_once()
