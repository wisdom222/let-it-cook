"""An MCP `decide` sends the newest frames to the decider's model, so the menu
bar must not read idle meanwhile (#108 review note): the session shows
Thinking for the call and goes back to Listening, and a running task keeps
its own label."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from letitcook.config import Config
from letitcook.server.session import Session
from letitcook.types import Frame

QUESTION = {"name": "q", "kind": "predicate", "instructions": "Is a dialog open?"}


@pytest.fixture(autouse=True)
def active_desktop(monkeypatch):
    monkeypatch.setattr("letitcook.capture.displays.desktop_active", lambda: True)


def session(cfg):
    """A local session with a fake capture and one frame: no real screen
    capture, so the result does not depend on the screen or on test order."""
    s = Session(cfg)
    s.capture = SimpleNamespace(stop=Mock())
    s.ring.push(Frame(b"\xff\xd8jpeg", 64, 40, s.clock.now()))
    return s


def labels(session):
    return [c.kwargs["label"] for c in session.emit.await_args_list if c.args == ("computer.label.updated",)]


@pytest.mark.parametrize("busy", [False, True])
def test_direct_input_is_frozen_before_waiting_and_rechecks_the_turn(busy):
    async def run():
        s = session(Config(provider="fake", decider="local"))
        lines = ["click 1 2"]
        raw = AsyncMock(return_value=["simulated"])
        s.brain = lambda: SimpleNamespace(raw=raw)

        async def wait():
            lines[0] = "press return"
            if busy:
                s.job = asyncio.create_task(asyncio.sleep(60))
            return s.ring.newest()

        s.ring.wait_first = wait
        try:
            if busy:
                with pytest.raises(ValueError, match="busy"):
                    await s.call("act", lines=lines)
                raw.assert_not_called()
            else:
                assert await s.call("act", lines=lines) == ["simulated"]
                assert raw.await_args.args == (("click 1 2",),)
        finally:
            await s.close()

    asyncio.run(run())


def test_decide_shows_thinking_then_listening():
    async def run():
        s = session(Config(decider="fake"))
        s.emit = AsyncMock()
        try:
            answers = await s.call("decide", questions=[QUESTION])
            assert answers and answers[0]["name"] == "q"
            assert labels(s) == ["Thinking", "Listening"] and s.status == "Listening"
        finally:
            await s.close()

    asyncio.run(run())


def test_decide_during_a_task_keeps_the_task_label():
    async def run():
        s = session(Config(decider="fake"))
        s.emit = AsyncMock()
        s.status = "Working"
        try:
            await s.call("decide", questions=[QUESTION])
            assert labels(s) == [] and s.status == "Working"
        finally:
            await s.close()

    asyncio.run(run())


def test_a_failed_decide_still_goes_back_to_listening():
    async def run():
        s = session(Config(decider="fake"))
        s.emit = AsyncMock()
        try:
            try:
                await s.call("decide", questions=[{"name": "q"}])  # malformed: no kind
            except TypeError:
                pass
            assert s.status == "Listening"
        finally:
            await s.close()

    asyncio.run(run())
