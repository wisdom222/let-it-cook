"""Typed Mac checklists. All examples are local and use invented content."""

import asyncio
import json

import pytest

from letitcook.providers.fake import FakeProvider
from letitcook.tasks.checklist import pending
from test_routines import app


@pytest.mark.parametrize(
    "text, wanted",
    [
        ("任务清单：\r\n一、打开日历\r\n\r\n（２）核对“第３季度”", ["打开日历", "核对“第３季度”"]),
        ("任務列表：\n１．查詢「會議」\n2）打開日曆", ["查詢「會議」", "打開日曆"]),
        ("タスク一覧：\n（１）メモを開く\n二、予定を探す", ["メモを開く", "予定を探す"]),
        ("Tasks:\n- Open Notes\n- Find ‘Budget’", ["Open Notes", "Find ‘Budget’"]),
        ("- [x] finished\n- [ ] keep this\n- [X] also done", ["keep this"]),
        ("Checklist:\n1. [x] skipped\n2. [ ] next", ["next"]),
        ("- [ ] Open Notes", ["Open Notes"]),
        ("- [x] Done", []),
        ("- [X] Open Notes\n- [x] Done", []),
        ("☑ done\n☐ keep this", ["keep this"]),
        ("- [✓] done\n- [ ] keep this", ["keep this"]),
        ("☑️ done\n☐️ keep this", ["keep this"]),
        ("任务清单：\n１．　打开邮件\n二、　查看天气", ["打开邮件", "查看天气"]),
        (
            "Tasks:\n1. Open Mike's notes\n2. Compare 'Bob' and 'Alex'",
            ["Open Mike's notes", "Compare 'Bob' and 'Alex'"],
        ),
        ("[x] done\n[ ] keep this", ["keep this"]),
    ],
)
def test_only_open_items_are_kept_in_order(text, wanted):
    assert pending(text) == wanted


@pytest.mark.parametrize(
    "text",
    [
        "打开日历",
        "1、打开日历\n2、查看邮箱",
        "Write a note:\n- milk\n- eggs",
        "Create a note with:\n- [x] milk\n- [ ] eggs",
        "Tasks:\n1. Compare drafts\n- Send a reply",
        "Tasks:\n- Compare drafts\n2. Send a reply",
        "Tasks:\n- Compare drafts\n- Once approved, send it",
        "Tasks:\n- Compare drafts\n- When approved, send it",
        "Tasks:\n- Paste the next two lines\n- Send the note\n- Open Mail",
        "Tasks:\n- Type 'Hello\n- Send the note'",
        "任务清单：\n1、查看价格\n2、审批通过后付款",
        "任务清单：\n1、查看价格\n2、价格合适的话就付款",
        "任务清单：\n1、查看价格\n2、等我确认再付款",
        "任务清单：\n1、查看价格\n2、请在批准之后提交",
        "任务清单：\n1、查看价格\n2、审核通过才购买",
        "任务清单：\n1、写下两行：\n2、发送邮件",
        "任务清单：\n1、核对价格\n2、审批后，发送邮件",
        "任務列表：\n1、核對內容\n2、只有批准後才能發送",
        "タスクリスト：\n1、確認する\n2、承認されたら送る",
        "任务清单：\n1、查看日历\n3、查看邮箱",
        "任务清单：\n1、查看日历\n一、查看邮箱",
        "任务清单：\n1、查找《黄河\n2、发送邮件》",
        'Tasks:\n- Type "The shopping list\n- Send the order"',
        "Tasks:\n- Check weather\n- If sunny, go for a walk",
        "Tasks:\n1. Write a note\n   - Open Mail\n2. Check the time",
        "Tasks:\n1.0.5\n2.0.1",
        "Tasks:\n- Open Notes",
    ],
)
def test_preserve_single_requests_and_dependent_lines(text):
    assert pending(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "- [x] parent\n  - [ ] nested",
        "- [ ] parent\n  - [x] nested",
        "- [ ] keep\n- [x] done\n- [ ] if approved, send",
        "- [x] when approved:\n- [ ] send it",
        "- [ ] keep\n- [X]done",
        "- [x]done\n- [ ] keep",
        "- [x]\n- [ ] keep",
        "- missing box\n- [x] done",
        "- [x] done\n- missing box",
        "Tasks:\n- [x] done\n- missing box",
        "Tasks:\n1. [x] done\n3. [ ] skipped number",
        "任务清单：\n1、[x] 已办\n2、[ ] 如果通过再付款",
        "Tasks:\n   - [ ] first\n\t- [x] second",
        "Tasks:\n- [ ] keep\n- [ ] - [X] done",
        "- [ ] keep\n- [ ] [x] done",
        "- [x] done\n- [ ] when ready, send",
        "- [x] done\n- [ ] keep\nnot an item",
        "- [x] done\n- [ ] keep - [x] finished",
        "- [ ] do one thing [ ] and another",
        "任务清单：\n待办\n- [x] 已办\n- [ ] 整理",
    ],
)
def test_ambiguous_boxes_never_fall_through_to_the_planner(text):
    with pytest.raises(ValueError, match="unfinished"):
        pending(text)


def test_limit_never_clips_the_users_list():
    lines = [f"step {i}" for i in range(20)]
    text = "- [x] finished\n" + "\n".join("- [ ] " + item for item in lines)
    assert pending(text) == lines
    with pytest.raises(ValueError, match="20"):
        pending(text + "\n- [ ] one more")
    term = "é" * 2000
    assert pending("- [ ] " + term) == [term]
    with pytest.raises(ValueError, match="2000"):
        pending("- [ ] " + term + "!")


def test_a_mixed_list_runs_only_its_open_items_and_keeps_later_goals_out_of_the_prompt(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as mac:
            first, last = "Compare the maple and ash rows", "Look for birch leaves"
            models = []

            def planner(*_):
                models.append(FakeProvider(script='done "reviewed"\n'))
                return models[-1]

            monkeypatch.setattr("letitcook.server.session.get_provider", planner)
            await mac.ask(f"- [x] cedar\n- [ ] {first}\n- [ ] Open Notes\n- [X] pine\n- [ ] {last}")
            assert mac.lines == ['done "reviewed"', 'open "Notes"', 'done "reviewed"']
            tasks = await mac.session.call("tasks")
            assert [t["title"] for t in tasks] == [first, "Open Notes", last]
            assert all(t["origin"] == "user" and t["outcome"] == "completed" for t in tasks)
            assert len(models) == 2 and all(len(m.calls) == 1 for m in models)
            first_prompt, second_prompt = ("\n".join(m.content for m in p.calls[0]["messages"]) for p in models)
            assert first in first_prompt and last not in first_prompt and last in second_prompt
            assert all(term not in first_prompt + second_prompt + json.dumps(mac.events) for term in ("cedar", "pine"))
            updates = mac.data("computer.label.updated")
            assert {m.get("detail") for m in updates} >= {"Task 1 of 3", "Task 2 of 3", "Task 3 of 3"}
            assert updates[0]["label"] == updates[-1]["label"] == "Listening"
            assert updates[-1]["detail"] == "Dry-run · 3 of 3"
            assert all(m["label"] != "Listening" for m in updates[1:-1])
            assert not mac.session.turn_busy()

    asyncio.run(run())


@pytest.mark.parametrize(
    "text,code",
    [
        ("- [X] completed\n- [x] completed", None),
        ("- [x] completed\n  - [ ] nested", "checklist"),
        ("- [x] done\n- [ ] If accepted, submit", "checklist"),
        ("Tasks:\n- [ ] open Notes\n- [ ] /search a topic", "checklist"),
        ("Tasks:\n- Stop\n- Open Notes", "checklist"),
        ("Tasks:\n- Open Notes\n- Press tab\n- 停止", "checklist"),
    ],
)
def test_lists_that_need_editing_end_before_a_task_exists(tmp_path, monkeypatch, text, code):
    async def run():
        async with app(tmp_path, monkeypatch) as mac:
            await mac.receive("input.text.append", text=text)
            assert not mac.session.job and not mac.session.tasks.list()
            if code:
                assert mac.data("error")[-1]["code"] == code
            else:
                assert not mac.data("error")
                assert mac.data("computer.label.updated")[-1] == {"label": "Listening", "detail": "All items checked"}
            assert "completed" not in json.dumps(mac.events)

    asyncio.run(run())


@pytest.mark.parametrize("command", ["Stop now!", "请立即停止", "取消当前任务。", "arrête", "توقف", "止めて"])
def test_typed_stop_interrupts_the_active_review_without_starting_a_new_task(tmp_path, monkeypatch, command):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as mac:
            mac.approve = None
            await mac.receive("input.text.append", text="Tasks:\n- Press delete\n- Open Notes")
            await asyncio.wait_for(mac.blocked.wait(), 2)
            for data in [
                {"text": "stop the timer"},
                {"text": "不要停止"},
                {"text": "Stop", "replay": True},
                {"text": '"stop"'},
                {"text": "stop (music)"},
                {"text": "“停止”"},
            ]:
                with pytest.raises(ValueError, match="busy"):
                    await mac.receive("input.text.append", **data)
                assert mac.session.turn_busy()
            await mac.receive("input.text.append", text=command)
            assert not mac.session.turn_busy() and not mac.session.pending
            assert not mac.lines and mac.data("computer.label.updated")[-1]["label"] == "Paused"
            (task,) = await mac.session.call("tasks")
            assert task["title"] == "Press delete" and task["outcome"] == "stopped"

    asyncio.run(run())


def test_typed_stop_cancels_an_unfinished_transcription(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as mac:
            s = mac.session
            recording = s.transcription = asyncio.create_task(asyncio.sleep(60))
            await mac.receive("input.text.append", text="请停一下")
            assert recording.cancelled() and s.job is None and not s.tasks.list()
            assert mac.data("computer.label.updated")[-1]["label"] == "Paused"

    asyncio.run(run())


@pytest.mark.parametrize("ending", ["asked", "failed", "stop", "refused", "pause"])
def test_a_question_failure_or_stop_never_runs_the_tail(tmp_path, monkeypatch, ending):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as mac:
            model = FakeProvider(script='say "Which row?"\n')
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: model)
            first = "Compare two rows" if ending == "asked" else "Press delete"
            mac.approve = None if ending in ("stop", "pause") else ending != "refused"
            if ending == "failed":
                mac.reply = dict(ok=False, error="stale_target")
            await mac.receive("input.text.append", text=f"Tasks:\n- {first}\n- Open Notes")
            s = mac.session
            if ending in ("stop", "pause"):
                await asyncio.wait_for(mac.blocked.wait(), 2)
                with pytest.raises(ValueError, match="busy"):
                    await s.start("Open Calendar", user=True)
                if ending == "pause":
                    await mac.receive("client.state", frames_held="paused", held=[], pointer=dict(x=2, y=2))
                    with pytest.raises(asyncio.CancelledError):
                        await asyncio.wait_for(s.job, 1)
                else:
                    await s.stop()
            else:
                await asyncio.wait_for(s.job, 3)
            assert not s.turn_busy() and not s.pending
            (task,) = await s.call("tasks")
            assert task["title"] == first and task["outcome"] == ("needs_input" if ending == "asked" else "stopped")
            assert not any(line.startswith("open") for line in mac.lines)

    asyncio.run(run())


@pytest.mark.parametrize("approve", [True, False])
def test_another_send_in_a_later_item_needs_its_own_review(tmp_path, monkeypatch, approve):
    from test_send_guard import CHAT, SEND

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as mac:
            s = mac.session
            s.target_app = "Messages"
            s.confirmations = False
            mac.approve = approve
            mac.frame(CHAT, SEND)
            monkeypatch.setattr(
                "letitcook.server.session.get_provider", lambda *_: FakeProvider(script='press #3\ndone "sent"\n')
            )

            def changed(client):
                if client.lines[-1] == "press #3":
                    client.reply = {"ok": True, "observed": {"via": "ax-press"}}
                    client.frame(CHAT, SEND, color="blue" if len(client.lines) == 1 else "red")
                return changed

            mac.after = changed
            await mac.ask("Tasks:\n- Press Send\n- Press Send\n- Open Notes")
            (question,) = mac.data("confirm.request")
            assert "again" in question["summary"].lower()
            sent = ["press #3", 'done "sent"']
            assert mac.lines == (sent + sent + ['open "Notes"'] if approve else sent)
            assert question["cmd_id"] != mac.commands[0]["cmd_id"]
            assert not s.turn_busy() and not s.pending and not s.checklist

    asyncio.run(run())


@pytest.mark.parametrize("case", ["asked", "failed", "registered"])
def test_pending_items_cannot_be_authorized_by_history_or_new_routines(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch) as mac:
            s = mac.session
            if case == "asked":
                model = FakeProvider(script='say "Which row?"\n')
                monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: model)
            if case == "failed":
                mac.reply = dict(ok=False, error="stale_target")
            publish = s.publish_tasks

            async def change(completed=None, candidate=None):
                await publish(completed, candidate)
                if completed and len(s.tasks.list()) == 1:
                    if case == "registered":
                        await mac.register()
                    else:
                        await mac.receive("task.finish", task_id=completed)

            s.publish_tasks = change
            first = "Compare two rows" if case == "asked" else "Open Calendar"
            last = "run weekly report" if case == "registered" else "Open Notes"
            await mac.ask(f"Tasks:\n- {first}\n- {last}")
            assert [t.title for t in s.tasks.list()] == [first]
            assert not s.turn_busy() and not s.pending

    asyncio.run(run())


def test_lists_cannot_overlap_a_live_handshake(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as mac:
            s = mac.session
            s._opening = asyncio.current_task()
            try:
                await mac.receive("input.text.append", text="Tasks:\n- Open Notes\n- Press tab")
                assert not s.job and mac.data("error")[-1]["code"] == "checklist"
            finally:
                s._opening = None
            mac.reply = None
            await mac.receive("input.text.append", text="Tasks:\n- Open Notes\n- Press tab")
            await asyncio.wait_for(mac.blocked.wait(), 1)
            await mac.receive("live.start")
            assert not mac.data("live.state")[-1]["on"] and not s.live and not s._opening
            await s.stop()
            assert not s.turn_busy() and len(mac.lines) == 1

    asyncio.run(run())


@pytest.mark.parametrize("picture", ["fresh", "none", "early", "missing", "paused", "held"])
def test_between_two_direct_tasks_wait_for_a_post_input_mac_view(tmp_path, monkeypatch, picture):
    from test_routines import FIELD, BUTTON

    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as mac:
            s = mac.session
            s.ring.timed = True
            s.confirmations = False
            search = dict(BUTTON, title="搜索")
            mac.frame(FIELD, search)
            mac.reply = {"ok": True, "observed": {"via": "ax-press"}}

            def change():
                if picture == "none":
                    return
                mac.frame(FIELD, dict(search, n=4), color="blue")
                if picture == "early":
                    s.ring.newest().meta["captured"] = 0.1
                if picture == "missing":
                    del s.ring.newest().meta["captured"]
                if picture == "paused":
                    s.note_frames_held("paused")
                if picture == "held":
                    s.state["held"] = ["shift"]
                mac.reply = {"ok": True, "observed": {"via": "ax-press"}}

            def after(client):
                asyncio.get_running_loop().call_soon(change)

            mac.after = after
            await mac.receive("input.text.append", text="任务清单：\n一、点击搜索按钮\n二、点击搜索按钮")
            if picture == "paused":
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(s.job, 2)
            else:
                await asyncio.wait_for(s.job, 2)
            assert mac.lines == (["press #2", "press #4"] if picture == "fresh" else ["press #2"])
            assert len(await s.call("tasks")) == len(mac.lines)
            assert not s.turn_busy() and not s.checklist and not s.pending and not s.ring._waiters

    asyncio.run(run())


@pytest.mark.parametrize("origin", ["replay", "spoken", "delegate"])
def test_other_inputs_cannot_create_a_list_of_fresh_user_commands(tmp_path, monkeypatch, origin):
    text = "Tasks:\n- Open Notes\n- Open Calendar"

    async def run():
        async with app(tmp_path, monkeypatch) as mac:
            model = FakeProvider(script='done "ok"\n')
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: model)
            if origin == "replay":
                await mac.ask(text, replay=True)
            else:
                await mac.session.start(
                    text, user=origin == "spoken", spoken_id="speech" if origin == "spoken" else None
                )
                await mac.session.job
            (task,) = await mac.session.call("tasks")
            assert task["title"] == text and (task["origin"] == "user") == (origin == "spoken")
            assert mac.lines == ['done "ok"']

    asyncio.run(run())


@pytest.mark.parametrize("case", ["verified", "missing", "other", "round trip", "taken over", "no receipt"])
def test_drive_adopts_only_one_verified_activation_between_items(tmp_path, case):
    from test_input_target import setup

    async def run():
        mac, state = await setup(tmp_path)
        s = mac.session
        s.confirmations = False
        s.cfg.app_response_timeout_s = 0.15
        proof = {"via": "workspace", "open": "app"}
        if case != "missing":
            proof["opened_app"] = "Notes"
        mac.reply = {"ok": True, "observed": proof if case != "no receipt" else {}}
        send = mac.send

        async def deliver(raw):
            if json.loads(raw)["type"] == "computer.commands" and not mac.commands:
                await state("Mail" if case == "other" else "Notes", front_revision=5, keys_front=True)
                if case == "round trip":
                    await state("Mail", front_revision=6, keys_front=True)
                    await state("Notes", front_revision=7, keys_front=True)
                mac.frame(color="blue")
                await send(raw)
                if case == "taken over":
                    await state("Mail", front_revision=6, keys_front=True)
                return
            await send(raw)

        mac.send = deliver
        try:
            await mac.ask("Tasks:\n- Open Notes\n- Press tab")
            assert mac.lines == ['open "Notes"'] + (["press tab"] if case == "verified" else [])
            if case == "verified":
                assert mac.commands[-1]["front_revision"] == 5
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("clock", [None, 0.4, 1.0])
def test_a_late_picture_during_review_must_still_follow_the_previous_item(tmp_path, monkeypatch, clock):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as mac:
            s = mac.session
            s.ring.timed = True
            mac.after = lambda c: c.frame(color="blue")
            send = mac.send

            async def review(raw):
                if json.loads(raw)["type"] == "confirm.request" and mac.commands:
                    mac.frame(color="blue")
                    s.ring.newest().meta["captured"] = clock
                await send(raw)

            mac.send = review
            await mac.ask("Tasks:\n- Press tab\n- Press delete")
            assert mac.data("confirm.request")
            assert mac.lines == ["press tab"] + (["press delete"] if clock == 1.0 else [])

    asyncio.run(run())
