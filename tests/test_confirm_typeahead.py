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


@pytest.mark.parametrize("pipe", [False, True])
def test_cancelled_prompt_does_not_keep_the_cli_alive(tty, monkeypatch, pipe):
    master = tty()
    if pipe:
        reader, writer = os.pipe()
        stream = os.fdopen(reader)
        monkeypatch.setattr(sys, "stdin", stream)
        os.write(writer, b"y")  # even a partial answer must not block Stop
    forced = threading.Event()

    def rescue():
        forced.set()
        os.write(writer if pipe else master, b"\n")

    async def run():
        cmd = parse_line("press return")
        job = asyncio.create_task(terminal_confirm(cmd, Verdict("confirm", reason="review")))
        text = b""
        async with asyncio.timeout(1):
            while b"[y/N] " not in text:
                if select.select([master], [], [], 0)[0]:
                    text += os.read(master, 1024)
                await asyncio.sleep(0.001)
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job

    timer = threading.Timer(2, rescue)
    timer.start()
    try:
        asyncio.run(run())  # shuts down the default executor too
        assert not forced.is_set()
    finally:
        timer.cancel()
        timer.join()
        if pipe:
            stream.close()
            os.close(writer)


@pytest.mark.parametrize("pipe", [False, True])
def test_redirected_answers_stay_in_order_across_prompts(tmp_path, monkeypatch, pipe):
    from letitcook.safety.terminal import ask_line

    answers = b"live\nyes\nn\ny"
    if pipe:
        reader, writer = os.pipe()
        os.write(writer, answers)
        os.close(writer)
        source = os.fdopen(reader)
    else:
        path = tmp_path / "answers"
        path.write_bytes(answers)
        source = path.open()
    with source:
        monkeypatch.setattr(sys, "stdin", source)
        assert ask_line("Start? ") == "live"
        assert [confirm_send() for _ in range(4)] == [True, False, True, False]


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


@pytest.mark.parametrize(
    "reply, expected", [(b"\n", False), (b"live\n", False), (b"share\n", True), (b"remember\n", True)]
)
def test_screen_sharing_requires_a_fresh_terminal_answer(tty, tmp_path, reply, expected):
    from letitcook.safety.sharing import approve_screen
    from letitcook.types import DisplayGeometry

    args = cli.build_parser().parse_args(["run", "--text", "hello"])
    cfg = cli.Config(provider="fake:demo", data_dir=str(tmp_path))
    master = tty()
    os.write(master, b"remember\n")
    reader = answer_when_prompted(master, b"Return cancels.", reply)
    assert (
        asyncio.run(asyncio.wait_for(approve_screen(args, cfg, DisplayGeometry(7, 0, 0, 1440, 900), "local"), 3))
        is expected
    )
    reader.join(5)
    assert (tmp_path / "cli-sharing").exists() is (reply == b"remember\n")
