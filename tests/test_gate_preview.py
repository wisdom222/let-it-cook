"""computer.safety.started names where a line will act, so the overlay can fly
there while the gate decides. Feedback only: a line the user declines still
never reaches the client."""

import asyncio
import json

import pytest

from test_server import ack, client, send

from letitcook.providers.fake import FakeProvider


def planner(monkeypatch, *lines):

    class Planner(FakeProvider):
        async def stream(self, *a, **kw):
            for line in lines:
                yield line + "\n"

    monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: Planner())


async def run_task(mode="dry-run", approve=True, stop_when=None):
    """Every event of one typed task: commands acknowledged, confirmations
    answered with `approve`, until the task ends (or, after a declined
    confirmation, half a second later, then Stop)."""
    seen = []
    async with client(mode) as (ws, s):
        await send(ws, "input.text.append", text="do the task")
        declined_at = None
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(5):
            while declined_at is None or loop.time() < declined_at + 0.5:
                try:
                    raw = await asyncio.wait_for(ws.recv(), 0.1)
                except TimeoutError:
                    continue
                e = json.loads(raw)
                seen.append(e)
                d = e["data"]
                if e["type"] == "computer.commands":
                    for c in d["cmds"]:
                        await ack(ws, c)
                elif e["type"] == "confirm.request":
                    await send(ws, "confirm.reply", confirm_id=d["confirm_id"], approved=approve)
                    if not approve and declined_at is None:
                        declined_at = loop.time()
                elif (e["type"] == "task.updated" and d.get("state") in ("done", "stopped")) or (
                    stop_when and stop_when(e)
                ):
                    break
        await s.stop()
        return seen, list(s.acted)


def test_started_carries_the_target_before_the_gate_answers(monkeypatch):
    planner(monkeypatch, "click 4 6", 'done "ok"')
    seen, acted = asyncio.run(run_task())
    kinds = [e["type"] for e in seen]
    started = seen[kinds.index("computer.safety.started")]["data"]
    assert started["target"] == dict(x=4, y=6, display=7) and started["frame_seq"] == 17
    first = next(e["data"]["cmds"][0] for e in seen if e["type"] == "computer.commands")
    assert first["cmd_id"] == started["cmd_id"] and first["target"] == started["target"]
    assert kinds.index("computer.safety.started") < kinds.index("computer.commands")
    assert [a[2] for a in acted] == ["click 4 6"]


def test_lines_without_a_point_send_no_target(monkeypatch):
    planner(monkeypatch, 'say "hello"', 'done "ok"')
    seen, _ = asyncio.run(run_task())
    started = [e["data"] for e in seen if e["type"] == "computer.safety.started"]
    assert started and all("target" not in d and "frame_seq" not in d for d in started)


@pytest.mark.parametrize("line", ["click 4 6", "box 1 1 5 5 @status keep", "box 1 1 5 5 keep"])
def test_stopping_during_a_direct_preview_does_not_require_a_completed_line(tmp_path, monkeypatch, line):
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch) as client:
            b = client.session.brain()
            b.cfg.draw = True
            emit = client.session.emit

            async def interrupt(kind, **data):
                if kind == "computer.safety.started":
                    b.killswitch.trigger("Stop")
                await emit(kind, **data)

            client.session.emit = interrupt
            await b.raw([line, 'type "next"'])
            assert not client.lines
            assert len(client.data("computer.safety.started")) == 1
            if line.startswith("click"):
                assert client.data("computer.safety.finished")[-1]["withdrawn"]
            else:
                assert b.draw_budget.turn_count == 1
                assert not b.draw_budget.kept and b.draw_budget.kept_anonymous == 0

    asyncio.run(run())


@pytest.mark.parametrize("when", ["computer.safety.started", "computer.label.updated", "computer.commands"])
def test_direct_input_stays_cancelled_if_a_mac_callback_returns_late(tmp_path, monkeypatch, when):
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch) as client:
            brain = client.session.brain()
            emit = client.session.emit
            pending = asyncio.Event()

            async def slow(kind, **data):
                await emit(kind, **data)
                if kind == when and not pending.is_set():
                    pending.set()
                    try:
                        await asyncio.Future()
                    except asyncio.CancelledError:
                        pass

            client.session.emit = slow
            async with asyncio.timeout(2):
                job = asyncio.create_task(brain.raw(["click 4 6", "press tab"]))
                await pending.wait()
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
            assert client.lines == (["click 4 6"] if when == "computer.commands" else [])
            assert job.cancelled() and not client.session.pending

    asyncio.run(run())


@pytest.mark.parametrize("line", ["box 1 1 6 6 @old keep", "box 1 1 6 6 @old", "erase @old", "clear"])
def test_failed_redraw_keeps_existing_marks(tmp_path, monkeypatch, line):
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch) as client:
            b = client.session.brain()
            b.cfg.draw = True
            await b.raw(["box 1 1 5 5 @old keep", "box 1 1 5 5 keep"])
            client.reply = {"ok": False, "error": "draw_secure_field"}
            await b.raw([line])
            assert client.lines[-1] == line
            assert b.draw_budget.kept == {"old"} and b.draw_budget.kept_anonymous == 1
            b.draw_event("paused")
            assert not b.draw_budget.kept and b.draw_budget.kept_anonymous == 0

    asyncio.run(run())


@pytest.mark.parametrize("line", ["click 4 6", "hold mouse"])
def test_stop_in_preview_keeps_only_the_first_action(tmp_path, monkeypatch, line):
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch) as client:
            b = client.session.brain(model=FakeProvider(script=[f"click 4 6\n{line}\nhold mouse\n"]))
            emit = client.session.emit

            async def interrupt(kind, **data):
                if kind == "computer.safety.started" and client.lines:
                    b.killswitch.trigger("Stop")
                await emit(kind, **data)

            client.session.emit = interrupt
            await b.run("test")
            assert client.lines == b._turn_actions == ["click 4 6"]
            assert b._held_at is None and "mouse" not in b._planned_held

    asyncio.run(run())


def test_a_declined_line_shows_its_target_but_never_reaches_the_client(monkeypatch):
    from letitcook.safety.gate import SafetyGate, Verdict

    async def risky(self, cmd, frame=None, context="", under="", targets=(), held=(), app=None):
        return Verdict("confirm", "risk 0.90 >= 0.6", 0.9)

    from letitcook.server import dispatch

    monkeypatch.setattr(SafetyGate, "assess", risky)
    # This planner stands in for a real model: Background asks before a
    # risky click, where dry-run would only record that it would ask.
    monkeypatch.setattr(dispatch, "SCRIPTED_VENDORS", set())
    planner(monkeypatch, "click 4 6", 'done "ok"')
    seen, acted = asyncio.run(run_task("background", approve=False))
    kinds = [e["type"] for e in seen]
    assert seen[kinds.index("computer.safety.started")]["data"]["target"]["x"] == 4
    assert "confirm.request" in kinds
    assert not any(
        c["line"] == "click 4 6" for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]
    )
    assert not acted
    # The brain withdraws the preview, so the overlay goes back.
    assert withdrawn(seen) == [seen[kinds.index("computer.safety.started")]["data"]["cmd_id"]]


def withdrawn(seen):
    return [e["data"]["cmd_id"] for e in seen if e["type"] == "computer.safety.finished" and e["data"].get("withdrawn")]


def turns(monkeypatch, *replies):
    """A planner that writes `replies[i]` on turn i, then only `done`."""
    calls = []

    class Planner(FakeProvider):
        async def stream(self, *a, **kw):
            calls.append(1)
            for line in replies[len(calls) - 1] if len(calls) <= len(replies) else ['done "ok"']:
                yield line + "\n"

    monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: Planner())


def test_a_sent_line_is_never_withdrawn(monkeypatch):
    planner(monkeypatch, "click 4 6", 'done "ok"')
    seen, acted = asyncio.run(run_task())
    assert acted and withdrawn(seen) == []


def test_an_allowed_line_dropped_as_stale_is_withdrawn(monkeypatch):
    from letitcook.server import dispatch

    monkeypatch.setattr(dispatch, "stale", lambda *a: True)  # the screen moved under the target
    turns(monkeypatch, ["click 4 6"])
    # The brain then waits for a fresh frame to replan: stop at the withdrawal.
    seen, acted = asyncio.run(run_task(stop_when=lambda e: e["data"].get("withdrawn") is True))
    started = next(e["data"] for e in seen if e["type"] == "computer.safety.started" and "target" in e["data"])
    assert started["cmd_id"] in withdrawn(seen)
    sent = [c["cmd_id"] for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
    assert started["cmd_id"] not in sent and not acted


def test_a_line_the_repeat_guard_skips_is_withdrawn(monkeypatch):
    from letitcook.brain.loop import Brain

    monkeypatch.setattr(Brain, "_repeats", lambda self, cmd: cmd.verb == "click")
    turns(monkeypatch, ["click 4 6"])
    seen, acted = asyncio.run(run_task())
    started = next(e["data"] for e in seen if e["type"] == "computer.safety.started" and "target" in e["data"])
    assert started["cmd_id"] in withdrawn(seen) and not acted


def test_a_line_stopped_after_the_working_label_is_withdrawn(monkeypatch):
    # #168: WireSink checks the stop again after its "Working" label and posts
    # nothing; that line never went out, so its preview is taken back.
    from letitcook.brain.loop import Brain
    from letitcook.server.session import Session

    stopped = []
    label, stopping = Session.label, Brain._stopping

    async def label_then_stop(self, value):
        await label(self, value)
        if value == "Working":
            stopped.append(1)  # the stop lands while the label goes out

    monkeypatch.setattr(Session, "label", label_then_stop)
    monkeypatch.setattr(Brain, "_stopping", lambda self: bool(stopped) or stopping(self))
    turns(monkeypatch, ["click 4 6"])
    seen, acted = asyncio.run(run_task(stop_when=lambda e: e["data"].get("withdrawn") is True))
    started = next(e["data"] for e in seen if e["type"] == "computer.safety.started" and "target" in e["data"])
    assert stopped and started["cmd_id"] in withdrawn(seen)
    sent = [c["cmd_id"] for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
    assert started["cmd_id"] not in sent and not acted
