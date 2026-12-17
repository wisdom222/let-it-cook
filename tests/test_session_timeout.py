import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from letitcook.config import Config
from letitcook.server.session import Session


@pytest.mark.parametrize("instant", [False, True])
def test_session_timeout_reports_a_stopped_task_with_a_timeout_reason(instant):
    async def run():
        session = Session(Config(max_seconds=0))
        session.emit = AsyncMock()

        async def wait_for_model(_):
            await asyncio.Event().wait()

        try:
            if instant:
                started = await session.start("scroll down", user=True)
                task = session.tasks.get(started["task_id"])
                assert started["origin"] == "user"
                await session.job
            else:
                task = session.tasks.add("offline test", activate=True)
                session.current = task.id
                await session.plan(SimpleNamespace(run=wait_for_model), task)
            session.emit.assert_any_await("error", code="timeout", message="Task exceeded its time limit")
            assert session.describe(session.tasks.get(task.id))["state"] == "stopped"
            assert session.tasks.notes(task.id) == ["Task exceeded its time limit"]
            assert session.current is None
            assert session.status == "Listening"
        finally:
            await session.close()

    asyncio.run(run())
