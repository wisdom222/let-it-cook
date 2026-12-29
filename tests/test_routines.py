"""A synthetic app drives real session jobs. No WebSocket, capture, input or model service."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest

from letitcook.config import Config
from letitcook.decide.fake import FakeDecider
from letitcook.providers.fake import FakeProvider
from letitcook.server.session import HEADER, Session
from letitcook.telemetry import read_run
from test_protocol_spec import client_says, envelope, errors, jpeg
from test_routine_steps import BUTTON, FIELD, SEND, search, table


class App:
    def __init__(self, tmp_path):
        self.events = []
        self.sent = []
        self.commands = []
        self.approve = True
        self.reply = {"ok": True}
        self.after = None
        self.blocked = asyncio.Event()
        self.session = Session(
            Config(
                provider="fake",
                decider="fake",
                data_dir=str(tmp_path),
                app_response_timeout_s=0.1,
                log_sessions=True,
                runs_dir=str(tmp_path / "logs"),
                stt="fake:Run weekly report.",
            ),
            self,
        )

    async def receive(self, kind, **data):
        await client_says(self.session, kind, self.sent, **data)

    async def send(self, message):
        event = json.loads(message)
        self.events.append(event)
        data = event["data"]
        if event["type"] == "computer.commands":
            cmd = data["cmds"][0]
            self.commands.append(cmd)
            if self.after:
                self.after = self.after(self)
            if self.reply is None:
                self.blocked.set()
                return
            reply, self.reply = self.reply, {"ok": True}
            await self.receive("computer.command.results", results=[dict(cmd_id=cmd["cmd_id"], at=0.5, **reply)])
        elif event["type"] == "confirm.request":
            if self.approve is None:
                self.blocked.set()
                return
            await self.receive("confirm.reply", confirm_id=data["confirm_id"], approved=self.approve)

    def frame(self, *elements, color="white"):
        seq = self.session.ring.seq + 1
        # The client timestamp on every post-command frame is later than the 0.5 s acknowledgement.
        self.session.clock.t0_mono -= 0.05
        self.session.media(HEADER.pack(1, float(seq), seq) + jpeg(color=color))
        self.session.ring.newest().meta.update(captured=float(seq), meta_received=True)
        current = table(*elements, seq=seq)
        if self.commands and self.commands[-1].get("element", {}).get("search"):
            current.after_search = self.commands[-1]["cmd_id"]
        self.session.elements.put(current)

    def data(self, kind):
        return [e["data"] for e in self.events if e["type"] == kind]

    def typed(self, field, button):
        self.frame(field, button)
        return lambda client: client.results(field, button)

    def results(self, field, button):
        heading = dict(n=10, role="AXStaticText", x=4, y=40, w=110, h=16, value="Results for " + field["value"])
        self.frame(field, button, heading)

    @property
    def lines(self):
        return [c["line"] for c in self.commands]

    async def register(self, plan=None, name="weekly report"):
        plan = plan or search().candidate("done").payload()
        await self.receive("routines.set", routines=[dict(name=name, plan=plan)])

    async def ask(self, text="run weekly report", **kwargs):
        await self.receive("input.text.append", text=text, **kwargs)
        await asyncio.wait_for(self.session.job, timeout=4)
        return self.data("task.updated")[-1]


@asynccontextmanager
async def app(tmp_path, monkeypatch, *, mode="dry-run", enabled=True):
    def unexpected(*args):
        pytest.fail("a clean replay must not construct a planner")

    monkeypatch.setattr("letitcook.server.session.get_provider", unexpected)
    monkeypatch.setattr("letitcook.server.session.get_decider", lambda *_: FakeDecider({"step_done": 1.0}))
    client = App(tmp_path)
    try:
        await client.session.create(
            dict(mode=mode, modes=[mode], target_app="FixtureApp", capabilities=["routines"] if enabled else [])
        )
        client.frame(FIELD, BUTTON, SEND)
        yield client
        for event in client.events:
            assert not errors(event), errors(event)
    finally:
        await client.session.close()


def test_save_then_replay_uses_the_current_elements_and_zero_planner_requests(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as first:
            planner = FakeProvider(script=['type #1 "Jev"\npress #2\ndone "searched"\n'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            done = await first.ask("search for Jev")
            assert len(planner.calls) == 1
            assert any(e["type"] == "turn" for e in read_run(first.session.telemetry.path))
            assert done["state"] == "done" and done["routine"] == search().candidate("done").payload()
            assert first.data("session.created")[0]["routines"] is True

        async with app(tmp_path, monkeypatch) as second:
            await second.register(done["routine"])
            second.frame(dict(FIELD, n=9), dict(BUTTON, n=7))
            second.after = lambda client: client.frame(dict(BUTTON, n=8))
            replay = await second.ask(" RUN   Weekly Report ")
            assert replay["state"] == "done" and "routine" not in replay
            assert second.lines == ['type #9 "Jev"', "press #8"]
            assert [c["element"]["table"] for c in second.commands] == ["table2", "table3"]
            assert all(c["mode"] == "dry-run" for c in second.commands)
            assert len(second.data("computer.safety.finished")) == len(second.data("clock.report")) == 2
            events = read_run(second.session.telemetry.path)
            assert [e["type"] for e in events] == ["task_start", "run_done"]
            assert events[-1]["turns"] == 0 and events[-1]["commands"] == 2
            assert len(planner.calls) == 1

    asyncio.run(run())


def test_changed_label_hands_only_the_remaining_work_to_normal_planning(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            planner = FakeProvider(script=['press #5\ndone "found"\n'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            await client.register()
            client.after = lambda app: app.frame(dict(BUTTON, n=5, title="Find"))
            done = await client.ask()
            assert done["state"] == "done" and "routine" not in done
            assert client.lines == ['type #1 "Jev"', "press #5", 'done "found"']
            assert len(planner.calls) == 1
            prompt = planner.calls[0]["messages"][1].content
            assert "search for Jev" in prompt and "1 of 2 actions already completed" in prompt
            assert "Find" in prompt
            assert "actions already completed" not in client.session.telemetry.path.read_text()

    asyncio.run(run())


def send_plan():
    return dict(request="Send this", target="FixtureApp", steps=[dict(action="press", role="AXButton", label="Send")])


@pytest.mark.parametrize("approved", [True, False])
def test_confirm_each_send_and_never_replan_denial(tmp_path, monkeypatch, approved):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register(send_plan())
            client.approve = approved
            done = await client.ask()
            assert len(client.data("confirm.request")) == 1
            assert "Send" in client.data("confirm.request")[0]["summary"]
            assert done["state"] == ("done" if approved else "stopped")
            assert client.lines == (["press #3"] if approved else [])
            if approved:
                assert client.commands[0]["mode"] == "background"

    asyncio.run(run())


@pytest.mark.parametrize("waiting", ["confirmation", "ack"])
def test_escape_and_busy_during_replay(tmp_path, monkeypatch, waiting):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            if waiting == "confirmation":
                client.approve = None
            else:
                client.reply = None
            await client.register(send_plan())
            await client.receive("input.text.append", text="run weekly report")
            await asyncio.wait_for(client.blocked.wait(), 2)
            with pytest.raises(ValueError, match="busy"):
                await client.session.start("run weekly report", user=True)
            await client.receive("computer.input.nack", scope="escape", cmd_ids=[], released=[])
            assert client.session.job.cancelled() and not client.session.pending
            assert client.data("task.updated")[-1]["state"] == "stopped"
            assert client.lines == ([] if waiting == "confirmation" else ["press #3"])
            client.approve, client.reply = True, {"ok": True}
            client.frame(SEND)
            assert (await client.ask())["state"] == "done"

    asyncio.run(run())


def test_missing_ack_is_not_a_reason_to_repeat_an_action(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            client.reply = {"ok": False, "error": "no acknowledgement"}
            assert (await client.ask())["state"] == "stopped"
            assert client.lines == ['type #1 "Jev"']
            assert "Check the app" in client.data("error")[-1]["message"]

    asyncio.run(run())


@pytest.mark.parametrize("when", ["table", "confirmation", "privacy", "ack", "refusal", "next_frame"])
def test_interrupting_a_replay_never_completes_or_starts_another_planner(tmp_path, monkeypatch, when):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            s = client.session
            await client.register(search().candidate("done").payload() if when == "next_frame" else send_plan())

            async def stopped(*_):
                s.planning.killswitch.trigger("stopped")
                client.frame()  # a missing target would normally switch to the planner

            if when == "table":
                monkeypatch.setattr(s.elements, "wait_for", stopped)
            elif when in ("confirmation", "privacy"):

                async def interrupt(*_):
                    if when == "privacy":
                        monkeypatch.setattr(s, "guard_tripped", lambda: True)
                    else:
                        s.planning.interrupt()
                    return True

                monkeypatch.setattr(s, "confirm", interrupt)
            elif when != "next_frame":

                def interrupt_after_send(app):
                    s.planning.interrupt()
                    app.frame(SEND)

                client.after = interrupt_after_send
                if when == "refusal":
                    client.reply = {"ok": False, "error": "stale_target"}
            result = await client.ask()
            assert result["state"] == "stopped"
            assert len(client.lines) == (0 if when in ("table", "confirmation", "privacy") else 1)
            assert not s.history and "Routine finished" not in result["notes"]

    asyncio.run(run())


@pytest.mark.parametrize("path", ["instant", "reviewed", "routine"])
@pytest.mark.parametrize("arrives", ["before", "during", "fresh"])
def test_search_checks_when_the_updated_table_was_captured(tmp_path, monkeypatch, path, arrives):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:

            def response(app):
                app.frame(dict(FIELD, value="Jev"), BUTTON)
                app.session.ring.newest().meta["captured"] = 0.5 if arrives == "during" else 0.4
                if arrives == "fresh":
                    asyncio.get_running_loop().call_soon(app.frame, dict(FIELD, value="Jev"), dict(BUTTON, n=5))
                    return lambda c: c.results(dict(FIELD, value="Jev"), dict(BUTTON, n=5))

            client.after = response
            if path == "instant":
                result = await client.ask("Type Jev into the search field, then press the Search button.")
            else:
                await client.register()
                result = await client.ask(routine_only=path == "reviewed")
            assert (result["state"] == "done") == (arrives == "fresh")
            assert client.lines == ['type #1 "Jev"'] + (["press #5"] if arrives == "fresh" else [])

    asyncio.run(run())


def focus_then_press():
    plan = search().candidate("done").payload()
    plan["steps"][0] = dict(action="focus", role="AXTextField", label="Search")
    return plan


@pytest.mark.parametrize("next_step", ["press", "plan"])
@pytest.mark.parametrize("replacement", [False, True])
def test_only_the_newest_post_input_view_can_resume_a_routine(tmp_path, monkeypatch, next_step, replacement):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            plan = focus_then_press()
            if next_step == "plan":
                plan["steps"][1] = dict(action="plan")
            await client.register(plan)
            planner = FakeProvider(script=['done "checked"\n'])
            plans = []

            def provider(*args):
                plans.append(client.session.ring.seq)
                return planner

            monkeypatch.setattr("letitcook.server.session.get_provider", provider)

            def repaint(c):
                c.frame(dict(BUTTON, n=5))
                c.frame(dict(BUTTON, n=6))
                c.session.ring.newest().meta["captured"] = 0.4  # late repaint from before focus
                if replacement:
                    asyncio.get_running_loop().call_later(0.01, c.frame, dict(BUTTON, n=7))

            client.after = repaint
            result = await client.ask()
            assert plans == ([4] if replacement and next_step == "plan" else [])
            if replacement and next_step == "press":
                assert client.lines == ["focus #1", "press #7"]
                assert result["state"] == "done"
            elif not replacement:
                assert result["state"] == "stopped" and client.lines == ["focus #1"]

    asyncio.run(run())


@pytest.mark.parametrize("replaced", [True, False])
def test_routine_rechecks_a_frame_after_waiting_for_controls(tmp_path, monkeypatch, replaced):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register(focus_then_press())
            s = client.session
            planner = FakeProvider(script=['done "checked"\n'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)

            def repaint():
                s.media(HEADER.pack(1, 2, 2) + jpeg())
                if replaced:
                    s.ring.newest().meta.update(captured=2, meta_received=True)

            wait = s.elements.wait_for
            reads = []

            async def replace(frame, *args, **kwargs):
                reads.append(frame.seq)
                if frame.seq == 2:
                    if replaced:
                        s.media(HEADER.pack(1, 3, 3) + jpeg())
                        s.ring.newest().meta.update(captured=3, meta_received=True)
                        asyncio.get_running_loop().call_soon(s.elements.put, table(dict(BUTTON, n=7), seq=3))
                    else:
                        frame.meta.update(captured=0.1, meta_received=True)
                    s.elements.put(table(dict(BUTTON, n=5), seq=2))
                return await wait(frame, *args, **kwargs)

            def after(c):
                asyncio.get_running_loop().call_later(0.005, repaint)

            client.after, s.elements.wait_for = after, replace
            result = await client.ask()
            assert not planner.calls and 2 in reads
            assert (result["state"] == "done") == replaced
            assert client.lines == ["focus #1"] + (["press #7"] if replaced else [])

    asyncio.run(run())


@pytest.mark.parametrize("arrival", ["missing", "before", "after", "pause"])
def test_routine_waits_for_known_split_metadata_even_on_a_heartbeat(tmp_path, monkeypatch, arrival):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register(focus_then_press())
            s = client.session

            async def meta(seq, captured):
                await client.receive(
                    "media.frame.meta", seq=seq, width=128, height=96, display=1, scale=2.0, captured=captured
                )

            await meta(1, 0.1)

            async def heartbeat():
                await asyncio.sleep(0)  # after the acknowledgement
                s.media(HEADER.pack(1, 2, 2) + jpeg())
                s.elements.put(table(dict(BUTTON, n=8), seq=2))
                if arrival == "pause":
                    s.ring.set_held(True)
                elif arrival != "missing":
                    await asyncio.sleep(0.01)
                    await meta(2, 0.4 if arrival == "before" else 0.6)

            def repaint(c):
                tasks.append(asyncio.create_task(heartbeat()))

            tasks = []
            client.after = repaint
            result = await client.ask()
            await asyncio.gather(*tasks)
            assert (result["state"] == "done") == (arrival == "after")
            assert client.lines == ["focus #1"] + (["press #8"] if arrival == "after" else [])
            assert not s.ring._waiters

    asyncio.run(run())


@pytest.mark.parametrize("error", ["stale_target", "background_focus", "ax_focus_failed"])
def test_posted_refusal_does_not_repeat_the_action(tmp_path, monkeypatch, error):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register()
            client.after = lambda c: c.frame(FIELD, BUTTON)
            client.reply = {"ok": False, "error": error, "observed": {"via": "ax-value"}}
            assert (await client.ask())["state"] == "stopped"
            assert client.lines == ['type #1 "Jev"']
            assert "Check the app" in client.data("error")[-1]["message"]

    asyncio.run(run())


def test_only_an_ack_for_the_current_command_can_close_the_step(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register(send_plan())
            client.reply = None
            await client.receive("input.text.append", text="run weekly report")
            await asyncio.wait_for(client.blocked.wait(), 2)
            reply = dict(cmd_id=client.commands[-1]["cmd_id"], ok=True, at=0.5)
            rows = [None, {}, {"cmd_id": "other", "ok": False}, reply, dict(reply, ok=False)]
            await client.session.receive(json.dumps(envelope("computer.command.results", {"results": rows})))
            await asyncio.wait_for(client.session.job, 1)
            assert client.data("task.updated")[-1]["state"] == "done"
            assert client.lines == ["press #3"]

    asyncio.run(run())


@pytest.mark.parametrize("source", ["instant", "routine", "insert", "planned"])
def test_unconfirmed_write_warns_without_echoing_or_resending(tmp_path, monkeypatch, source):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            client.reply = {"ok": False, "error": "input_unverified"}
            if source == "instant":
                await client.ask("Type Jev into the search field, then press the Search button.")
            elif source == "routine":
                await client.register()
                await client.ask()
            elif source == "insert":
                await client.receive("answer.insert", text="Jev")
                await client.session.job
            else:
                planner = FakeProvider(script=['type #1 "Jev"\npress #2\ndone "searched"\n'])
                monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
                await client.ask("search for Jev")
            assert len(client.lines) == 1
            message = client.data("error")[-1]["message"]
            assert message.startswith("Check the app") and "Jev" not in message and "did not run" not in message
            if source != "insert":
                task = client.data("task.updated")[-1]
                assert task["outcome"] == "unverified" and task["notes"][-1] == message
                assert "routine" not in task

    asyncio.run(run())


def test_guide_target_capture_and_consent_remain_boundaries(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="guide") as client:
            await client.register()
            with pytest.raises(ValueError):
                await client.ask()
            client.session.modes.add("drive")
            with pytest.raises(ValueError, match="consent"):
                await client.session.start("run weekly report", mode="drive", user=True)
            client.session.mode = "dry-run"
            client.session.capture_mode = "screen"
            with pytest.raises(ValueError):
                await client.ask()
            client.session.capture_mode = "app"
            client.session.target_app = "Other"
            with pytest.raises(ValueError):
                await client.ask()
            assert not client.commands

    asyncio.run(run())


def test_no_implicit_access_by_history_or_mcp_and_no_cross_session_catalog(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            planner = FakeProvider(script=['done "ordinary task"'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            assert "routine" not in await client.ask(replay=True)
            await client.session.call("run_task", text="run weekly report", user=True)
            await client.session.job
            assert len(planner.calls) == 2 and all(line.startswith("done ") for line in client.lines)
            await client.receive("routines.set", routines=[])
            assert client.session.routines == {}
        async with app(tmp_path, monkeypatch, enabled=False) as other:
            assert not other.session.routines and "routines" not in other.data("session.created")[0]
            with pytest.raises(ValueError):
                await other.register()

    asyncio.run(run())


def test_bad_registration_is_atomic_and_no_client_can_upload_command_lines(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            good = dict(name="other", plan=send_plan())
            with pytest.raises(ValueError):
                await client.receive("routines.set", routines=[good, dict(good, name=" OTHER ")])
            bad = dict(name="bad", plan=send_plan())
            bad["plan"]["steps"][0]["line"] = "press #3"
            assert errors(envelope("routines.set", {"routines": [bad]}))
            with pytest.raises(ValueError):
                await client.session.receive(json.dumps(envelope("routines.set", {"routines": [bad]})))
            assert list(client.session.routines) == ["weekly report"]
            assert not client.commands

    asyncio.run(run())


def test_spoken_request_resolves_a_new_name_and_empty_registration_removes_it(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register(name="old name")
            await client.register()
            assert list(client.session.routines) == ["weekly report"]
            await client.session.listen(b"\x00\x30" * 24000)
            await client.session.job
            assert client.lines == ['type #1 "Jev"', "press #2"]
            await client.receive("routines.set", routines=[])
            assert not client.session.routines

    asyncio.run(run())


def test_stale_refusal_uses_the_new_frame_and_replans_instead_of_skipping(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            planner = FakeProvider(script=['done "checked the current screen"'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            await client.register()
            client.reply = {"ok": False, "error": "stale_target"}
            client.after = lambda app: app.frame(dict(BUTTON, n=5, title="Replacement"))
            done = await client.ask()
            assert done["state"] == "done" and len(planner.calls) == 1
            assert client.lines == ['type #1 "Jev"', 'done "checked the current screen"']
            prompt = planner.calls[0]["messages"][1].content
            assert "0 of 2 actions already completed" in prompt and "Replacement" in prompt

    asyncio.run(run())


def test_privacy_stop_does_not_dispatch_or_replan(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            from types import SimpleNamespace

            await client.register()
            client.session.frame_guard = SimpleNamespace(tripped=True)
            assert (await client.ask())["state"] == "stopped"
            assert not client.commands

    asyncio.run(run())


def test_blocked_or_sensitive_tasks_do_not_offer_save(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            planner = FakeProvider(script=['press #3\ndone "sent"', 'type #1 "Jev"\ndone "entered"'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            client.approve = False
            failed = await client.ask("Send this")
            assert failed["state"] == "stopped" and "routine" not in failed
            await client.receive("task.finish", task_id=failed["task_id"])
            assert "routine" not in client.data("task.updated")[-1]
            client.approve = True
            client.frame(dict(FIELD, placeholder="Password"))
            done = await client.ask("search for Jev")
            assert done["state"] == "done" and "routine" not in done

    asyncio.run(run())


def test_explicit_run_never_plans_a_deleted_name_or_a_history_title(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            with pytest.raises(ValueError, match="unknown routine"):
                await client.ask(routine_only=True)
            await client.register()
            with pytest.raises(ValueError, match="unknown routine"):
                await client.ask("run weekly report.", routine_only=True)
            with pytest.raises(ValueError, match="unknown routine"):
                await client.ask(routine_only=True, replay=True)
            assert (await client.ask(routine_only=True))["state"] == "done"
            assert client.lines == ['type #1 "Jev"', "press #2"]

    asyncio.run(run())


def test_private_app_fixture_search_and_result_after_a_clean_approved_run(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register()
            result = []
            client.frame(FIELD, dict(BUTTON, x=30))

            def fixture(app):
                # An in-memory stand-in for FixtureApp's search field and button.
                query = json.loads(app.lines[0].split(" ", 2)[2])
                app.frame(dict(BUTTON, n=7, x=30), dict(FIELD, value=query))

                def submit(app):
                    assert app.lines[-1] == "press #7"
                    result.append(f"Results for {query}")
                    app.results(dict(FIELD, value=query), dict(BUTTON, n=7, x=30))

                return submit

            client.after = fixture
            done = await client.ask()
            assert done["state"] == "done" and result == ["Results for Jev"]
            assert len(client.data("computer.safety.finished")) == 2
            assert not any(e["type"] == "turn" for e in read_run(client.session.telemetry.path))

    asyncio.run(run())


def test_coordinate_gestures_record_the_element_without_repeating_pixels(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            planner = FakeProvider(script=['click 95 13\nrightclick 95 14\ndone "finished"'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            done = await client.ask("Inspect the search menu")
            assert done["routine"]["steps"] == [
                dict(action="press", role="AXButton", label="Search"),
                dict(action="plan", role="AXButton", label="Search"),
            ]

    asyncio.run(run())


def test_a_covered_control_is_not_learned_as_a_replayable_press(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            client.frame(BUTTON, dict(BUTTON, n=9, title="Other", x=94, w=8))
            planner = FakeProvider(script=['click 95 13\ndone "finished"'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            done = await client.ask("Inspect the search menu")
            assert client.lines[0] == "click 95 13"
            assert done["routine"]["steps"] == [dict(action="plan")]

    asyncio.run(run())


HELD = "frame held: focused password field has no bounds"


def test_replay_resolves_its_first_step_on_a_frame_from_after_the_hold(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            state = dict(held=[], frontmost_app=None, pointer={"x": 1, "y": 1})
            await client.receive("client.state", frames_held=HELD, frames_held_since=1.0, **state)
            await client.receive("input.text.append", text="run weekly report")
            await asyncio.sleep(0.3)
            assert client.commands == []  # not resolved on the frame from before the hold
            await client.receive("client.state", **state)
            client.frame(dict(FIELD, n=9), dict(BUTTON, n=7))
            client.after = lambda c: c.frame(dict(BUTTON, n=8))
            await asyncio.wait_for(client.session.job, timeout=4)
            assert client.lines == ['type #9 "Jev"', "press #8"]

    asyncio.run(run())


@pytest.mark.parametrize("path", ["field", "search", "reviewed"])
@pytest.mark.parametrize("receipt", ["ax-insert", "ax-value", "keys", "missing", "ax_focus_failed", "input_unverified"])
def test_reviewed_empty_field_needs_local_readback_before_success_or_submit(tmp_path, monkeypatch, path, receipt):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            client.session.capabilities.add("ax.empty")
            if receipt in ("ax_focus_failed", "input_unverified"):
                client.reply = dict(ok=False, error=receipt)
            else:
                via = {"missing": "ax-insert", "keys": "pid-events"}.get(receipt, receipt)
                client.reply = dict(ok=True, observed=dict(via=via, field="" if receipt == "missing" else "matched"))
            # A fresh screenshot alone is insufficient, even when the field happens to match.
            client.after = lambda sim: sim.typed(dict(FIELD, value="Jev"), BUTTON)
            if path == "reviewed":
                await client.register()
                result = await client.ask(routine_only=True)
            else:
                suffix = ", then press the Search button" if path == "search" else ""
                result = await client.ask('Type "Jev" into the search field' + suffix)
            ok = receipt in ("ax-insert", "ax-value")
            assert (result["state"] == "done") == ok
            assert client.lines == ['type #1 "Jev"'] + (["press #2"] if ok and path != "field" else [])
            cmd = client.commands[0]
            assert cmd["ax_only"] is True and cmd["element"] == dict(table="table1", n=1, empty=True)
            assert all("empty" not in c["element"] for c in client.commands[1:])

    asyncio.run(run())


@pytest.mark.parametrize("value,success", [("Jev", True), ("Jevon", False), ("", False)])
def test_reviewed_plan_is_consumed_once_and_rechecks_field(tmp_path, monkeypatch, value, success):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register()
            client.after = lambda sim: sim.typed(dict(FIELD, value=value), BUTTON)
            result = await client.ask(routine_only=True)
            assert (result["state"] == "done") == success
            assert result["origin"] == "model" and "routine" not in result
            assert client.lines == ['type #1 "Jev"'] + (["press #2"] if success else [])
            assert not client.session.routines and not client.session.history
            with pytest.raises(ValueError, match="unknown routine"):
                await client.receive("input.text.append", text="run weekly report", routine_only=True)

    asyncio.run(run())


@pytest.mark.parametrize("first", [dict(FIELD, value="old"), dict(FIELD, layer="sheet"), dict(FIELD, enabled=False)])
def test_reviewed_plan_never_uses_planner_on_changed_controls(tmp_path, monkeypatch, first):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            client.frame(first, BUTTON)
            result = await client.ask(routine_only=True)
            assert result["state"] == "stopped" and not client.lines and not client.session.routines

    asyncio.run(run())


@pytest.mark.parametrize("term,label", [("Peach", "Search"), ("食谱", "搜索")])
def test_reviewed_search_uses_only_this_runs_term_and_current_controls(tmp_path, monkeypatch, term, label):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            plan = search().candidate("done").payload()
            plan["request"] = "search for " + term if label == "Search" else "搜索" + term
            plan["steps"][0]["word"] = 3 if label == "Search" else 2
            for step in plan["steps"]:
                step["label"] = label
            field, button = dict(FIELD, placeholder=label), dict(BUTTON, title=label)
            await client.register(plan)
            client.frame(field, button)
            client.after = lambda sim: sim.typed(dict(field, value=term, n=4), dict(button, n=5))
            result = await client.ask(routine_only=True)
            assert result["state"] == "done" and result["origin"] == "model"
            assert client.lines == [f'type #1 "{term}"', "press #5"]
            assert not client.session.routines and not client.session.history

    asyncio.run(run())


@pytest.mark.parametrize(
    "elements",
    [
        [FIELD],
        [FIELD, BUTTON, dict(FIELD, role="AXSearchField", n=9)],
        [FIELD, BUTTON, dict(BUTTON, n=8)],
        [FIELD, dict(BUTTON, title="Find")],
        [FIELD, dict(BUTTON, help="Send money")],
        [FIELD, dict(BUTTON, x=105)],
    ],
)
def test_reviewed_search_checks_both_controls_before_typing(tmp_path, monkeypatch, elements):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            await client.register()
            client.frame(*elements)
            assert (await client.ask(routine_only=True))["state"] == "stopped"
            assert not client.lines and not client.session.routines

    asyncio.run(run())


def test_recovering_after_a_failed_action_is_not_a_clean_example(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as client:
            client.reply = {"ok": False, "error": "stale_target"}
            client.after = lambda sim: sim.frame(dict(FIELD, n=7), dict(BUTTON, n=8))
            planner = FakeProvider(script=["press #2", 'type #7 "Maple"\npress #8\ndone "found"'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            done = await client.ask("search for Maple")
            assert done["state"] == "done" and len(planner.calls) >= 2, (done, client.lines)
            assert client.lines[0] == "press #2" and 'type #7 "Maple"' in client.lines and "press #8" in client.lines
            assert "routine" not in done

    asyncio.run(run())
