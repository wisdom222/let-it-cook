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
        await app.receive(
            "client.state", frontmost_app=name, pointer=dict(x=3, y=8), held=fields.pop("held", []), **fields
        )

    await state(front_revision=4, keys_front=True)
    if bound:
        app.frame()
    else:  # A full display has no private app's numbered controls.
        s.media(HEADER.pack(1, 1, 1) + jpeg())
    return app, state


@pytest.mark.parametrize("mode", ["background", "drive"])
@pytest.mark.parametrize(
    "scenario,attempts,outcome",
    [
        ("steps", 1, "completed"),
        ("json", 1, "completed"),
        ("json_clean_only", 1, "unverified"),
        ("json_wrong", 1, "unverified"),
        ("json_omitted", 0, "unverified"),
        ("single", 1, "completed"),
        ("save_without_done", 1, "completed"),
        ("single_reject", 1, "unverified"),
        ("early_low", 1, "unverified"),
        ("no_check", 1, "unverified"),
        ("duplicate", 1, "unverified"),
        ("held", 0, "stopped"),
        ("right_cmd", 1, "completed"),
        ("reordered", 1, "completed"),
        ("extra", 0, "stopped"),
        ("save_as", 0, "stopped"),
        ("omitted", 0, "unverified"),
        ("select", 0, "stopped"),
        ("noop", 0, "unverified"),
        ("simulated", 0, "unverified"),
        ("no_route", 0, "unverified"),
        ("wrong_route", 0, "unverified"),
        ("withdrawn", 1, "unverified"),
        ("uncertain", 1, "unverified"),
        ("wrong", 1, "unverified"),
        ("events", 1, "unverified"),
        ("changed", 1, "unverified"),
        ("rejected", 1, "unverified"),
        ("refused", 1, "stopped"),
        ("different", 0, "unverified"),
        ("denied", 0, "stopped"),
    ],
)
def test_requested_final_document_save_needs_native_evidence(tmp_path, monkeypatch, mode, scenario, attempts, outcome):
    from letitcook.decide.fake import FakeDecider
    from letitcook.telemetry import read_run

    async def run():
        app, state = await setup(tmp_path, mode)
        s = app.session
        s.owner = True
        s.cfg.provider = "ollama:fixture"
        await state("TextEdit", front_revision=5, keys_front=True, save_menu=True)
        json_task = scenario.startswith("json")
        if json_task:
            s.capabilities.add("save.json")
        edit = "press cmd+a" if scenario == "select" else 'type "Title"'
        if json_task:
            edit = 'type "true"'
        save = "press cmd+s"
        chord = {
            "right_cmd": "press rightcmd+s",
            "reordered": "press s+cmd",
            "extra": "press cmd+s+x",
            "save_as": "press cmd+shift+s",
        }.get(scenario, save)
        done = 'done "Updated and saved"'
        if scenario in ("single", "single_reject"):
            lines = [f"{edit}\n{save}\n{done}\n"]
        elif scenario in ("save_without_done", "early_low"):
            lines = [f"{edit}\n{save}\n", done + "\n"]
        elif scenario == "duplicate":
            lines = [f"{edit}\n{save}\n{edit}\n{save}\n{done}\n"]
        elif scenario in ("omitted", "json_omitted"):
            lines = [f"{edit}\n{done}\n"]
        else:
            lines = [edit + "\n", f"{chord}\n{done}\n"]
        planner = FakeProvider(script=lines)
        score = {"rejected": 0, "single_reject": 0, "early_low": 0.65}.get(scenario, 1)
        checker = FakeDecider({"step_done": score, "risk": 0})
        original = checker.decide

        async def judge(questions, **kw):
            if any(q.name == "step_done" for q in questions):
                if scenario == "withdrawn":
                    await state("TextEdit", front_revision=5, keys_front=True)
                if scenario == "no_check":
                    return []
            return await original(questions, **kw)

        checker.decide = judge
        monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
        monkeypatch.setattr("letitcook.server.session.get_decider", lambda *_: checker)
        s.cfg.max_turns = 2
        request = s.request

        async def respond(key, kind, timeout, **kw):
            if kind == "computer.commands":
                (command,) = kw["cmds"]
                line = command["line"]
                if line in (edit, save):
                    seq = s.ring.seq + 1
                    s.media(HEADER.pack(1, float(seq), seq) + jpeg(color="blue" if line == edit else "green"))
                    if line == edit:
                        delivery = "hid-events" if mode == "drive" else "ax-insert"
                        route = {"noop": "noop", "simulated": "dry-run", "wrong_route": "ax-press"}.get(
                            scenario, delivery
                        )
                        app.reply = dict(ok=True, observed={} if scenario == "no_route" else {"via": route})
                    if line == edit and scenario == "held":
                        await state("TextEdit", front_revision=5, keys_front=True, save_menu=True, held=["shift"])
                    if line == edit and scenario == "different":
                        await state("TextEdit", front_revision=6, keys_front=True, save_menu=True)
                    if line == save:
                        result = {"via": "ax-press", "save": "clean"}
                        if scenario == "json":
                            result["json"] = "matched"
                        if scenario == "json_wrong":
                            result["json"] = True
                        if scenario == "uncertain":
                            result.pop("save")
                        if scenario == "wrong":
                            result["save"] = "changed"
                        if scenario == "events":
                            result["via"] = "pid-events"
                        if scenario == "changed":
                            await state("TextEdit", front_revision=6, keys_front=True, save_menu=True)
                        app.reply = (
                            dict(ok=False, error="no_save_menu")
                            if scenario == "refused"
                            else dict(ok=True, observed=result)
                        )
            return await request(key, kind, timeout, **kw)

        s.request = respond
        if scenario == "denied":
            from letitcook.safety.gate import SafetyGate, Verdict

            async def review(self, cmd, *args, **kwargs):
                return Verdict("confirm" if cmd.raw == save else "allow")

            monkeypatch.setattr(SafetyGate, "assess", review)
            app.approve = False
        try:
            task = "输入标题，然后保存当前文档" if mode == "drive" else "Type Title and save this document"
            if json_task:
                task = (
                    "把 设置.json 中的 Debug 改为 true 并保存"
                    if mode == "drive"
                    else "Set Debug to true in 设置.json and save"
                )
            result = await app.ask(task)
            expected = {"file": "设置.json", "key": "Debug", "value": "true"} if json_task else None
            for c in app.commands:
                assert c.get("json_edit") == (expected if c["line"] in (edit, save) else None), c
            actual = [c for c in app.commands if c["line"] == save]
            assert app.lines.count(edit) == 1, (app.lines, result)
            assert chord == save or chord not in app.lines
            assert len(actual) == attempts, (app.lines, result)
            if actual:
                assert actual[0].get("save_menu") is True and actual[0]["front_revision"] == 5
            assert all("save_menu" not in c for c in app.commands if c["line"] != save)
            assert result["outcome"] == outcome, (app.lines, result)
            if scenario in ("save_without_done", "early_low", "single", "single_reject"):
                assert len(planner.calls) == 1
                assert sum("step_done" in q["questions"] for q in checker.calls) == 1
            if scenario == "denied":
                assert len(app.data("confirm.request")) == 1
            logged = [e["status"] for e in read_run(s.telemetry.path) if e["type"] == "run_done"]
            assert (logged == ["done"]) == (result["state"] == "done")
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "text",
    [
        "Type “Hello” then save the current file.",
        "Please change the date and save this document",
        "请把标题换成蓝天并保存当前文件。",
        "幫我修改標題，然後儲存這份文件",
        "Escribe Hola y guarda este documento",
    ],
)
def test_final_save_is_an_explicit_edit_followed_by_a_document_save(text):
    """Ordinary saves never request a JSON editor check."""
    from letitcook import instant

    assert instant.ends_with_save(text)
    assert instant.match(text, save_menu=True) is None


@pytest.mark.parametrize(
    "text",
    [
        "save this document",
        "Don't type anything and save this document",
        "Type this and save as a PDF",
        "Type X and do not save this file",
        "Type X and save this file as a copy",
        "Type X and save this page",
        "Type X and save this document?",
        "Type X and save this document and quit",
        'Type "edit the title and save this document"',
        "修改标题，不要保存当前文件",
        "改完另存为",
        "点击保存",
        "输入‘改一下并保存当前文档’",
        "编辑并保存草稿",
        "按下 Command-S",
        "type hello\nand save this document",
    ],
)
def test_other_requests_do_not_impose_a_document_save(text):
    from letitcook import instant

    assert not instant.ends_with_save(text)


@pytest.mark.parametrize(
    "text",
    [
        'Please change "Debug.mode" to FALSE in Local.json and save it.',
        "Set `Debug.mode` to false in Local.json and save",
        "請將 Local.json 中的 Debug.mode 設為 false 並儲存",
        "请把Local.json里的Debug.mode改为false并保存。",
    ],
)
def test_exact_json_edit_preserves_names(text):
    from letitcook.instant import json_edit

    assert json_edit(text) == {"file": "Local.json", "key": "Debug.mode", "value": "false"}
    assert json_edit("Set attempts to -8 in retry.json and save")["value"] == "-8"


@pytest.mark.parametrize(
    "text",
    [
        "Don't set x to true in a.json and save",
        "Set x to true in ../a.json and save",
        'Set x to "true" in a.json and save',
        "Set x to 01 in a.json and save",
        "Set x to 1.0 in a.json and save",
        "Set x to true in a.json and save as b.json",
        "Set x to true in a.json and save then quit",
        "Set x to true in a.json and save?",
        "请把设置.json中的debug改为true但不要保存",
        "把设置.json中的debug改为true并另存为副本",
    ],
)
def test_json_edit_does_not_infer_a_path_type_or_save(text):
    from letitcook.instant import json_edit

    assert json_edit(text) is None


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
