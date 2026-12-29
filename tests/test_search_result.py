"""An AX press receipt proves delivery. Only a new result can complete the search."""

import asyncio
from io import BytesIO

import pytest
from PIL import Image

from letitcook.server.session import HEADER
from test_protocol_spec import jpeg
from test_routine_steps import BUTTON, FIELD, search
from test_routines import app


def status(text, **changes):
    return dict(dict(n=4, role="AXStaticText", value=text, x=4, y=42, w=112, h=14), **changes)


@pytest.mark.parametrize("path", ["direct", "review", "saved"])
@pytest.mark.parametrize("zh", [False, True])
@pytest.mark.parametrize(
    "case",
    "wrong none same corner spinner repaint old stale missing_clock crop app field lookalike "
    "other_window missing_binding ambiguous inexact partial layer edit conflict delayed found empty failed".split(),
)
def test_only_a_verified_search_finishes(tmp_path, monkeypatch, path, zh, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            s = c.session
            s.cfg.app_response_timeout_s = 0.05
            term, label = ("天气", "搜索") if zh else ("Maple", "Search")
            request = (
                "在搜索框输入「天气」，然后点击搜索按钮。"
                if zh
                else 'Type "Maple" into the search field, then press Search button.'
            )
            field, button = dict(FIELD, placeholder=label), dict(BUTTON, title=label)
            typed = dict(field, value=term)
            found = status("“天气”的搜索结果" if zh else "Results for Maple")
            empty = status("未找到结果" if zh else "No results")
            failed = status("搜索失败" if zh else "Search failed")
            prior = [found] if case == "old" else []
            c.frame(field, button, *prior)

            def submitted(client):
                if case == "none":
                    return
                rows = {
                    "same": [],
                    "corner": [status("12:31", x=108, y=90, w=18, h=5)],
                    "spinner": [status("Searching…")],
                    "repaint": [],
                    "lookalike": [dict(found, value=found["value"] + "s")],
                    "inexact": [dict(found, inexact=True)],
                    "partial": [dict(found, x=-2)],
                    "layer": [dict(found, layer="popover")],
                    "edit": [dict(found, role="AXTextArea")],
                    "conflict": [found, dict(empty, n=5, y=62)],
                    "ambiguous": [found, dict(typed, n=5, y=65)],
                    "delayed": [status("Loading…")],
                    "empty": [empty],
                    "failed": [failed],
                }.get(case, [found])
                now = dict(typed, value="elsewhere") if case == "field" else typed
                client.frame(now, button, *rows, color="black" if case in ("repaint", "old") else "white")
                meta = s.ring.newest().meta
                if case == "stale":
                    meta["captured"] = 0.5
                if case == "missing_clock":
                    del meta["captured"]
                if case == "crop":
                    meta["region"] = [100, 0, 128, 96]
                if case == "app":
                    s.target_app = "Other"
                if case in ("other_window", "missing_binding"):
                    s.elements.latest.after_search = "different_command" if case == "other_window" else None
                if case == "delayed":
                    asyncio.get_running_loop().call_later(0.01, client.frame, typed, button, found)

            def wrote(client):
                client.frame(dict(typed, value="different") if case == "wrong" else typed, button, *prior)
                return submitted

            c.after = wrote
            if path == "direct":
                result = await c.ask(request)
            else:
                plan = search().candidate("done").payload()
                plan["request"] = "搜索天气" if zh else "search for Maple"
                plan["steps"][0]["word"] = 2 if zh else 3
                for step in plan["steps"]:
                    step["label"] = label
                await c.register(plan)
                result = await c.ask(routine_only=path == "review")
            assert result == await s.call("task_status", id=result["task_id"])
            assert c.lines == [f'type #1 "{term}"'] + ([] if case == "wrong" else ["press #2"])
            assert "routine" not in result
            if case in ("found", "empty", "delayed"):
                assert result["state"] == "done" and result["outcome"] == "completed"
                assert not c.data("error")
                if case == "empty":
                    assert result["notes"][-1] in ("No results.", "没有搜索结果。")
            else:
                assert result["state"] == "stopped"
                assert not any(t["outcome"] == "completed" for t in c.data("task.updated"))
                if case in ("wrong", "failed"):
                    assert result["outcome"] == "stopped"
                    if case == "failed":
                        assert result["notes"][-1] in ("Search failed.", "搜索失败。")
                else:
                    assert result["outcome"] == "unverified"
                    assert result["notes"][-1] == c.data("error")[-1]["message"]
                    assert result["notes"][-1] == (
                        "已提交，结果未确认。" if zh else "Search submitted. Result unconfirmed."
                    )
            if path == "review":
                assert not s.history and not s.routines

    asyncio.run(run())


def repaint(x, y):
    image = Image.new("RGB", (128, 96), "white")
    image.paste("black", (x, y, x + 4, y + 4))
    buf = BytesIO()
    image.save(buf, "JPEG")
    return buf.getvalue()


@pytest.mark.parametrize("stage", ["edit", "press", "result"])
@pytest.mark.parametrize(
    "case",
    "fresh stale missing repaint switch evicted incomplete gap late forged footer field button screen skipped".split(),
)
def test_heartbeat_cannot_replace_the_original_read(tmp_path, monkeypatch, stage, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            s = c.session
            s.cfg.app_response_timeout_s = 0.05
            typed = dict(FIELD, value="Jev")
            if case == "screen":
                s.capture_mode = "screen"

            def heartbeat():
                table, first = s.elements.latest, s.ring.newest()
                if case == "stale":
                    first.meta["captured"] = 0.5
                if case == "missing":
                    del first.meta["captured"]
                for i in range(9 if case == "evicted" else 2):
                    seq = s.ring.seq + (2 if case == "gap" else 1)
                    pixels = jpeg()
                    if i == 0:
                        pixels = {
                            "repaint": jpeg(color="black"),
                            "field": repaint(9, 12),
                            "button": repaint(100, 14),
                            "footer": repaint(8, 88),
                            "screen": repaint(8, 88),
                            "skipped": repaint(8, 88),
                        }.get(case, pixels)
                    s.media(HEADER.pack(1, float(seq), seq) + pixels)
                    meta = s.ring.newest().meta
                    meta["changed_rect"] = [0, 80, 128, 16]  # a hint, even when the field itself changed
                    if i or case != "incomplete":
                        meta.update(captured=float(seq), meta_received=True)
                    if not i and case == "switch":
                        meta["window_revision"] = 2
                    if not i and case == "late":
                        meta["captured"] = 0.5
                    update = dict(table=table.table, frame_seq=seq, frame=[128, 96], unchanged=True)
                    if not i and case == "forged":
                        update["after_search"] = c.commands[-1]["cmd_id"]
                    if i or case != "skipped":
                        s.elements.receive(update)

            def submit(client):
                client.results(typed, BUTTON)
                if stage == "result":
                    heartbeat()

            def write(client):
                client.frame(typed, BUTTON)
                if stage == "edit":
                    heartbeat()
                return submit

            async def label(value):
                if value == "Working" and stage == "press" and len(c.commands) == 1:
                    heartbeat()

            s.label = label
            c.after = write
            result = await c.ask("Type Jev into the search field, then press Search button.")
            accept = case in ("fresh", "footer")
            refuse = stage != "result" and not accept
            assert c.lines == ['type #1 "Jev"'] + ([] if refuse else ["press #2"])
            assert result["outcome"] == ("completed" if accept else "stopped" if refuse else "unverified")
            if stage == "press" and refuse:
                assert "not submitted" in c.data("error")[-1]["message"]
                assert "Jev" not in c.data("error")[-1]["message"]

    asyncio.run(run())


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("where", ["result", "between", "footer"])
def test_search_checks_the_result_and_surrounding_controls_together(tmp_path, monkeypatch, saved, where):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            s = c.session
            s.cfg.app_response_timeout_s = 0.05
            typed = dict(FIELD, value="Jev")

            def submit(client):
                client.results(typed, BUTTON)
                table = s.elements.latest
                for i in range(1, 4):
                    seq = s.ring.seq + 1
                    y = {"result": 48, "between": 32, "footer": 86}[where]
                    s.media(HEADER.pack(1, float(seq), seq) + repaint(i * 16, y))
                    s.ring.newest().meta.update(captured=float(seq), meta_received=True)
                    s.elements.receive(dict(table=table.table, frame_seq=seq, frame=[128, 96], unchanged=True))

            def write(client):
                client.frame(typed, BUTTON)
                return submit

            c.after = write
            if saved:
                await c.register()
                result = await c.ask(routine_only=True)
            else:
                result = await c.ask("Type Jev into the search field, then press Search button.")
            assert c.lines == ['type #1 "Jev"', "press #2"]
            assert result["outcome"] == ("completed" if where == "footer" else "unverified")

    asyncio.run(run())


@pytest.mark.parametrize("review", [True, False])
def test_stop_while_waiting_for_a_result_never_retries_or_completes(tmp_path, monkeypatch, review):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            s = c.session
            s.cfg.app_response_timeout_s = 10

            def wrote(client):
                client.frame(dict(FIELD, value="Jev"), BUTTON)
                return lambda sim: sim.blocked.set()

            c.after = wrote
            if review:
                await c.register()
                await c.receive("input.text.append", text="run weekly report", routine_only=True)
            else:
                await c.receive("input.text.append", text="Type Jev into the search field, then press Search button.")
            await c.blocked.wait()
            await asyncio.sleep(0)
            await s.stop()
            c.frame(dict(FIELD, value="Jev"), BUTTON, status("Results for Jev"))
            assert c.lines == ['type #1 "Jev"', "press #2"]
            assert c.data("task.updated")[-1]["outcome"] == "stopped"
            assert not any(t["outcome"] == "completed" or "routine" in t for t in c.data("task.updated"))
            assert not s.history and not s.ring._waiters

    asyncio.run(asyncio.wait_for(run(), 1))


def test_press_alone_only_promises_delivery(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            c.reply = dict(ok=True, observed={"via": "ax-press"})
            result = await c.ask("Click the Search button.")
            assert c.lines == ["press #2"] and result["outcome"] == "completed"
            assert "press #2 (ok)" in result["notes"][-1]

    asyncio.run(run())


@pytest.mark.parametrize("case", ["ok", "missing", "blocked", "unconfirmed", "stale"])
def test_local_saved_search_never_needs_a_planner_even_on_a_change(tmp_path, monkeypatch, case):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            s = c.session
            s.cfg.provider = "openai:example"
            monkeypatch.setattr(s.cfg, "api_key", lambda *args: None)
            await c.register()
            if case == "blocked":
                c.frame(FIELD, dict(BUTTON, enabled=False))

            def wrote(client):
                typed = dict(FIELD, value="Jev")
                if case == "missing":
                    client.frame(typed)
                    return
                client.frame(typed, BUTTON)

                def submit(client):
                    if case in ("unconfirmed", "stale"):
                        client.reply = dict(
                            ok=False, error="search_press_failed" if case == "unconfirmed" else "stale_target"
                        )
                    client.results(typed, BUTTON)

                return submit

            c.after = wrote
            result = await c.ask()
            assert len(c.lines) == {"missing": 1, "blocked": 0}.get(case, 2)
            assert result["state"] == ("done" if case == "ok" else "stopped")
            assert "routine" not in result

    asyncio.run(run())


def test_unconfirmed_outcome_is_scoped_to_one_attempt(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background") as c:
            s = c.session
            for action, outcome in (("task.dismiss", "stopped"), ("task.finish", "completed")):
                c.frame(FIELD, BUTTON)
                c.after = lambda app: app.frame(dict(FIELD, value="Jev"), BUTTON)
                task = await c.ask("Type Jev into the search field, then press Search button.")
                assert task["outcome"] == "unverified"
                key = task["task_id"]
                await c.receive(action, task_id=key)
                assert c.data("task.updated")[-1]["outcome"] == outcome
                assert key not in s.unverified and "routine" not in c.data("task.updated")[-1]

    asyncio.run(run())
