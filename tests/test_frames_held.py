"""While the Mac app holds screen frames (it cannot hide a focused password
field, or has no Accessibility access) it says so in client.state. The brain
then starts no turn and Live acts on nothing, since the newest frame may be
stale; once frames flow again only a frame newer than the hold is planned on.
If the hold lasts, the run stops and names the cause."""

import asyncio

import pytest
from test_server import ack, client, frame, send, until

HELD = "frame held: focused password field has no bounds"
NO_ACCESS = "frame held: Accessibility is off, so password fields cannot be hidden"


async def state(ws, **extra):
    await send(ws, "client.state", held=[], frontmost_app=None, pointer={"x": 1, "y": 1}, **extra)
    await asyncio.sleep(0.05)


def test_client_state_starts_and_ends_the_hold():
    async def run():
        async with client("background") as (ws, s):
            await state(ws, frames_held=HELD, frames_held_since=3.5)
            reason, since = s.frames_held
            assert reason == HELD and since >= s.ring.newest().t
            # A changed reason keeps when the hold began.
            await state(ws, frames_held=NO_ACCESS, frames_held_since=3.5)
            assert s.frames_held == (NO_ACCESS, since)
            await state(ws)
            assert s.frames_held is None

    asyncio.run(run())


@pytest.mark.parametrize("phase", ["connecting", "approval"])
def test_losing_an_active_screen_interrupts_the_planner_before_the_next_send(tmp_path, monkeypatch, phase):
    from test_routines import app

    from letitcook.providers.fake import FakeProvider

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as sim:
            s = sim.session
            ready, release = asyncio.Event(), asyncio.Event()
            uploads = []
            planner = FakeProvider(script='press cmd+delete\ndone "removed"\n')

            async def delayed(messages, *, images, **kwargs):
                ready.set()
                await release.wait()
                uploads.extend(images)
                yield 'done "inspected"\n'

            if phase == "connecting":
                planner.stream = delayed
            else:
                sim.approve = None
                ready = sim.blocked
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            await sim.receive("input.text.append", text="Inspect the toolbar")
            await asyncio.wait_for(ready.wait(), 1)
            s.note_frames_held(HELD)
            s.note_frames_held(None)
            sim.frame()
            release.set()
            if phase == "approval":
                key = sim.data("confirm.request")[-1]["confirm_id"]
                await sim.receive("confirm.reply", confirm_id=key, approved=True)
            await asyncio.wait_for(asyncio.gather(s.job, return_exceptions=True), 1)
            result = sim.data("task.updated")[-1]
            assert result["state"] == "stopped" and "Screen sharing paused" in result["notes"][-1]
            assert not uploads and not sim.commands and not s.pending
            assert not s.turn_busy() and s.current is None and not s.history
            sim.after = lambda app: app.frame(color="blue")
            assert (await sim.ask("scroll down"))["state"] == "done"

    asyncio.run(run())


def test_the_prompt_uses_current_client_state_without_old_holds_or_private_fields():
    async def run():
        async with client() as (ws, s):
            await state(ws, frames_held=NO_ACCESS, frames_held_since=0.1)
            brain = s.brain(planning=True)
            await send(
                ws,
                "client.state",
                held=[],
                frontmost_app="Preview",
                frontmost_bundle="private.bundle",
                ax_focus={"role": "AXButton", "title": "private title"},
                pointer={"x": 1, "y": 2},
            )
            await ws.send(frame(18))
            assert await s.ring.wait_for(lambda f: f.seq == 18, timeout=1)
            text = " ".join(brain.hints)
            assert "Preview" in text and NO_ACCESS not in text and "frames_held" not in s.state
            assert "private" not in text and "Preview" not in " ".join(brain.public_hints)

    asyncio.run(run())


@pytest.mark.parametrize("bad", [12, "", "x" * 201, "line\nbreak"])
def test_a_malformed_hold_is_refused(bad):
    async def run():
        async with client("background") as (_, s):
            with pytest.raises(ValueError):
                s.note_frames_held(bad)

    asyncio.run(run())


def test_no_turn_plans_on_a_frame_from_before_the_hold():
    async def run():
        async with client("background") as (ws, s):
            await state(ws, frames_held=HELD, frames_held_since=1.0)
            b = s.brain(planning=True)
            waiting = asyncio.create_task(b._wait_frames())
            await asyncio.sleep(0.3)
            assert not waiting.done()  # held: no turn starts
            await state(ws)
            await asyncio.sleep(0.3)
            assert not waiting.done()  # flowing again, but only the old frame so far
            await ws.send(frame(seq=18))
            await send(ws, "media.frame.meta", seq=18, display=7)
            assert await asyncio.wait_for(waiting, 3) is None
            assert s.ring.newest().seq == 18

    asyncio.run(run())


def test_the_run_stops_and_names_the_cause_when_frames_stay_held():
    async def run():
        async with client("background") as (ws, s):
            await state(ws, frames_held=NO_ACCESS, frames_held_since=1.0)
            b = s.brain(planning=True)
            b.cfg.frames_held_max_s = 0.2
            assert await b._wait_frames() == NO_ACCESS
            result = await asyncio.wait_for(b.run("click the Save button"), 10)
            assert result.status == "error"
            assert "stopped sending the screen" in result.error and "Accessibility is off" in result.error
            assert result.commands == 0

    asyncio.run(run())


def test_live_acts_on_nothing_while_frames_are_held():
    async def run():
        async with client("background", target_app="FixtureApp") as (ws, s):
            await state(ws, frames_held=HELD, frames_held_since=1.0)
            out = await s.live_act(["click 10 10"])
            assert len(out) == 1 and out[0].startswith("held: the app is not sending the screen")
            assert HELD in out[0]

    asyncio.run(run())


@pytest.mark.parametrize(
    "op, args", [("observe", {}), ("act", {"lines": ["click 10 10"]}), ("decide", {"questions": ["is it saved?"]})]
)
def test_mcp_shows_judges_and_acts_on_nothing_while_frames_are_held(op, args):
    async def run():
        async with client("background", target_app="FixtureApp") as (ws, s):
            await state(ws, frames_held=HELD, frames_held_since=1.0)
            with pytest.raises(ValueError, match="held: the app is not sending the screen"):
                await s.call(op, **args)

    asyncio.run(run())


def test_a_malformed_hold_rejects_the_whole_report():
    async def run():
        async with client("drive", drive_consent=True) as (ws, s):
            assert s.consent
            # The same report withdraws Drive consent; it is refused as a whole,
            # so nothing in it is half applied.
            await state(ws, frames_held=12, drive_consent=False)
            assert s.frames_held is None and s.consent and s.state.get("drive_consent") is not False

    asyncio.run(run())


def test_done_is_not_judged_from_a_frame_held_back():
    async def run():
        async with client("background") as (ws, s):
            await state(ws, frames_held=HELD, frames_held_since=1.0)
            b = s.brain(planning=True)
            b.cfg.frames_held_max_s = 0.2
            b.task = "save the note"
            assert await b._early_done() is None
            assert await b._verify_done("saved") is None

    asyncio.run(run())


def test_a_done_check_that_times_out_while_held_names_the_hold():
    from test_brain import make

    brain, _, _, _ = make('done "saved"\n', max_turns=1, frames_held_max_s=0.2, verify_done=True, dry_run=False)
    checks = []

    def held():
        # Frames flow while the turn plans; the hold begins before the done check.
        checks.append(1)
        return None if len(checks) == 1 else (HELD, brain.clock.now())

    brain.frames_held = held
    result = asyncio.run(brain.run("save the note"))
    assert result.status == "unverified" and result.verified_p is None
    assert HELD in result.error and "not checked" in result.error


def test_an_instant_command_waits_for_a_frame_from_after_the_hold():
    async def run():
        async with client("background") as (ws, s):
            await state(ws, frames_held=HELD, frames_held_since=1.0)
            await send(ws, "input.text.append", text="next tab")
            await asyncio.sleep(0.3)
            assert not s.job.done() and not s.acted  # nothing planned on the old frame
            await send(ws, "client.state", held=[], frontmost_app="Safari", keys_front=True, front_revision=1)
            await ws.send(frame(seq=18))
            await send(ws, "media.frame.meta", seq=18, display=7)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press control+tab"
            await ack(ws, c)
            await until(ws, "error", code="unverified")
            await asyncio.wait_for(s.job, 2)

    asyncio.run(run())


def test_an_instant_command_does_nothing_and_names_a_hold_that_lasts():
    async def run():
        async with client("background") as (ws, s):
            await state(ws, frames_held=NO_ACCESS, frames_held_since=1.0)
            make = s.brain

            def brain(*args, **kwargs):
                b = make(*args, **kwargs)
                b.cfg.frames_held_max_s = 0.2
                return b

            s.brain = brain
            await send(ws, "input.text.append", text="next tab")
            err = await until(ws, "error", code="instant")
            assert "stopped sending the screen" in err["message"] and "Accessibility is off" in err["message"]
            await asyncio.wait_for(s.job, 2)
            assert not s.acted

    asyncio.run(run())


def test_resume_needs_a_post_clear_frame_even_for_same_pixels_time_and_restarted_sequence(monkeypatch):
    from letitcook.commands import parse_line
    from letitcook.providers.fake import FakeProvider

    async def run():
        async with client("dry-run") as (ws, s):
            old = s.ring.newest()
            monkeypatch.setattr(s.clock, "now", lambda: old.t)
            s.note_frames_held(HELD)
            s.media(frame(18))
            s.note_frames_held(None)
            assert not s.ring.visible()
            work = asyncio.create_task(s.call("observe"))
            await asyncio.sleep(0)
            assert not work.done()
            s.media(frame(1))
            assert (await work)["seq"] == 1
            assert not s.ring.newest().changed and not s.ring.current(old)
            with pytest.raises(ValueError, match="sequence"):
                s.media(frame(1))
            planner = FakeProvider(script='done "read"\n')
            b = s.brain(planning=True, model=planner)
            b.cfg.frames_per_turn = 4
            b.cfg.verify_done = False
            b._inspect(parse_line("inspect 10 12 30 25"), old)
            work = asyncio.create_task(b.run("Read label"))
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, cmd)
            assert (await work).status == "done"
            assert planner.calls[0]["images"] == 1

    asyncio.run(run())


@pytest.mark.parametrize("operation", ["act", "decide", "observe"])
def test_a_second_hold_invalidates_an_existing_recovery_wait(operation):
    async def run():
        async with client("background") as (_, s):
            s.note_frames_held(HELD)
            s.note_frames_held(None)
            work = asyncio.create_task(s.call(operation, lines=["press tab"], questions=[]))
            async with asyncio.timeout(1):
                while not s.ring._waiters:
                    await asyncio.sleep(0)
                s.note_frames_held(NO_ACCESS)
                s.note_frames_held(None)
                s.media(frame(18))
                with pytest.raises(ValueError, match="held:"):
                    await work
            assert not s.pending

    asyncio.run(run())


@pytest.mark.parametrize("pause", ["confirmation", "label", "ack"])
def test_no_action_from_before_a_hold_is_sent_after_recovery(tmp_path, monkeypatch, pause):
    from test_routines import app

    from letitcook.providers.fake import FakeProvider

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as sim:
            provider = FakeProvider()
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: provider)
            s = sim.session

            def resume(*_):
                s.note_frames_held(HELD)
                s.note_frames_held(None)
                sim.frame()
                assert not s.frame_hold()

            if pause == "confirmation":
                sim.approve = None
                work = asyncio.create_task(s.call("act", lines=["press cmd+delete"]))
                async with asyncio.timeout(2):
                    await sim.blocked.wait()
                resume()
                key = sim.data("confirm.request")[0]["confirm_id"]
                await sim.receive("confirm.reply", confirm_id=key, approved=True)
                result = await work
            else:
                if pause == "label":
                    label = s.label

                    async def interrupt(value):
                        if value == "Working":
                            resume()
                        await label(value)

                    monkeypatch.setattr(s, "label", interrupt)
                else:
                    sim.after = resume
                result = await s.live_act(["click 10 10", "click 20 20"])
            assert sim.lines == (["click 10 10"] if pause == "ack" else [])
            assert "held:" in result[-1] and not provider.calls

    asyncio.run(run())
