"""The CLI planner stops when an action fails or the user declines it.

Ports public #296 (Theskr142). A declined or failed line inside `point`
already stops the run (#92); this covers every mutating line. The app's
brain (SessionBrain) stops or recovers on each line itself and is
unchanged.
"""

import asyncio
import threading
import time

import pytest

from letitcook.brain.loop import RETURN_KEYCODES
from letitcook.commands import parse_line
from letitcook.decide.fake import FakeDecider

from coarse_clock import as_coarse_clock
from test_brain import make


def run_with_the_cli_monitor(brain, task, setup=None):
    """brain.run with the CLI's input monitor wiring (cli.watch_user_input):
    monitor events reach brain.interrupt on the loop, and a type line stops
    only on a takeover the brain did not ignore. Fake input only."""
    from letitcook.act.interrupt import UserInputMonitor
    from letitcook.cli import watch_user_input

    monitor = UserInputMonitor(brain.killswitch)

    async def go():
        monitor.on_user_input = watch_user_input(brain, brain.executor, asyncio.get_running_loop())
        if setup:
            setup(monitor)
        return await brain.run(task)

    return asyncio.run(go()), monitor


def test_a_burst_of_pointer_input_needs_only_one_wakeup():
    from unittest.mock import Mock

    from letitcook.cli import watch_user_input

    brain, _, _, _ = make("", dry_run=False)
    loop = Mock()
    notify = watch_user_input(brain, brain.executor, loop)
    for _ in range(256):
        notify("mouse_move")
    loop.call_soon_threadsafe.assert_called_once()
    assert brain.executor.user_interrupted() and brain.takeovers == 256
    loop.call_soon_threadsafe.call_args.args[0]()
    assert brain.takeovers == 256
    notify("mouse_down")
    assert loop.call_soon_threadsafe.call_count == 2


@pytest.mark.parametrize("edge", ["during", "after", "last"])
@pytest.mark.parametrize("kind", ["key_down", "mouse_down"])
def test_user_takeover_during_typing_stops_the_line_and_queued_enter(kind, edge):
    script = 'type "' + "x" * 45 + '"\npress return\ndone "filled"\n'
    brain, provider, backend, _ = make(script, dry_run=False, app_response_timeout_s=0.01)
    provider.chunk = len(script)
    brain.executor.live = True
    output = []
    brain.print = output.append
    post = backend.post
    holder = {}

    def take_over(event):
        post(event)
        if event.kind == "unicode" and len(backend.posted) == (3 if edge == "last" else 1):
            handle = holder["monitor"].handle
            if edge == "during":
                handle(kind, 0, False)
            else:
                # The event is already on the tap before the executor resumes.
                asyncio.get_running_loop().call_soon(handle, kind, 0, False)

    backend.post = take_over
    result, _ = run_with_the_cli_monitor(brain, "fill the form", lambda m: holder.update(monitor=m))
    assert result.status == "stopped" and "typing interrupted" in result.summary
    lengths = [20, 20, 5] if edge == "last" else [20]
    assert [(e.kind, e.text) for e in backend.posted] == [("unicode", "x" * size) for size in lengths]
    assert brain.takeovers == 1
    events = " ".join(e.describe() for e in backend.posted)
    assert [line for line in output if line.startswith("  posted:")] == [f"  posted: {events}"]


@pytest.mark.parametrize(
    "line,after,expected",
    [
        ('type "before"', 0, []),
        ("press cmd+f", 1, ["key_down", "key_up"]),
        ("click 10 15", 1, ["mouse_move"]),
        ("drag 10 15 60 30", 2, ["mouse_move", "mouse_down", "mouse_drag", "mouse_up"]),
    ],
)
def test_pending_input_stops_the_next_post_and_releases_held_input(line, after, expected):
    from letitcook.cli import watch_user_input

    async def run():
        brain, _, backend, _ = make("", dry_run=False)
        executor = brain.executor
        executor.live = True
        interrupt = watch_user_input(brain, executor, asyncio.get_running_loop())
        post = backend.post

        def emit(event):
            post(event)
            if len(backend.posted) == after:
                interrupt("mouse_down")

        backend.post = emit
        if not after:
            interrupt("mouse_down")
        result = await executor.execute(parse_line(line), brain.ring.newest())
        assert "interrupted" in result.error and not result.injected
        assert [e.kind for e in backend.posted] == expected
        assert not executor.held.keys and not executor.held.button
        if line.startswith("drag"):
            assert (backend.posted[-1].x, backend.posted[-1].y) == (backend.posted[0].x, backend.posted[0].y)
        await asyncio.sleep(0)
        assert brain.takeovers == 1

    asyncio.run(run())


def test_esc_twice_during_typing_still_stops_the_run_with_its_own_reason():
    from letitcook.act.interrupt import ESC_KEYCODE

    script = 'type "' + "x" * 45 + '"\npress return\ndone "filled"\n'
    brain, provider, backend, _ = make(script, dry_run=False, app_response_timeout_s=0.01)
    provider.chunk = len(script)
    brain.executor.live = True
    post = backend.post
    holder = {}

    def esc_twice(event):
        post(event)
        if event.kind == "unicode":
            holder["monitor"].handle("key_down", ESC_KEYCODE, tagged=False, now=10.0)
            holder["monitor"].handle("key_down", ESC_KEYCODE, tagged=False, now=10.3)

    backend.post = esc_twice
    result, _ = run_with_the_cli_monitor(brain, "fill the form", lambda m: holder.update(monitor=m))
    assert result.status == "stopped" and result.summary == "Esc pressed twice"
    assert [(e.kind, e.text) for e in backend.posted] == [("unicode", "x" * 20)]


def approved_type_line_with_a_key_after_the_prompt(keycode, delay_s, pace_s=0):
    """Deliver a real cross-thread callback while the first synthetic post is blocked."""
    script = 'type "' + "x" * 45 + '"\n'
    brain, provider, backend, _ = make(
        script, decider=FakeDecider({"risk": 4}), dry_run=False, max_turns=1, app_response_timeout_s=0.01
    )
    brain.executor.live = True
    brain.gate.live = True
    holder = {}

    async def confirm(cmd, verdict):
        # terminal_confirm waits on input() in a thread: the loop handles the
        # "y" while the prompt is still open.
        holder["monitor"].handle("key_down", 16, tagged=False)
        await asyncio.sleep(0.005)
        return True

    brain.gate.confirm = confirm
    post = backend.post

    def paced(event):
        post(event)
        if event.kind == "unicode" and len(backend.posted) == 1:
            # Tie the simulated press to the actual close. The scheduler can delay
            # its delivery but cannot move the press into the open prompt.
            at = brain._answered_t + delay_s
            timer = threading.Timer(delay_s, holder["monitor"].handle, ("key_down", keycode, False, at))
            timer.start()
            timer.join(2)
            assert not timer.is_alive()
            if pace_s:
                time.sleep(pace_s)

    backend.post = paced
    result, _ = run_with_the_cli_monitor(brain, "fill the field", lambda m: holder.update(monitor=m))
    return brain, backend, result


def test_mac_return_and_keypad_enter():
    assert RETURN_KEYCODES == {36, 76}


@pytest.mark.parametrize("clock", ["fine", "coarse"])
@pytest.mark.parametrize("delay_s", [0.01, 0.02, 0.03])
@pytest.mark.parametrize("keycode", sorted(RETURN_KEYCODES))
def test_a_late_return_after_the_prompt_does_not_cut_the_approved_line(keycode, delay_s, clock, monkeypatch):
    if clock == "coarse":
        as_coarse_clock(monkeypatch)
    brain, backend, result = approved_type_line_with_a_key_after_the_prompt(keycode, delay_s)
    assert "".join(e.text for e in backend.posted) == "x" * 45
    assert brain.takeovers == 0 and "typing interrupted" not in (result.summary or "")


@pytest.mark.parametrize("clock", ["fine", "coarse"])
def test_a_late_return_the_busy_loop_handles_after_the_grace_window_is_still_the_answer(clock, monkeypatch):
    # The Return comes 20 ms after the prompt closed, but the loop is busy
    # posting the first chunk for 0.25 s and handles its callback only then,
    # past ANSWER_GRACE_S. The window counts from when the key was pressed
    # (on the monitor's thread), not from when the loop got to it: a slow
    # or loaded machine must not cut the approved line.
    if clock == "coarse":
        as_coarse_clock(monkeypatch)
    keycode = min(RETURN_KEYCODES)
    brain, backend, result = approved_type_line_with_a_key_after_the_prompt(keycode, 0.02, pace_s=0.25)
    assert "".join(e.text for e in backend.posted) == "x" * 45
    assert brain.takeovers == 0 and "typing interrupted" not in (result.summary or "")


def test_another_key_the_busy_loop_handles_late_is_still_a_takeover():
    # The same late handling for a key that is not Return: still a takeover.
    brain, backend, result = approved_type_line_with_a_key_after_the_prompt(0, 0.02, pace_s=0.25)
    assert len("".join(e.text for e in backend.posted)) < 45
    assert brain.takeovers == 1 and result.status == "stopped"


@pytest.mark.parametrize("delay_s", [0.01, 0.03])
def test_another_key_just_after_the_prompt_still_interrupts_the_line(delay_s):
    # "a" (keycode 0) inside the 0.1 s window is a takeover, not the answer.
    brain, backend, result = approved_type_line_with_a_key_after_the_prompt(0, delay_s)
    assert len("".join(e.text for e in backend.posted)) < 45
    assert brain.takeovers == 1 and result.status == "stopped"


def test_failed_cli_open_cannot_type_in_the_previous_app():
    script = 'open "Example"\ntype "sample"\npress return\ndone "filled"\n'
    brain, provider, backend, _ = make(script, dry_run=False, max_turns=1, app_response_timeout_s=0.01)
    # The CLI's real open refusal, still with the recording DryRunBackend.
    brain.executor.live = True
    provider.chunk = len(script)  # every line is already queued when open fails
    result = asyncio.run(brain.run("fill the form"))
    assert backend.posted == []
    assert result.status == "stopped" and "open" in result.summary
    assert [t.command for t in result.timings] == ['open "Example"']
    assert "needs the Let it Cook app client" in result.timings[0].extra["error"]


def test_declined_step_does_not_run_following_keys_or_retry():
    asked = []

    async def decline(cmd, verdict):
        asked.append(cmd.verb)
        return False

    script = 'type "sample"\npress tab\ndone "filled"\n'
    brain, provider, backend, _ = make(
        script, decider=FakeDecider({"risk": 4}), dry_run=False, app_response_timeout_s=0.01
    )
    brain.gate.live = True
    brain.gate.confirm = decline
    result = asyncio.run(brain.run("fill the form"))
    assert asked == ["type"] and backend.posted == []
    assert result.status == "stopped" and len(provider.calls) == 1
    assert [t.extra["verdict"] for t in result.timings] == ["deny"]


def test_typing_no_at_the_prompt_does_not_trigger_another_attempt():
    brain, provider, backend, _ = make(
        'type "sample"\n', decider=FakeDecider({"risk": 4}), dry_run=False, app_response_timeout_s=0.01
    )

    async def decline(cmd, verdict):
        # The input monitor also sees the user's answer in the terminal.
        brain.interrupt("user key_down")
        return False

    brain.gate.live = True
    brain.gate.confirm = decline
    result = asyncio.run(brain.run("fill the form"))
    assert result.status == "stopped" and len(provider.calls) == 1
    assert backend.posted == []


def test_a_declined_release_still_lets_go_where_the_mouse_went_down_before_the_run_stops():
    # The stop comes after the refused release's own let-go, which it
    # would otherwise skip as interrupted.
    async def decline(cmd, verdict):
        return False

    script = 'move 10 72\nhold mouse\nmove 70 74\nrelease mouse\npress tab\ndone "x"\n'
    brain, provider, backend, _ = make(script, decider=ReleaseIsRisky(), dry_run=False, app_response_timeout_s=0.01)
    brain.gate.live = True
    brain.gate.confirm = decline
    result = asyncio.run(brain.run("drag"))
    lines = [t.command for t in result.timings]
    assert result.status == "stopped" and result.summary == "release denied", result.summary
    # The refused release moved back to the press point and let go there.
    assert lines[-2:] == ["move 10 72  [release where pressed]", "release mouse  [release where pressed]"], lines
    kinds = [e.kind for e in backend.posted]
    assert kinds.count("mouse_down") == 1 and kinds[-1] == "mouse_up"
    assert "key_down" not in kinds  # press tab never ran


class ReleaseIsRisky(FakeDecider):
    """Scores only the release as risky, so the hold runs and the release asks."""

    async def decide(self, questions, *, text="", images=(), state=None):
        self.answers = {"risk": 4 if "Proposed action: release" in text else 0, "step_done": 0.0}
        return await super().decide(questions, text=text, images=images, state=state)


class PressIsRisky(FakeDecider):
    async def decide(self, questions, *, text="", images=(), state=None):
        self.answers = {"risk": 4 if "Proposed action: press" in text else 0, "step_done": 0.0}
        return await super().decide(questions, text=text, images=images, state=state)


DRAG = "move 10 72\nhold mouse\nmove 70 74\n"


def lets_go_where_it_went_down(posted):
    """The button went down after the first move; a stop drags it back
    there and lets go there, not where the drag had got to."""
    down = posted[0]  # the first move: where `hold mouse` pressed
    assert down.kind == "mouse_move"
    assert [e.kind for e in posted].count("mouse_down") == 1
    back, up = posted[-2:]
    assert (back.kind, up.kind) == ("mouse_drag", "mouse_up"), [e.describe() for e in posted]
    assert (back.x, back.y) == (up.x, up.y) == (down.x, down.y)


def test_a_declined_line_mid_drag_stops_the_run_and_lets_go_where_the_mouse_went_down():
    # The stop used to come before the let-go, so the executor refused the
    # move back and the button went up where the drag had got to.
    async def decline(cmd, verdict):
        return False

    brain, provider, backend, _ = make(
        DRAG + 'press a\ndone "x"\n', decider=PressIsRisky(), dry_run=False, app_response_timeout_s=0.01
    )
    brain.gate.live = True
    brain.gate.confirm = decline
    result = asyncio.run(brain.run("drag"))
    assert result.status == "stopped" and result.summary == "press denied"
    lets_go_where_it_went_down(backend.posted)


def test_esc_twice_mid_drag_lets_go_where_the_mouse_went_down():
    script = DRAG + 'wait 200\nmove 90 74\ndone "x"\n'
    brain, provider, backend, _ = make(script, dry_run=False, app_response_timeout_s=0.01)
    post = backend.post

    def post_then_esc(ev):
        post(ev)
        if ev.kind == "mouse_drag" and not brain.killswitch.stopped:
            brain.killswitch.trigger("Esc pressed twice")  # mid-drag, over whatever is under it

    backend.post = post_then_esc
    result = asyncio.run(brain.run("drag"))
    assert result.status == "stopped"
    lets_go_where_it_went_down(backend.posted)


def test_release_all_after_a_stop_still_moves_back_first():
    brain, provider, backend, _ = make('done "x"\n', dry_run=False)
    ex = brain.executor
    frame = brain.ring.newest()

    async def go():
        for line in ("move 10 72", "hold mouse", "move 70 74"):
            await ex.execute(parse_line(line, width=frame.width, height=frame.height), frame)
        brain.killswitch.trigger("screen capture failed")  # #337 calls release_all at once
        return ex.release_all()

    released = asyncio.run(go())
    assert [e.kind for e in released] == ["mouse_drag", "mouse_up"]
    lets_go_where_it_went_down(backend.posted)
    assert ex.pressed_at is None and ex.held.button is None


def test_a_release_all_line_still_lets_go_where_the_pointer_is():
    brain, provider, backend, _ = make(DRAG + 'release all\ndone "x"\n', dry_run=False, app_response_timeout_s=0.01)
    asyncio.run(brain.run("drag and drop"))
    kinds = [e.kind for e in backend.posted]
    assert kinds == ["mouse_move", "mouse_down", "mouse_drag", "mouse_up"], kinds
    assert backend.posted[-1].x is None  # up where the drag ended, as planned


def test_takeover_while_the_gate_decides_skips_the_typing_line():
    # From dev #202 (Platform): the user takes over while the safety gate is
    # still judging a `type` line. Fake input and a fake decider only;
    # nothing reaches the OS.
    class TakeoverDuringRisk(FakeDecider):
        brain = None

        async def decide(self, questions, **kw):
            if self.brain is not None and any(q.name == "risk" for q in questions):
                self.brain.interrupt("user mouse_move")
                await asyncio.sleep(0)
            return await super().decide(questions, **kw)

    decider = TakeoverDuringRisk({"risk": 0, "step_done": 0.9})
    script = 'type "' + "x" * 45 + '"\npress return\ndone "filled"\n'
    brain, provider, backend, _ = make(script, decider=decider, dry_run=False, app_response_timeout_s=0.01)
    decider.brain = brain
    provider.chunk = len(script)
    brain.executor.live = True
    asyncio.run(brain.run("fill the form"))
    assert backend.posted == []
    assert any(line.endswith("(skipped: interrupted)") and line.startswith("type") for line in brain.confirmed)
