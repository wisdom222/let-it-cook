"""#94: a run that ends by asking the user is not reported as a failure."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from letitcook.brain import RunResult
from letitcook.config import Config
from letitcook.server.session import Session


def test_asked_is_noted_not_an_error():
    async def run():
        session = Session(Config())
        session.emit = AsyncMock()
        task = session.tasks.add("continue", activate=True)
        session.current = task.id

        async def asks(_):
            return RunResult("asked", summary="What would you like me to continue?", turns=1)

        try:
            await session.plan(SimpleNamespace(run=asks, cfg=SimpleNamespace(guide=False), said=[]), task)
            assert not [c for c in session.emit.await_args_list if c.args == ("error",)]
            assert session.tasks.notes(task.id) == ["What would you like me to continue?"]
            assert session.describe(session.tasks.get(task.id))["state"] != "stopped"
        finally:
            await session.close()

    asyncio.run(run())


def test_mcp_and_the_mac_see_the_same_question_until_the_user_resolves_it(tmp_path, monkeypatch):
    from letitcook.providers.fake import FakeProvider
    from test_routines import app

    async def run():
        async with app(tmp_path, monkeypatch) as client:
            s = client.session
            planner = FakeProvider(script=['say "Which city?"', 'done "London"'])
            monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)
            t = await s.call("run_task", text="Plan a trip")
            key = t["task_id"]
            assert t["outcome"] is None
            await s.job
            row = await s.call("task_status", id=key)
            assert row == client.data("task.updated")[-1] == (await s.call("tasks"))[-1]
            assert row["state"] == "done" and row["outcome"] == "needs_input"
            assert row["notes"][-1] == "Which city?" and "routine" not in row
            await client.receive("task.activate", task_id=key)
            assert (await s.call("task_status", id=key))["outcome"] is None
            await s.job
            assert (await s.call("task_status", id=key))["outcome"] == "completed"
            assert key not in s.asked
            for op, outcome in [("task.finish", "completed"), ("task.dismiss", "stopped")]:
                s.asked.add(key)
                await s.publish_tasks()
                assert client.data("task.updated")[-1]["outcome"] == "needs_input"
                await client.receive(op, task_id=key)
                assert client.data("task.updated")[-1]["outcome"] == outcome
                assert key not in s.asked

    asyncio.run(run())
