"""Neither the agent nor the user can pre-answer a terminal prompt by typing ahead."""

from __future__ import annotations

import asyncio
import io
import os
import stat
import sys


def discard_typeahead(stream=None) -> None:
    """Fail closed on a terminal flush error. Preserve redirected answers."""
    stream = sys.stdin if stream is None else stream
    if stream is None or not stream.isatty():
        return
    import termios

    termios.tcflush(stream.fileno(), termios.TCIFLUSH)


async def read_answer(prompt: str) -> str:
    """Wait for one answer without leaving a blocking reader after Stop."""
    discard_typeahead()
    try:
        fd = sys.stdin.fileno()
    except io.UnsupportedOperation:
        fd = None
    if fd is None or stat.S_ISREG(os.fstat(fd).st_mode):
        return input(prompt)  # in-memory input or a regular file

    print(prompt, end="", flush=True)
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()
    line = bytearray()
    while True:
        # A pipe can have part of an answer or several replies queued. Read
        # only what is ready and leave the next reply for its own prompt.
        loop.add_reader(fd, ready.set)
        try:
            await ready.wait()
        finally:
            loop.remove_reader(fd)
        ready.clear()
        char = os.read(fd, 1)
        if not char and not line:
            raise EOFError
        if not char or char == b"\n":
            return line.decode()
        line.extend(char)


def ask_line(prompt: str) -> str:
    """Synchronous startup prompt, before the CLI event loop starts."""
    return asyncio.run(read_answer(prompt))
