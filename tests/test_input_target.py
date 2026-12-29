"""The Mac may change input recipients during a planner turn or a confirmation."""

import asyncio

import pytest

from letitcook.providers.fake import FakeProvider
from letitcook.server.session import HEADER
from test_protocol_spec import jpeg
from test_routines import App


async def setup(tmp_path, mode="drive", *, bound=False):
    app = App(tmp_path)
    s = app.session
    s.cfg.drive_allowed = True
    s.cfg.app_response_timeout_s = 0.001
    await s.create(dict(mode=mode, modes=[mode], drive_consent=mode == "drive", target_app="One" if bound else None))

    async def state(name="One", **fields):
        await app.receive("client.state", frontmost_app=name, pointer=dict(x=3, y=8), held=[], **fields)

    await state(front_revision=4, keys_front=True)
    if bound:
        app.frame()
    else:  # A full display has no private app's numbered controls.
        s.media(HEADER.pack(1, 1, 1) + jpeg())
    return app, state


def planned(app, lines):
    s = app.session
    s.planning = s.brain(provider="openrouter:test/fixture", planning=True, model=FakeProvider(script=lines))
    return s.planning


@pytest.mark.parametrize(
    "line",
    [
        'type "apple"',
        "press return",
        "hold shift",
        "click 34 22",
        "double 19 35",
        "drag 12 34 56 78",
        "scroll 30 20 0 3",
        "move 25 20",
    ],
)
@pytest.mark.parametrize("change", ["switch", "back", "revision", "recipient", "heartbeat", "private"])
def test_input_stays_with_the_reviewed_app(tmp_path, line, change):
    async def run():
        background = change in ("recipient", "private")
        app, state = await setup(tmp_path, "background" if background else "drive", bound=change == "private")
        s = app.session
        b = planned(app, line + '\ndone "ok"\n')
        b.gate.typed_line = "prior"
        b.cfg.verify_done = False
        label = s.label

        async def before_post(value):
            await label(value)
            if value != "Working":
                return
            if change in ("switch", "back", "private"):
                await state("Two")
            if change != "switch":
                await state(front_revision=5 if change == "revision" else 4, keys_front=change != "recipient")

        s.label = before_post
        try:
            result = await b.run("Edit the outline")
            if change in ("heartbeat", "private"):
                assert app.lines[0] == line
                assert app.commands[0].get("front_revision") == (None if change == "private" else 4)
            else:
                assert not app.lines and not s.acted and not b.gate.held and b.gate.typed_line == "prior"
                assert result.status == "stopped" and "Target changed" in result.summary
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("line", ['type "private"', "click 32 34", "scroll 64 32 0 -2"])
def test_stale_input_receipt_does_not_replan_into_another_app(tmp_path, line):
    async def run():
        app, _ = await setup(tmp_path)
        b = planned(app, [line + "\n", line + '\ndone "ok"\n'])
        app.reply = dict(ok=False, error="stale_target", observed=dict(via="none"))
        app.after = lambda client: client.frame(color="blue")
        try:
            result = await asyncio.wait_for(b.run("Edit the outline"), 1)
            assert result.status == "stopped" and "Target changed" in result.summary
            assert app.lines == [line] and len(b.provider.calls) == 1
            assert not b.gate.typed_line and not b.last_input
        finally:
            await app.session.close()

    asyncio.run(run())


@pytest.mark.parametrize("entry", ["plan", "live", "insert", "act"])
@pytest.mark.parametrize("changed", [True, False])
def test_key_batches_bind_before_waiting_for_capture(tmp_path, entry, changed):
    async def run():
        app, state = await setup(tmp_path, "background")
        s = app.session
        fresh = s.fresh

        async def wait(**options):
            if changed:
                await state("Other", front_revision=5, keys_front=True)
            return await fresh(**options)

        s.fresh = wait
        lines = ['type "sample"']
        try:
            if entry == "plan":
                b = planned(app, 'type "sample"\ndone "filled"\n')
                b.cfg.verify_done = False
                await s.plan(b, s._begin_task("Edit the outline", True))
                if not changed:
                    lines.append('done "filled"')
            elif entry == "insert":
                await (await s.insert_answer("sample"))
            elif entry == "live":
                await s.live_act(lines)
            else:
                await s.call("act", lines=lines)
            assert app.lines == ([] if changed else lines)
            if not changed:
                assert app.commands[0]["front_revision"] == 4
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["drive", "background"])
@pytest.mark.parametrize("scenario", ["verified", "different", "unverified", "back", "unchanged"])
def test_only_the_acknowledged_app_can_receive_keys_after_open(tmp_path, mode, scenario):
    async def run():
        app, state = await setup(tmp_path, mode)
        s = app.session
        request = s.request
        drive = mode == "drive"
        evidence = dict(via="workspace", open="app")
        if drive:
            evidence["opened_app"] = "Two"

        async def opened(key, kind, timeout, **kw):
            if kind == "computer.commands" and kw["cmds"][0]["line"].startswith("open"):
                if scenario == "back":
                    await state("Other", front_revision=6)
                target = "Two" if drive else "One"
                if scenario != "unchanged":
                    await state("Other" if scenario == "different" else target, front_revision=5, keys_front=drive)
                app.reply = dict(ok=True, observed={} if scenario == "unverified" else evidence)
            return await request(key, kind, timeout, **kw)

        s.request = opened
        lines = ['open "Two"', 'type "sample"']
        try:
            await s.live_act(lines)
            # Opening a background app can leave the routing flag unchanged.
            allowed = scenario == "verified" or scenario == "unchanged" and not drive
            assert app.lines == (lines if allowed else lines[:1])
            if scenario == "verified":
                assert app.commands[1].get("front_revision") == (5 if drive else None)
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("entry", ["live", "act"])
@pytest.mark.parametrize("change", ["switch", "back", "new-frame", "open", "unchanged"])
def test_even_a_new_batch_cannot_click_a_previous_recipients_frame(tmp_path, entry, change):
    async def run():
        app, state = await setup(tmp_path)
        s = app.session
        click = "click 30 20"
        lines = [click]
        if change == "open":
            request = s.request

            async def switched(key, kind, timeout, **kw):
                if kind == "computer.commands" and kw["cmds"][0]["line"].startswith("open"):
                    await state("Two", front_revision=5, keys_front=True)
                    app.reply = dict(ok=True, observed=dict(via="workspace", open="app", opened_app="Two"))
                return await request(key, kind, timeout, **kw)

            s.request = switched
            lines.insert(0, 'open "Two"')
        elif change != "unchanged":
            await state("Two", front_revision=5, keys_front=True)
            if change == "back":
                await state(front_revision=6, keys_front=True)
            if change == "new-frame":
                s.media(HEADER.pack(1, 2, 2) + jpeg())
        try:
            if entry == "live":
                await s.live_act(lines)
            else:
                await s.call("act", lines=lines)
            assert app.lines == (lines if change in ("new-frame", "unchanged") else lines[:-1])
        finally:
            await s.close()

    asyncio.run(run())


def test_a_new_recipient_cannot_keep_a_modifier_down(tmp_path):
    async def run():
        app, state = await setup(tmp_path)
        s = app.session
        request = s.request

        async def held(key, kind, timeout, **kw):
            if kind == "computer.commands" and kw["cmds"][0]["line"] == "hold shift":
                await state("Other", front_revision=5)
            return await request(key, kind, timeout, **kw)

        s.request = held
        try:
            await s.live_act(["hold shift", "release shift", 'type "hello"'])
            assert app.lines == ["hold shift", "release shift"]
            assert "front_revision" not in app.commands[1] and not s.held
        finally:
            await s.close()

    asyncio.run(run())
