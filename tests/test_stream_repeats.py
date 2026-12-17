"""A streamed plan never runs the same action twice: repeated and reordered
chunks, a reply that starts over (reconnect, retried turn), a tool call
delivered again (Codex, Live) each run a line once."""

import asyncio

import pytest

from letitcook.brain.stream_guard import StreamGuard
from letitcook.live.base import LiveEvent
from letitcook.providers.base import Delta
from letitcook.providers.fake import FakeProvider, unreliable
from test_brain import _clicks, _live

PLAN = 'click 100 200\ntype "cats"\nclick 300 400\npress return\ndone "searched"\n'


def _typed(backend):
    return [e.text for e in backend.posted if e.kind == "unicode"]


# ------------------------------------------------------------- the guard alone


def _through(chunks):
    g = StreamGuard()
    return "".join(g.feed(c) for c in chunks), g


@pytest.mark.parametrize("seed", range(40))
def test_unreliable_delivery_comes_out_once_and_in_order(seed):
    chunks = unreliable(PLAN, 4, seed)
    assert "".join(chunks) != PLAN  # the fake really repeats or reorders
    text, g = _through(chunks)
    assert text == PLAN and g.missing == 0 and g.diverged is None
    assert g.repeats + g.reordered > 0


@pytest.mark.parametrize("seed", range(20))
def test_a_reply_started_over_runs_only_what_is_new(seed):
    chunks = unreliable(PLAN, 4, seed, restart_after=6)
    text, g = _through(chunks)
    assert text == PLAN and g.restarts == 1 and g.diverged is None


def test_a_restart_with_other_lines_is_not_trusted():
    first = [Delta("click 100 200\n", 0), Delta("type ", 14)]
    again = [Delta("click 999 999\n", 0, attempt=1)]
    text, g = _through(first + again)
    assert text == "click 100 200\ntype "  # nothing of the second plan
    assert g.diverged and "different lines" in g.diverged


def test_the_same_offset_with_other_text_is_not_trusted():
    text, g = _through([Delta("click 1 1\n", 0), Delta("click 2 2\n", 0)])
    assert text == "click 1 1\n" and g.diverged


def test_a_gap_that_never_fills_holds_back_what_follows():
    text, g = _through([Delta("click 1 1\n", 0), Delta("click 3 3\n", 20)])
    assert text == "click 1 1\n" and g.missing == 1


def test_late_chunks_from_a_replaced_attempt_are_dropped():
    text, g = _through([Delta("click 1 1\n", 0, 1), Delta("click 1 1\n", 0, 0)])
    assert text == "click 1 1\n" and g.repeats == 1


def test_plain_text_passes_through_including_intended_repeats():
    text, _ = _through(["scroll 1 1 0 300\n", "scroll 1 1 0 300\n"])
    assert text == "scroll 1 1 0 300\nscroll 1 1 0 300\n"


def test_pending_chunks_are_bounded():
    g = StreamGuard()
    for i in range(300):
        g.feed(Delta("x", 10 + i))
    assert g.diverged == "too many chunks out of order"


def test_overlapping_unicode_and_mixed_deltas_survive_a_restart():
    chunks = ["搜", Delta("索🔍", 1), Delta("def", 6), Delta("🔍abcd", 2), Delta("搜索", 0, 1), "🔍abcdef", "!"]
    text, guard = _through(chunks)
    assert text == guard.text == "搜索🔍abcdef!" and not guard.diverged and not guard.missing


def test_conflicting_buffered_overlap_cannot_expose_a_new_line():
    text, guard = _through([Delta("go\n", 0), Delta("BAD", 6), Delta("abcdef", 3)])
    assert guard.diverged and text == guard.text == "go\n"


def test_a_shorter_restart_does_not_finish_the_previous_partial_click():
    async def stream(*args, **kwargs):
        yield Delta("click 40 3", 0)
        yield Delta("click", 0, 1)

    brain, provider, backend, _ = _live("", max_turns=1)
    provider.stream = stream
    asyncio.run(brain.run("click"))
    assert not backend.posted


# --------------------------------------------------------- through the brain


@pytest.mark.parametrize("seed", range(12))
def test_the_brain_runs_each_line_once_from_an_unreliable_provider(seed):
    brain, provider, backend, _ = _live(PLAN, max_turns=1)
    provider.unreliable_seed = seed
    result = asyncio.run(brain.run("search for cats"))
    assert _clicks(backend) == 2 and _typed(backend) == ["cats"]
    assert [t.command for t in result.timings] == [
        "click 100 200",
        'type "cats"',
        "click 300 400",
        "press return",
        'done "searched"',
    ]


def test_a_reply_that_starts_over_does_not_click_again():
    brain, provider, backend, _ = _live(PLAN, max_turns=1)
    provider.unreliable_seed, provider.restart_after = 3, 10
    asyncio.run(brain.run("search for cats"))
    assert _clicks(backend) == 2 and _typed(backend) == ["cats"]


def test_a_reply_that_starts_over_with_another_plan_stops_the_turn():
    class Restarting(FakeProvider):
        async def stream(self, messages, **kw):
            self.calls.append({"messages": messages, "images": 0})
            if len(self.calls) == 1:
                yield Delta("click 100 200\n", 0)
                yield Delta("click 999 999\n", 0, attempt=1)  # a retry chose another plan
                yield Delta('type "never"\n', 14, attempt=1)
            else:
                yield 'done "ok"\n'

    brain, _, backend, _ = _live(PLAN, max_turns=2)
    brain.provider = Restarting()
    asyncio.run(brain.run("search"))
    assert _clicks(backend) == 1 and _typed(backend) == []
    feedback = brain.provider.calls[1]["messages"][1].content
    assert "started over with different lines" in feedback


def test_lines_after_a_lost_chunk_never_run():
    class Lossy(FakeProvider):
        async def stream(self, messages, **kw):
            self.calls.append({"messages": messages, "images": 0})
            yield Delta("click 100 200\n", 0)
            yield Delta('type "late"\n', 30)  # 14..30 never arrives

    brain, _, backend, _ = _live(PLAN, max_turns=1)
    brain.provider = Lossy()
    asyncio.run(brain.run("search"))
    assert _clicks(backend) == 1 and _typed(backend) == []


@pytest.mark.parametrize("chunk", [1, 512])
def test_invalid_field_cannot_submit_existing_text_or_claim_success(chunk):
    plan = 'click 10 20\ntype #7 "private draft"\npress return\ndone "sent"\n'
    brain, provider, backend, _ = _live([plan, 'done "checked"'], max_turns=2)
    provider.chunk = chunk
    result = asyncio.run(brain.run("compose"))
    assert result.turns == 2 and result.summary == "checked"
    assert _clicks(backend) == 1 and not any(e.kind == "key_down" for e in backend.posted)
    feedback = provider.calls[1]["messages"][1].content
    assert "no element table" in feedback and "private draft" not in feedback


def test_rejection_closes_stream_and_does_not_wait_for_another_token():
    closed = []

    async def stream(*args, **kwargs):
        try:
            yield 'type "unfinished\n'
            pytest.fail("requested another token after a rejected line")
        finally:
            closed.append(True)

    brain, provider, backend, _ = _live("", max_turns=1)
    provider.stream = stream
    result = asyncio.run(brain.run("compose"))
    assert result.status == "max_turns" and closed == [True] and not backend.posted


@pytest.mark.parametrize(
    "tail, mode",
    [
        ("click 99999 8", {}),
        ("press cmd+space\nrelease shift\n", {"background": True}),
        ("press cmd+tab\ndone\n", {"private_drive": True}),
    ],
)
def test_a_broken_plan_cannot_leave_shift_down_or_pass_early_done(tail, mode):
    from letitcook.decide.fake import FakeDecider

    brain, provider, backend, _ = _live(
        ["hold shift\n" + tail, 'press a\ndone "ok"'],
        decider=FakeDecider({"risk": 0, "step_done": 1}),
        max_turns=2,
        **mode,
    )
    asyncio.run(brain.run("edit"))
    assert [(e.kind, e.key) for e in backend.posted if e.key] == [
        ("key_down", "shift"),
        ("key_up", "shift"),
        ("key_down", "a"),
        ("key_up", "a"),
    ]
    assert not brain.gate.held
    assert "Held modifiers: none" in provider.calls[1]["messages"][1].content


@pytest.mark.parametrize("key", ["comma", "grave"])
def test_releasing_punctuation_uses_a_parseable_key_name(key):
    brain, _, backend, _ = _live(f"hold {key}\nclick 99999 0\n", max_turns=1)
    result = asyncio.run(brain.run("edit"))
    assert result.status == "max_turns" and not brain.gate.held
    assert [e.kind for e in backend.posted] == ["key_down", "key_up"]


def test_failed_plan_returns_drag_to_press_point_before_replanning():
    brain, provider, backend, _ = _live(
        ["move 10 10\nhold mouse\nmove 40 20\nclick 99999 0\nrelease mouse\n", 'done "checked"'],
        max_turns=2,
    )
    asyncio.run(brain.run("drag"))
    moves = [e for e in backend.posted if e.kind in ("mouse_move", "mouse_drag")]
    assert len(moves) == 3
    assert (moves[-1].x, moves[-1].y) == (moves[0].x, moves[0].y)
    assert backend.posted[-1].kind == "mouse_up"
    assert "mouse:left" not in provider.calls[1]["messages"][1].content


def test_token_limit_preserves_complete_actions_without_flushing_partial_coordinates():
    from letitcook.providers.base import ReplyCut

    brain, provider, backend, _ = _live("", max_turns=2)

    async def stream(messages, **kwargs):
        provider.calls.append(messages)
        if len(provider.calls) == 1:
            yield "click 30 50\nclick 640 3"
            raise ReplyCut("incomplete")
        yield 'done "checked"'

    provider.stream = stream
    result = asyncio.run(brain.run("open"))
    assert _clicks(backend) == 1
    assert [t.command for t in result.timings] == ["click 30 50", 'done "checked"']
    assert "token limit" in provider.calls[1][1].content and "click 640 3" not in provider.calls[1][1].content


# ----------------------------------------------------------------- Live calls


def test_a_live_tool_call_delivered_again_runs_once():
    from letitcook.live.agent import LiveAgent

    ran, replies = [], []

    class Backend:
        async def send_tool_result(self, call_id, name, result):
            replies.append((call_id, result))

    agent = LiveAgent.__new__(LiveAgent)
    agent.backend = Backend()
    agent.tasks = set()
    agent._tool_tasks, agent._cancelled_calls, agent._answered = {}, set(), {}
    agent.repeated_calls = 0
    agent.trace = []

    class S:
        class clock:
            @staticmethod
            def now():
                return 0.0

    agent.s = S()

    async def tool(ev):
        ran.append(ev.call_id)
        await agent._reply(ev, {"ok": True, "n": len(ran)})

    agent._tool = tool

    async def go():
        ev = LiveEvent("tool_call", name="act", args={"lines": ["click 1 1"]}, call_id="c1")
        await agent._on_event(ev)
        await agent._on_event(ev)  # resent while running
        await asyncio.sleep(0)
        await asyncio.gather(*agent.tasks)
        await agent._on_event(ev)  # resent after it answered

    asyncio.run(go())
    assert ran == ["c1"] and agent.repeated_calls == 2
    assert replies == [("c1", {"ok": True, "n": 1}), ("c1", {"ok": True, "n": 1})]


# ---------------------------------------------------------------- Codex calls


def _codex(turn):
    from test_chatgpt_provider import MSGS, run_memory

    async def consume(p):
        g = StreamGuard()
        return "".join([g.feed(c) async for c in p.stream(MSGS)])

    return run_memory(turn, consume)


def _call(rid, call, lines):
    from test_chatgpt_provider import note

    return {"id": rid, **note("item/tool/call", callId=call, tool="letitcook_commands", arguments={"lines": lines})}


def test_a_codex_tool_call_delivered_again_runs_once():
    from test_chatgpt_provider import note

    async def turn(t):
        await t.from_codex.put(_call(7, "c1", ["click 1 1"]))
        await t.from_codex.put(_call(8, "c1", ["click 1 1"]))  # the same call again
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    text, t = _codex(turn)
    assert text == "click 1 1\n"
    assert {m.get("id") for m in t.sent if "result" in m} >= {7, 8}  # both answered, so Codex never waits


def _codex_guard(turn):
    """Like _codex, and also returns the guard, to see whether it distrusted
    the reply (diverged ends the turn with "started over with different lines")."""
    from test_chatgpt_provider import MSGS, run_memory

    guards = []

    async def consume(p):
        g = StreamGuard()
        guards.append(g)
        return "".join([g.feed(c) async for c in p.stream(MSGS)])

    (text, _t) = run_memory(turn, consume)
    return text, guards[0]


def test_a_codex_retry_continues_the_reply_and_a_second_press_tab_still_runs():
    """Codex saves a finished tool call before it runs it, so a retry
    (willRetry) continues the reply instead of writing it again. A second,
    deliberate `press tab` after the retry is a new line, not a repeat."""
    from test_chatgpt_provider import note

    async def turn(t):
        await t.from_codex.put(_call(7, "c1", ["press tab"]))
        await t.from_codex.put(note("error", error={"message": "stream reset"}, willRetry=True))
        await t.from_codex.put(_call(8, "c2", ["press tab"]))
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    text, guard = _codex_guard(turn)
    assert text == "press tab\npress tab\n"
    assert guard.diverged is None


def test_a_new_line_after_a_codex_retry_does_not_end_the_turn():
    from test_chatgpt_provider import note

    async def turn(t):
        await t.from_codex.put(_call(7, "c1", ["press tab"]))
        await t.from_codex.put(note("error", error={"message": "stream reset"}, willRetry=True))
        await t.from_codex.put(_call(8, "c2", ["click 10 10", 'done "ok"']))
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    text, guard = _codex_guard(turn)
    assert text == 'press tab\nclick 10 10\ndone "ok"\n'
    assert guard.diverged is None


def test_a_call_codex_delivers_again_after_a_retry_still_runs_once():
    from test_chatgpt_provider import note

    async def turn(t):
        await t.from_codex.put(_call(7, "c1", ["click 1 1"]))
        await t.from_codex.put(note("error", error={"message": "stream reset"}, willRetry=True))
        await t.from_codex.put(_call(8, "c1", ["click 1 1"]))  # the same saved call again
        await t.from_codex.put(_call(9, "c2", ['done "ok"']))
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    text, guard = _codex_guard(turn)
    assert text == 'click 1 1\ndone "ok"\n'
    assert guard.diverged is None


def test_chat_text_from_a_failed_codex_attempt_is_dropped():
    from test_chatgpt_provider import note

    async def turn(t):
        await t.from_codex.put(note("item/agentMessage/delta", itemId="a", delta="click 1 1\n"))
        await t.from_codex.put(note("error", error={"message": "stream reset"}, willRetry=True))
        await t.from_codex.put(note("item/agentMessage/delta", itemId="b", delta='click 1 1\ndone "ok"'))
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    text, _ = _codex(turn)
    assert text == 'click 1 1\ndone "ok"\n'
