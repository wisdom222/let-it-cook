"""A Live act call over the line limit is refused whole: it never runs a prefix
and then reports success. Contributed by jiangjiangshishi123 (public #1118)."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from letitcook.capture.ring import FrameRing
from letitcook.clock import SessionClock
from letitcook.live.agent import ACT_LINE_LIMIT, TOOLS, LiveAgent
from letitcook.live.base import LiveEvent
from letitcook.live.fake import FakeLiveBackend
from letitcook.types import LiveResult
from test_task_note_ack import session


def recording_agent():
    """An agent whose session records every line sent and every turn taken."""
    act = AsyncMock(return_value=LiveResult("ok", ["press tab (ok)"]))
    turns: list[str] = []

    @contextmanager
    def live_turn():
        turns.append("taken")
        yield True

    session = SimpleNamespace(ring=FrameRing(), clock=SessionClock(), live_act=act, live_turn=live_turn, stopping=False)
    agent = LiveAgent(session, FakeLiveBackend(), SimpleNamespace(context=lambda: None), None)
    resolve = AsyncMock(side_effect=lambda line, **_: (line, None))
    agent._resolve_line = resolve
    return agent, act, turns, resolve


def test_the_limit_is_twelve_and_the_model_is_told():
    assert ACT_LINE_LIMIT == 12
    act = next(t for t in TOOLS if t.name == "act")
    assert f"at most {ACT_LINE_LIMIT}" in act.parameters["properties"]["lines"]["description"]


@pytest.mark.parametrize("multiline", [False, True])
@pytest.mark.parametrize("count", [13, 20])
def test_oversized_act_is_refused_before_any_line_is_sent(count, multiline):
    # Condition 1: no turn taken, no target looked up, nothing reaches the screen.
    agent, act, turns, resolve = recording_agent()
    lines = ["press tab"] * count
    result = asyncio.run(agent.tool_act("\n\n".join(lines) if multiline else lines))
    assert result["ok"] is False and result["done"] == []
    assert turns == []
    resolve.assert_not_awaited()
    act.assert_not_awaited()


@pytest.mark.parametrize("count", [13, 20])
def test_oversized_act_refusal_says_how_many_lines_are_allowed(count):
    # Condition 2: the refusal names the limit, not the size of the request.
    agent, _act, _turns, _resolve = recording_agent()
    result = asyncio.run(agent.tool_act(["press tab"] * count))
    assert result["error"] == f"act accepts at most {ACT_LINE_LIMIT} lines. No lines ran."
    assert str(count) not in result["error"]


@pytest.mark.parametrize("multiline", [False, True])
def test_a_batch_at_the_limit_runs_every_line(multiline):
    agent, act, turns, _resolve = recording_agent()
    lines = ["press tab"] * ACT_LINE_LIMIT
    result = asyncio.run(agent.tool_act("\n\n".join(lines) if multiline else lines))
    assert result == {"ok": True, "done": ["press tab (ok)"] * ACT_LINE_LIMIT}
    assert act.await_count == ACT_LINE_LIMIT
    assert turns == ["taken"]


def test_redelivered_oversized_call_never_runs_a_prefix():
    async def run():
        agent, act, turns, _resolve = recording_agent()
        event = LiveEvent("tool_call", name="act", call_id="a", args={"lines": ["press tab"] * 13})
        await agent._on_event(event)
        await asyncio.gather(*list(agent.tasks))
        await agent._on_event(event)
        await asyncio.gather(*list(agent.tasks))
        first, retry = agent.backend.results
        assert first == retry and not first[1]["ok"] and first[1]["done"] == []
        act.assert_not_awaited()
        assert turns == []
        corrected = await agent.tool_act(["press tab"])
        assert corrected["ok"]
        act.assert_awaited_once_with(["press tab"])

    asyncio.run(run())


def test_a_call_received_while_stopping_cannot_run_after_stop_finishes():
    async def run():
        agent, act, turns, _ = recording_agent()
        event = LiveEvent("tool_call", name="act", call_id="late", args={"lines": ["press tab"]})
        agent.s.stopping = True
        await agent._on_event(event)
        agent.s.stopping = False
        await asyncio.gather(*agent.tasks)
        await agent._on_event(event)
        await asyncio.gather(*agent.tasks)
        assert not turns and len(agent.backend.results) == 2
        assert all(reply["interrupted"] and not reply["ok"] for _, reply in agent.backend.results)
        act.assert_not_awaited()

    asyncio.run(run())


def test_waiting_for_a_reply_does_not_extend_the_checked_batch():
    agent, act, _turns, _resolve = recording_agent()
    lines = ["press tab"] * ACT_LINE_LIMIT

    async def acknowledge(_):
        lines.append("press right")
        return LiveResult("ok", ["press tab (ok)"])

    act.side_effect = acknowledge
    reply = asyncio.run(agent.tool_act(lines))
    assert reply["ok"] and len(reply["done"]) == act.await_count == ACT_LINE_LIMIT


@pytest.mark.parametrize(
    "lines",
    [
        {"press tab": True},
        ["press tab", 2],
        ["press tab", None],
        ["press tab", " "],
        ["press tab", "press up\npress down"],
    ],
)
@pytest.mark.parametrize("name", ["act", "draw"])
def test_malformed_batch_never_starts_an_earlier_line(lines, name):
    agent, act, turns, resolve = recording_agent()
    reply = asyncio.run(getattr(agent, f"tool_{name}")(lines))
    assert not reply["ok"] and not turns
    act.assert_not_awaited()
    resolve.assert_not_awaited()


@pytest.mark.parametrize("lines", [["press tab"] * 13, ["press tab", 2], {"press tab": True}, "press tab"])
def test_direct_batch_is_validated_before_waiting_for_a_fresh_frame(lines):
    async def run():
        async with session() as s:
            s.fresh = AsyncMock()
            s.request = AsyncMock(return_value={"ok": True})
            with pytest.raises(ValueError, match="invalid command batch"):
                await s.call("act", lines=lines)
            s.fresh.assert_not_awaited()
            s.request.assert_not_awaited()
            with pytest.raises(ValueError, match="invalid command batch"):
                await s.brain().raw(lines)
            s.request.assert_not_awaited()

    asyncio.run(run())


def test_direct_batch_does_not_grow_while_refreshing_or_looking_up_controls():
    async def run():
        async with session() as s:
            s.request = AsyncMock(return_value={"ok": True})
            lines = ["press tab"] * ACT_LINE_LIMIT
            s.fresh = AsyncMock(side_effect=lambda: lines.append("press right"))
            out = await s.call("act", lines=lines)
            assert out == ["press tab (ok)"] * ACT_LINE_LIMIT
            assert s.request.await_count == ACT_LINE_LIMIT

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply",
    [
        None,
        ["missing receipt"],
        {"ok": 1},
        {"ok": True, "error": "stale_target"},
        {"ok": False, "error": "input_unverified"},
        {"ok": False, "error": "post_failed", "observed": {"via": "pid-events"}},
        {"ok": False, "error": "ax_focus_failed", "observed": {"via": "ax-press"}},
    ],
)
def test_unknown_input_is_reported_without_echo_or_automatic_retry(reply):
    async def run():
        async with session() as s:
            s.modes, s.mode, s.target_app = {"background"}, "background", "Fixture"
            s.confirm = AsyncMock(return_value=True)
            s.request = AsyncMock(return_value=reply)
            b = s.brain()
            out = await b.raw(['type "sample draft"', "press tab"])
            assert s.request.await_count == len(out) == 1
            for line in [*out, *b.feedback]:
                assert "may have gone through" in line and "Check the app" in line
                assert "failed" not in line and "sample draft" not in line
            assert b._stopping() and not s.acted and b.last_input is None

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["focus failed (ok", "wait (ok, simulated", "label (pointer done", "busy (ok)"])
def test_client_failure_text_cannot_enable_the_next_line_or_hide_an_insert_error(reason):
    async def run():
        async with session() as s:
            s.modes, s.mode, s.target_app = {"background"}, "background", "Fixture"
            s.confirm = AsyncMock(return_value=True)
            s.request = AsyncMock(return_value={"ok": False, "error": reason})
            agent = LiveAgent(s, FakeLiveBackend(), None, None)
            result = await agent.tool_act(["press tab", "press right"])
            assert not result["ok"] and len(result["done"]) == s.request.await_count == 1
            assert result["error"] == f"press tab (error: {reason})"
            await (await s.insert_answer("sample"))
            assert s.request.await_count == 2 and not s.acted
            assert any(c.args == ("error",) and c.kwargs["code"] == "insert" for c in s.emit.await_args_list)

    asyncio.run(run())


def test_extra_action_on_one_line_stops_a_direct_batch_before_its_first_key():
    async def run():
        async with session() as s:
            s.request = AsyncMock(return_value={"ok": True})
            for line in ["wait 10 press tab", "double 2 3 click 4 5", "hold shift press a", "scroll 1 1 0 5 press tab"]:
                with pytest.raises(ValueError, match="invalid command batch"):
                    await s.brain().raw(["press tab", line])
            s.request.assert_not_awaited()

    asyncio.run(run())


def test_live_lost_receipt_stops_queued_and_new_calls_until_a_new_request():
    async def run():
        async with session() as s:
            s.modes, s.mode, s.target_app = {"background"}, "background", "Fixture"
            s.confirm = AsyncMock(return_value=True)
            backend = FakeLiveBackend()
            a = s.live = LiveAgent(s, backend, SimpleNamespace(context=lambda: None), None)
            sent, release = asyncio.Event(), asyncio.Event()
            posted = []

            async def request(key, kind, timeout, cmds):
                posted.append(cmds[0]["line"])
                sent.set()
                await release.wait()
                return None if len(posted) == 1 else {"ok": True}

            async def act(key, line="press tab"):
                await a._on_event(LiveEvent("tool_call", name="act", call_id=key, args={"lines": [line]}))

            s.request = request
            async with asyncio.timeout(2):
                await act("a", 'type "sample draft"')
                await sent.wait()
                await act("b")
                await asyncio.sleep(0)
                release.set()
                await asyncio.gather(*a.tasks)
                await act("c")
                await asyncio.gather(*a.tasks)
                assert posted == ['type "sample draft"']
                assert len(backend.results) == 3 and all(not r["ok"] for _, r in backend.results)
                assert "may have gone through" in str(backend.results) and "sample draft" not in str(backend.results)
                await a._on_event(LiveEvent("transcript_in", text="Press the right arrow", final=True))
                await act("d", "press right")
                await asyncio.gather(*a.tasks)
                assert posted == ['type "sample draft"', "press right"]
                assert backend.results[-1][1]["ok"]

    asyncio.run(run())
