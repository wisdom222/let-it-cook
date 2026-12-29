"""Repeat detection also applies to failed completion checks and app sessions (#95)."""

import asyncio

import pytest

from letitcook.act.executor import ExecResult
from letitcook.config import Config
from letitcook.decide.fake import FakeDecider
from letitcook.providers.fake import FakeProvider
from letitcook.server.session import Session, failure_message
from letitcook.types import Frame
from test_brain import _clicks, _live, _screen_moves_after_each_action

REFUSED = 'press cmd+space\ntype "sensitive line"\ndone "opened"\n'


@pytest.mark.parametrize(
    "task,first,next_line",
    [
        ("Open Calculator and add two and two", 'open "Calculator"', "press 2\npress plus\npress 2\npress ="),
        ("打开计算器算一下二加二", 'open "Calculator"\nwait 1', "press 2\npress plus\npress 2\npress ="),
        ("Open Safari and Mail", 'open "Safari"', 'open "Mail"'),
        ("Open Home app", 'open "Home"', 'open "Home.app"'),
        ("Switch to Notes", 'open "Mail"', 'open "Notes"'),
        ("Select the next row", "hold shift", "press down\nrelease shift"),
        ("Drag the box", "move 10 10\nhold mouse", "move 30 10\nrelease mouse"),
        ("Inspect the result", "press tab\ninspect 10 10 60 20", 'say "Ready"'),
        ("What does this button do?", "press tab", 'say "It saves."'),
        ("这个按钮有什么用？", "press tab", 'say "保存。"'),
        ("讀一下搜尋標籤", "press tab", 'say "搜尋。"'),
        ("What is 2 + 2?", "press tab", 'say "Four."'),
        ("Which option is selected?", "press tab", 'say "Blue."'),
        ("现在选中的是哪一项？", "press tab", 'say "蓝色。"'),
        ("這個視窗裡有幾筆記錄？", "press tab", 'say "四筆。"'),
        ("What is on my screen?", 'press tab\nsay "  "', 'say "Finder."'),
    ],
)
def test_a_high_score_cannot_finish_before_the_task_is_addressed(task, first, next_line):
    decider = FakeDecider({"risk": 0, "step_done": 1.0})
    script = [first + "\n", next_line + '\ndone "checked"\n']
    brain, provider, backend, _ = _live(script, decider=decider, max_turns=2, app_client=True)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run(task))
    assert result.turns == len(provider.calls) == 2 and result.status == "done" and result.summary == "checked"
    assert [t.command for t in result.timings] == first.splitlines() + next_line.splitlines() + ['done "checked"']
    assert sum("step_done" in c["questions"] for c in decider.calls) == 1
    if "shift" in first:
        assert not brain.gate.held and backend.posted[-1].kind == "key_up"
    if next_line.startswith("say"):
        assert len(brain.said) == 1 and f'say "{brain.said[0]}"' == next_line


@pytest.mark.parametrize("delivered", [True, False])
def test_a_failed_answer_card_never_counts_as_a_reply(delivered):
    decider = FakeDecider({"risk": 0, "step_done": 1})
    script = ['press tab\nanswer "On the left."\n', 'say "On the right."\ndone "checked"\n']
    brain, _, _, _ = _live(script, decider, max_turns=2)
    send = brain.executor.execute

    async def execute(cmd, frame):
        if cmd.verb == "answer" and not delivered:
            return ExecResult(cmd, error="drawing_paused")
        return await send(cmd, frame)

    brain.executor.execute = execute
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("Where are the tools?"))
    assert result.status == "done" and result.turns == (1 if delivered else 2)
    assert brain.said == ["On the left." if delivered else "On the right."]


@pytest.mark.parametrize(
    "task,app",
    [
        ("Open Chrome", "Google Chrome"),
        ("打開備忘錄", "Notes"),
        ("Switch to Safari", "Safari"),
        ("Can you open Safari?", "Safari"),
    ],
)
def test_a_matching_launch_can_still_finish_early(task, app):
    decider = FakeDecider({"risk": 0, "step_done": 1.0})
    brain, _, backend, _ = _live([f'open "{app}"\n', "press tab\n"], decider=decider, max_turns=2, app_client=True)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run(task))
    assert result.turns == 1 and result.status == "done" and not backend.posted


@pytest.mark.parametrize("cancel", [True, False])
def test_an_interrupted_early_check_drains_the_held_plan(cancel):
    async def run():
        brain, provider, backend, _ = _live(["press tab\n", "press a\n"])
        _screen_moves_after_each_action(brain)
        pending = asyncio.Event()

        async def check():
            while len(provider.calls) < 2:
                await asyncio.sleep(0)
            pending.set()
            if cancel:
                await asyncio.Event().wait()
            raise RuntimeError("verification failed")

        brain._early_done = check
        async with asyncio.timeout(2):
            task = asyncio.create_task(brain.run("select next"))
            await pending.wait()
            if cancel:
                task.cancel()
            with pytest.raises(asyncio.CancelledError if cancel else RuntimeError):
                await task
        assert [e.key for e in backend.posted if e.kind == "key_down"] == ["tab"]
        assert not brain.ring._waiters and not brain._reads
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(run())


@pytest.mark.parametrize("finished", [True, False])
def test_no_risk_requests_for_an_abandoned_turn(finished):
    decider = FakeDecider({"risk": 0, "step_done": 1})
    brain, provider, backend, _ = _live(["press tab\n", 'click 20 20\nclick 32 32\ndone "checked"\n'], decider)
    _screen_moves_after_each_action(brain)
    pending = []

    async def check():
        async with asyncio.timeout(2):
            while len(provider.calls) < 2 or provider.timing.first_token_at is None:
                await asyncio.sleep(0)
        for _ in range(4):
            await asyncio.sleep(0)
        pending.extend(decider.calls)
        return float(finished)

    brain._early_done = check
    result = asyncio.run(brain.run("select the next row"))
    assert result.status == "done" and not pending
    expected = 0 if finished else 2
    assert sum("risk" in c["questions"] for c in decider.calls) == _clicks(backend) == expected


@pytest.mark.parametrize("mode", ["background", "private_drive"])
def test_three_refused_turns_stop_without_a_fourth_model_call_or_a_key(mode):
    brain, provider, backend, _ = _live([REFUSED, "press cmd+tab\n", REFUSED], max_turns=24, **{mode: True})
    result = asyncio.run(brain.run("switch apps"))
    assert result.status == "stuck" and result.turns == len(provider.calls) == 3
    assert not backend.posted
    message = failure_message(result)
    assert "refused" in message and "three" in message
    assert "sensitive" not in message and "sensitive" not in result.error


@pytest.mark.parametrize("middle", ["wait 1\n", "inspect 1 1 5 5\n", "click 1 1\n" + REFUSED, "click 99999 0\n"])
def test_other_turns_reset_the_refusal_count_and_allow_recovery(middle):
    script = [REFUSED, REFUSED, middle, REFUSED, REFUSED, 'done "checked"\n']
    brain, provider, backend, _ = _live(script, background=True, early_done_threshold=None, verify_done=False)
    result = asyncio.run(brain.run("test"))
    assert result.status == "done" and len(provider.calls) == 6
    assert _clicks(backend) == int(middle.startswith("click 1 "))
    assert not any(e.kind == "unicode" for e in backend.posted)


@pytest.mark.parametrize(("line", "guide"), [("click 99999 0\n", False), ("press cmd+space\n", True)])
def test_invalid_output_and_guide_have_their_own_recovery_rules(line, guide):
    brain, provider, backend, _ = _live(line, guide=guide, max_turns=4)
    result = asyncio.run(brain.run("test"))
    assert result.status == "max_turns" and len(provider.calls) == 4
    assert not backend.posted


@pytest.mark.parametrize("limit", [3, 6])
def test_a_failed_done_check_does_not_reset_repeated_clicks(limit):
    brain, provider, backend, _ = _live('click 746 519\ndone "opened"\n', max_turns=limit)
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "stuck" and result.turns == 3
    assert _clicks(backend) == 2 and len(provider.calls) == 3
    assert "click 746 519" in result.error
    feedback = provider.calls[2]["messages"][1].content
    # The click changed nothing, so done was refused before the verifier (public #624).
    assert "changed nothing on screen" in feedback and "exactly the same actions" in feedback


@pytest.mark.parametrize("advance", ["", "press tab\n"])
def test_a_failed_verifier_check_does_not_reset_repeated_actions(advance):
    """The verifier rejects the first claim. A duplicate edit needs no second model call."""
    brain, provider, backend, decider = _live(f'type "video"\n{advance}done "opened"\n', max_turns=6)
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "stuck" and result.turns == 3 and len(provider.calls) == 3
    feedback = provider.calls[2]["messages"][1].content
    assert "Verifier thinks" in provider.calls[1]["messages"][1].content
    assert "exactly the same actions" in feedback and ("Verifier thinks" if advance else "twice") in feedback
    assert sum("step_done" in call["questions"] for call in decider.calls) == (2 if advance else 1)


def test_shorter_third_attempt_reports_only_the_skipped_prefix():
    pair = "click 1 1\nclick 20 20\n"
    brain, _, backend, _ = _live([pair, pair, "click 1 1\n"])
    result = asyncio.run(brain.run("select"))
    assert result.status == "stuck" and _clicks(backend) == 4
    assert "third attempt" in result.error and "click 1 1" in result.error and "click 20 20" not in result.error


def test_retries_with_a_changed_screen_can_make_progress():
    brain, _, backend, _ = _live('click 746 519\ndone "finished"\n', max_turns=4)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("finish the setup wizard"))
    assert result.status == "unverified" and _clicks(backend) == 4


def test_a_failed_done_check_does_not_settle_twice():
    brain, _, _, _ = _live('click 746 519\ndone "opened"\n', max_turns=2)
    calls = []

    async def settle():
        calls.append(True)

    brain._settle = settle
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "unverified" and len(calls) == 2


@pytest.mark.parametrize("change", ["none", "heartbeat", "result", "resume"])
@pytest.mark.parametrize("action", ["press tab", "click 8 9"])
def test_no_second_guess_on_a_known_failed_frame(action, change):
    responding = change in ("result", "resume")
    brain, _, backend, _ = _live([action + '\ndone "submitted"\n', 'press a\ndone "fixed"\n'], max_turns=2)
    wait = brain._wait_frames
    checked = []

    async def ready():
        if brain.confirmed and change != "none":
            f = brain.ring.newest()
            if change == "resume":
                brain.ring.set_held(True)
                brain.ring.set_held(False)
            brain.ring.push(
                Frame(
                    b"success" if change == "result" else f.jpeg,
                    f.width,
                    f.height,
                    brain.clock.now(),
                    display=f.display,
                    changed=False,
                )
            )
        return await wait()

    async def check(frame, summary):
        checked.append(summary)
        return float(summary != "submitted")

    brain._completion, brain._wait_frames = check, ready
    result = asyncio.run(brain.run("submit"))
    assert result.status == "done"
    assert result.turns == (1 if responding else 2)
    assert checked == (["submitted"] if action == "press tab" else []) + (
        ["everything the task asks for is complete."] if responding else ["fixed"]
    )


@pytest.mark.parametrize("verb", ["type", "write"])
def test_stuck_error_omits_typed_text(verb):
    # Regression suggested by @5aranx in #274. Keep comparison on the original lines.
    brain, _, _, _ = _live(f'click 1 1\n{verb} "sample message"\n')
    result = asyncio.run(brain.run("fill the box"))
    assert result.status == "stuck" and "click 1 1" in result.error
    assert "type [redacted]" in result.error and "sample message" not in result.error


def test_different_text_after_two_attempts_is_still_a_new_action():
    brain, _, backend, _ = _live(['type "one"\n', 'type "one"\n', 'type "two"\n'], max_turns=3)
    asyncio.run(brain.run("fill the box"))
    assert [e.text for e in backend.posted if e.kind == "unicode"] == ["one", "one", "two"]


@pytest.mark.parametrize("prefix", ["", "click 8 9\n"])
@pytest.mark.parametrize("suffix", ["", 'press return\ndone "submitted"\n'])
def test_appending_more_of_the_same_is_not_progress(prefix, suffix):
    script = [prefix + f'{verb} "sample"\n' for verb in ("type", "write", "type")]
    script[-1] += suffix
    brain, provider, backend, _ = _live(script, verify_done=False)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("fill the name"))
    assert result.status == "stuck" and len(provider.calls) == 3
    assert [e.text for e in backend.posted if e.kind == "unicode"] == ["sample", "sample"]
    assert not any(e.kind == "key_down" for e in backend.posted)
    assert "sample" not in result.error and "twice" in failure_message(result)


@pytest.mark.parametrize("done", [True, False])
def test_check_the_field_after_a_retype_before_claiming_success(done):
    line = 'type "abc"\n'
    script = [line, line + ('done "entered"\n' if done else ""), 'done "checked"\n']
    decider = FakeDecider({"risk": 0, "step_done": 1})
    brain, provider, _, _ = _live(script, decider=decider, early_done_threshold=None if done else 0.9)
    _screen_moves_after_each_action(brain)

    async def first_check():
        brain._early_done = lambda: asyncio.sleep(0, result=1.0)
        return 0.0

    brain._early_done = first_check
    result = asyncio.run(brain.run("fill the name"))
    assert result.status == "done" and result.summary == "checked" and result.turns == 3
    assert "twice" in provider.calls[2]["messages"][1].content


def test_retyping_then_done_on_the_last_turn_is_unverified():
    brain, _, _, _ = _live(['type "abc"\n', 'type "abc"\ndone "entered"\n'], max_turns=2, verify_done=False)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("fill the name"))
    assert result.status == "unverified" and "twice" in result.error and "abc" not in result.error


@pytest.mark.parametrize(
    "line",
    ['type "y\\n"\n', 'type "y"\npress return\n', 'type "y"\npress tab\n', 'press tab\ntype "y"\n', 'type "y\\t"\n'],
)
def test_a_step_that_moves_to_another_field_or_submits_can_repeat(line):
    brain, _, backend, _ = _live(line, max_turns=4)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("confirm each step"))
    assert result.status == "max_turns"
    assert len([e for e in backend.posted if e.kind == "unicode"]) == 4


@pytest.mark.parametrize(("change", "sent"), [("number", 2), ("name", 3), ("position", 3), ("id", 3)])
@pytest.mark.parametrize("focus", [False, True])
def test_only_repeating_the_same_element_stalls(tmp_path, monkeypatch, change, sent, focus):
    from test_routines import FIELD, app

    def move(client):
        if client.lines[-1].startswith("focus"):
            return move
        i = len(client.lines) // (2 if focus else 1)
        nxt = dict(FIELD, n=i + 1, value=str(i))
        if change != "number":
            nxt[{"position": "y", "name": "placeholder", "id": "id"}[change]] = i if change == "position" else str(i)
        client.frame(nxt, color=["red", "blue", "green"][i - 1])
        return move

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            client.after = move
            script = [(f"focus #{n}\n" if focus else "") + f'type #{n} "item"\n' for n in (1, 2, 3)]
            brain = client.session.brain(model=FakeProvider(script=script))
            brain.cfg.max_turns, brain.cfg.early_done_threshold = 3, None
            result = await brain.run("enter item")
            assert result.status == ("stuck" if sent == 2 else "max_turns")
            assert client.lines == "".join(script[:sent]).splitlines()

    asyncio.run(run())


@pytest.mark.parametrize("evidence", ["fresh", "different", "inexact", "stale", "heartbeat", "truncated", "new field"])
def test_only_a_fresh_exact_match_stops_a_second_edit_and_its_submission(tmp_path, monkeypatch, evidence):
    from test_routines import FIELD, app

    def move(client):
        new = dict(FIELD, n=9, value="item" if evidence != "different" else "Item")
        if evidence == "new field":
            new["label"] = "A different field"
        if evidence == "inexact":
            new["inexact"] = True
        client.frame(new, color="green")
        if evidence == "stale":
            client.session.ring.newest().meta["captured"] = 0.2
        if evidence == "heartbeat":
            client.session.elements.latest.read_seq = client.session.ring.seq - 1
        if evidence == "truncated":
            client.session.elements.latest.truncated = True

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            client.after = move
            script = ['type #1 "item"\n', 'type #9 "item"\npress return\n', 'done "checked"\n']
            planner = FakeProvider(script=script)
            brain = client.session.brain(model=planner)
            brain.cfg.early_done_threshold = None
            result = await brain.run("enter item")
            if evidence == "stale":
                assert client.lines == ['type #1 "item"']
                assert result.status == "unverified" and len(planner.calls) == 1
                return
            submitted = [] if evidence == "fresh" else ['type #9 "item"', "press return"]
            assert client.lines == ['type #1 "item"', *submitted, 'done "checked"']
            assert result.status == "done"
            assert ("already" in planner.calls[2]["messages"][1].content) == (evidence == "fresh")

    asyncio.run(run())


@pytest.mark.parametrize("rest", ["", 'click 30 10\ndone "selected"\n'])
def test_app_skips_just_the_repeated_line_and_finishes_the_check(rest):
    async def run():
        s = Session(Config(provider="fake", decider="fake"))
        s.local = False
        s.ring.push(Frame(b"test", 80, 60, 0))
        sent, started, finished = [], [], []

        async def emit(kind, **data):
            if kind == "computer.safety.started":
                started.append(data["cmd_id"])
            if kind == "computer.safety.finished":
                finished.append((data["cmd_id"], data["outcome"]))

        async def request(key, kind, timeout, *, cmds):
            sent.append(cmds[0]["line"])
            return {"ok": True}

        s.emit, s.request = emit, request
        try:
            click = "click 1 1\n"
            brain = s.brain(model=FakeProvider(script=[click, click, click + rest]))
            result = await brain.run("select the button")
            assert result.status == ("done" if rest else "stuck")
            assert sent == ["click 1 1", "click 1 1", *rest.splitlines()]
            assert [cmd_id for cmd_id, _ in finished] == started
            assert finished[2][1] == "block"
            assert not brain.killswitch.stopped
        finally:
            await s.close()

    asyncio.run(run())
