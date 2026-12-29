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


@pytest.mark.parametrize("end", ["deny", "error", "cancel", "finish"])
def test_long_plan_keeps_only_a_few_checks_in_flight(end):
    from letitcook.safety.gate import Verdict

    async def check():
        lines = [f"click {i} 5" for i in range(1, 161)]
        brain, provider, backend, _ = _live("\n".join([*lines, ""]), max_turns=1)
        provider.chunk = 100_000
        active, checked, peak = set(), [], []
        ready = asyncio.Event()

        async def assess(cmd, *args, **kwargs):
            checked.append(cmd.raw)
            active.add(cmd.raw)
            peak.append(len(active))
            if len(active) >= 2:
                ready.set()
            try:
                await ready.wait()
                await asyncio.sleep(0)
                if end == "error":
                    raise RuntimeError("gate unavailable")
                if end == "cancel":
                    await asyncio.Future()
                return Verdict("deny" if end == "deny" else "allow", "test")
            finally:
                active.remove(cmd.raw)

        brain.gate.assess = assess
        async with asyncio.timeout(3):
            job = asyncio.create_task(brain.run("Select rows"))
            if end == "cancel":
                await ready.wait()
                job.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await job
            else:
                result = await job
                if end == "finish":
                    assert checked == [t.command for t in result.timings] == lines
                else:
                    assert result.status == ("stopped" if end == "deny" else "error")
        assert 2 <= max(peak) <= 12
        assert not active and not brain._reads and asyncio.all_tasks() == {asyncio.current_task()}
        if end != "finish":
            assert len(checked) <= 12 and not backend.posted

    asyncio.run(check())


def test_a_freed_preflight_slot_cannot_restart_checks_after_a_stop():
    from letitcook.safety.gate import Verdict

    brain, provider, backend, _ = _live("click 3 5\n" * 60, max_turns=1)
    provider.chunk = 4096
    started = []

    async def assess(cmd, *args, **kwargs):
        started.append(brain._stopping())
        return Verdict("deny" if cmd.index == 1 else "allow", "test")

    brain.gate.assess = assess
    result = asyncio.run(brain.run("Select rows"))
    assert result.status == "stopped" and _clicks(backend) == 1
    assert started and not any(started)


@pytest.mark.parametrize("size", [1, 40])
@pytest.mark.parametrize("owner", ["takeover", "cancel", "both"])
def test_takeover_during_slow_risk_checks_releases_the_whole_batch(size, owner):
    async def check():
        brain, provider, backend, _ = _live("click 3 5\n" * size, max_turns=1)
        provider.chunk = 4096
        active = set()

        async def slow(cmd, *args, **kwargs):
            active.add(cmd.index)
            try:
                await asyncio.Future()
            finally:
                active.remove(cmd.index)

        brain.gate.assess = slow
        async with asyncio.timeout(1):
            job = asyncio.create_task(brain.run("Pick a row"))
            while not active:
                await asyncio.sleep(0)
            if owner != "cancel":
                brain.interrupt("user takeover")
            if owner != "takeover":
                job.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await job
            else:
                assert (await job).status != "done"
        assert not active and not brain._reads and not backend.posted
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(check())


@pytest.mark.parametrize("line", ["click 3 5", "move 3 5"])
def test_parent_cancel_is_visible_before_the_blocked_reader_can_run(line):
    async def run():
        brain, provider, backend, _ = _live((line + "\n") * 40, max_turns=1)
        provider.chunk = 4096
        assess, execute = brain.gate.assess, brain.executor.execute
        late = []

        async def score(*args, **kwargs):
            if job.cancelling():
                late.append("check")
            return await assess(*args, **kwargs)

        async def send(cmd, frame):
            if job.cancelling():
                late.append("send")
            result = await execute(cmd, frame)
            job.cancel()  # reader is full and will observe this on the next loop cycle
            return result

        brain.executor.execute = send
        brain.gate.assess = score
        job = asyncio.create_task(brain.run("Pick a row"))
        with pytest.raises(asyncio.CancelledError):
            await job
        assert backend.posted and not late

    asyncio.run(run())


@pytest.mark.parametrize("split", [True, False])
@pytest.mark.parametrize("first", ['done "ready"', "click 99999 1"])
def test_stream_parser_skips_the_tail_after_done_or_rejection(monkeypatch, first, split):
    from letitcook.commands import LineParser

    text = first + "\n" + 'type "discarded"\n' * 250
    brain, provider, backend, _ = _live(text, max_turns=1, verify_done=False)
    provider.chunk = len(first) + 1 if split else len(text)
    seen, parse = [], LineParser._line

    def watch(parser, line):
        seen.append(line)
        return parse(parser, line)

    monkeypatch.setattr(LineParser, "_line", watch)
    result = asyncio.run(brain.run("review"))
    assert result.status == ("done" if first.startswith("done") else "max_turns")
    assert not backend.posted and seen == [first]


@pytest.mark.parametrize("seed", range(8))
def test_draft_actions_never_reach_the_executor_even_on_reconnect(seed):
    plan = '<think>\nclick 2 3\ntype "CANARY"\npress return\ndone "wrong"\n</think>type "ok"\ndone "ready"\n'
    brain, provider, backend, _ = _live(plan, max_turns=1)
    provider.unreliable_seed, provider.restart_after = seed, 4
    result = asyncio.run(brain.run("Prepare the text"))
    assert [t.command for t in result.timings] == ['type "ok"', 'done "ready"']
    assert _typed(backend) == ["ok"] and not _clicks(backend)
    assert not any(e.kind == "key_down" for e in backend.posted)


def test_cut_draft_does_not_claim_success_or_repeat_the_draft_in_feedback():
    brain, provider, backend, _ = _live(['<think>\ntype "CANARY"\ndone "saved"', 'done "checked"\n'], max_turns=2)
    asyncio.run(brain.run("Check the document"))
    assert not backend.posted and len(provider.calls) == 2
    feedback = provider.calls[1]["messages"][1].content
    assert "draft" in feedback and "CANARY" not in feedback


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
@pytest.mark.parametrize(
    "line,reason",
    [
        ('type #7 "private draft"', "no element table"),
        ('double click 1 2 type "private draft"', "double needs"),
        ('scroll 1 2 0 40 type "private draft"', "scroll needs"),
    ],
)
def test_invalid_line_cannot_submit_existing_text_or_claim_success(chunk, line, reason):
    plan = f'click 10 20\n{line}\npress return\ndone "sent"\n'
    brain, provider, backend, _ = _live([plan, 'done "checked"'], max_turns=2)
    provider.chunk = chunk
    result = asyncio.run(brain.run("compose"))
    assert result.turns == 2 and result.summary == "checked"
    assert _clicks(backend) == 1 and not any(e.kind == "key_down" for e in backend.posted)
    feedback = provider.calls[1]["messages"][1].content
    assert reason in feedback and "private draft" not in feedback


def test_invalid_release_clears_held_keys_before_the_next_plan():
    plan = 'hold shift\nrelease shift press return\ntype "never"\ndone "sent"\n'
    brain, provider, backend, _ = _live([plan, 'done "checked"'], max_turns=2)
    result = asyncio.run(brain.run("Review the document"))
    assert result.turns == 2 and result.summary == "checked"
    assert [event.kind for event in backend.posted] == ["key_down", "key_up"]
    assert not brain.gate.held and len(provider.calls) == 2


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
    "reason", ["denied", "dispatch", "dispatch_cancel", "user", "replan", "open", "read", "cancel", "refused"]
)
def test_ending_a_turn_does_not_require_another_model_token(reason):
    from letitcook.decide.fake import FakeDecider
    from letitcook.providers.base import ProviderError
    from letitcook.types import Frame

    async def check():
        decider = FakeDecider({"risk": 4, "needs_replan": 1})
        brain, provider, backend, _ = _live(
            "", decider=decider, max_turns=1, replan_check=reason == "replan", private_drive=reason == "refused"
        )
        brain.gate.live = True
        closed = []

        async def stalled(*args, **kwargs):
            try:
                if reason == "denied":
                    yield "hold shift\npress cmd+delete\n"
                elif reason == "refused":
                    yield "hold shift\npress cmd+tab\n"
                elif reason.startswith("dispatch"):
                    yield "click 1 1\n"
                elif reason == "replan":
                    brain.ring.push(Frame(b"dialog", 1280, 831, brain.clock.now()))
                elif reason == "user":
                    asyncio.get_running_loop().call_soon(brain.interrupt, "user takeover")
                elif reason == "read":
                    raise TimeoutError("provider timeout")
                elif reason == "cancel":
                    asyncio.get_running_loop().call_soon(job.cancel)
                await asyncio.Future()
            finally:
                closed.append(True)

        def cannot_open(*args, **kwargs):
            raise ProviderError("stream unavailable")

        async def cannot_dispatch(*args, **kwargs):
            if reason == "dispatch_cancel":
                raise asyncio.CancelledError
            raise ValueError("dispatch failed")

        if reason.startswith("dispatch"):
            brain._dispatch = cannot_dispatch
        provider.stream = cannot_open if reason == "open" else stalled
        before = asyncio.all_tasks()
        job = asyncio.create_task(brain.run("test"))
        async with asyncio.timeout(1) as deadline:
            if reason in ("cancel", "dispatch_cancel"):
                with pytest.raises(asyncio.CancelledError):
                    await job
            else:
                result = await job
                if reason in ("dispatch", "open", "read"):
                    assert result.status == "error" and bool(result.failed_model) == (reason != "dispatch")
                elif reason == "denied":
                    assert result.status == "stopped"
                elif reason == "refused":
                    assert result.status == "max_turns" and not brain.gate.held
                else:
                    assert result.status == "max_turns" and brain.interrupted.is_set()
        assert not deadline.expired()
        assert closed == ([] if reason == "open" else [True])
        assert not asyncio.all_tasks() - before and not brain.ring._waiters and not brain._reads
        expected = [("key_down", "shift"), ("key_up", "shift")] if reason in ("refused", "denied") else []
        assert [(e.kind, e.key) for e in backend.posted] == expected

    asyncio.run(check())


@pytest.mark.parametrize("reason", ["user", "user_cancel", "cancel_user", "cleanup", "provider"])
def test_interrupted_reply_never_confirms_an_old_done_or_swallows_cancellation(reason):
    async def check():
        brain, provider, backend, _ = _live("", verify_done=False, max_turns=1)

        async def stream(*args, **kwargs):
            yield 'done "old"\n'
            while not brain.timings:
                await asyncio.sleep(0)
            if reason == "cancel_user":
                job.cancel()
            if reason == "provider":
                raise asyncio.CancelledError
            brain.interrupt("user takeover")
            if reason == "user_cancel":
                job.cancel()
            try:
                await asyncio.sleep(0.01)
            finally:
                if reason == "cleanup":
                    job.cancel()

        provider.stream = stream
        job = asyncio.create_task(brain.run("review"))
        async with asyncio.timeout(1) as deadline:
            if reason == "user":
                result = await job
                assert result.status == "stopped" and result.summary != "old"
            else:
                with pytest.raises(asyncio.CancelledError):
                    await job
        assert not deadline.expired() and not backend.posted

    asyncio.run(check())


@pytest.mark.parametrize("finish", ["eof", "token"])
@pytest.mark.parametrize("owner", ["user", "caller"])
def test_cancelled_transport_cannot_finish_a_buffered_command(finish, owner):
    async def check():
        brain, provider, backend, _ = _live("", max_turns=1)

        async def stream(*args, **kwargs):
            yield 'type "late"'
            if owner == "user":
                brain.interrupt("user takeover")
            else:
                asyncio.get_running_loop().call_soon(job.cancel)
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                if finish == "token":
                    yield "\n"

        provider.stream = stream
        job = asyncio.create_task(brain.run("test"))
        if owner == "user":
            assert (await asyncio.wait_for(job, 1)).commands == 0
        else:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(job, 1)
        assert not brain.confirmed and not backend.posted

    asyncio.run(check())


@pytest.mark.parametrize(
    "when", ["unchanged", "settled", "verifying", "early", "early_cleanup", "early_stall", "stalled_check"]
)
def test_takeover_during_completion_never_verifies_or_repeats_a_finished_action(when):
    async def run():
        brain, provider, backend, _ = _live("", max_turns=3)
        verifying = asyncio.Event()
        attempts = []

        async def stream(*args, **kwargs):
            attempts.append(True)
            if len(attempts) == 1:
                yield "click 10 10\n"
                if not when.startswith("early"):
                    yield 'done "old"\n'
            else:
                try:
                    verifying.set()
                    await asyncio.Future()
                finally:
                    if when == "early_cleanup":
                        brain.interrupt("user takeover")

        async def settle():
            if when in ("settled", "unchanged"):
                brain.interrupt("user takeover")
            return when == "unchanged"

        async def completion(*args):
            if when.startswith("early"):
                await verifying.wait()
            if when in ("early", "verifying"):
                brain.interrupt("user takeover")
            elif when in ("stalled_check", "early_stall"):
                asyncio.get_running_loop().call_soon(brain.interrupt, "user takeover")
                await asyncio.Future()
            elif when != "early_cleanup":
                pytest.fail("reviewed the old screen after a takeover")
            return 1.0

        provider.stream, brain._settle, brain._completion = stream, settle, completion
        result = await brain.run("test")
        assert result.status == "stopped" and result.verified_p is None and not brain._reads
        assert len(attempts) == (2 if when.startswith("early") else 1) and _clicks(backend) == 1

    asyncio.run(asyncio.wait_for(run(), 1))


def test_a_replan_releases_shift_before_the_next_model_request():
    async def run():
        brain, provider, backend, _ = _live("", max_turns=2, verify_done=False)
        attempts = []

        async def stream(*args, **kwargs):
            attempts.append((brain.gate.held_keys(), list(brain.executor.held.keys)))
            if len(attempts) == 1:
                yield "hold shift\n"
                while not backend.posted:
                    await asyncio.sleep(0)
                brain.interrupt("needs_replan")
                await asyncio.Future()
            else:
                yield 'done "reviewed"\n'

        provider.stream = stream
        result = await brain.run("review")
        assert result.status == "done" and result.summary == "reviewed"
        assert attempts == [(set(), []), (set(), [])]
        assert [(e.kind, e.key) for e in backend.posted] == [("key_down", "shift"), ("key_up", "shift")]

    asyncio.run(asyncio.wait_for(run(), 1))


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
    from types import SimpleNamespace

    from letitcook.clock import SessionClock
    from letitcook.live.agent import LiveAgent

    ran, replies = [], []

    class Backend:
        async def send_tool_result(self, call_id, name, result):
            replies.append((call_id, result))

    agent = LiveAgent(SimpleNamespace(stopping=False, clock=SessionClock()), Backend(), None, None)
    agent.trace = []

    async def act(lines):
        ran.append(lines)
        return {"ok": True, "n": len(ran)}

    agent.tool_act = act

    async def go():
        ev = LiveEvent("tool_call", name="act", args={"lines": ["click 1 1"]}, call_id="c1")
        await agent._on_event(ev)
        await agent._on_event(ev)  # resent while running
        await asyncio.sleep(0)
        await asyncio.gather(*agent.tasks)
        await agent._on_event(ev)  # resent after it answered
        await asyncio.gather(*agent.tasks)

    asyncio.run(go())
    assert ran == [["click 1 1"]] and agent.repeated_calls == 2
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
