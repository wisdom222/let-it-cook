"""MCP status polling across an app reconnect (public #1039).

`letitcook_run_task` returns a task id and the caller polls
`letitcook_task_status` with it. Task ids used to start again at 1 in every app
session, so after the app reconnected, an old id could answer for a newer task
of the new session, even one with the same title. Ids are now unique for the
life of the service (one counter shared by every session), and an id
from an earlier session is an unknown task, never another one.

Offline, after the reporter's check: one Hub, real WebSocket sessions one
after the other, the MCP control path (Hub.control, what the MCP bridge
calls), tasks seeded directly. No capture, input or model.
"""

import asyncio
import json
from contextlib import asynccontextmanager, closing

import pytest
from test_server import send, until
from ws_test_server import APP_OWNER_TOKEN, owner_fields, pair_control, socket_dir, ws_connection

from letitcook.config import Config
from letitcook.server import Hub
from letitcook.tasks import TaskStore


async def control(hub, *, complete=True, **req):
    """Exercise macOS peer verification and framing as well as session selection."""
    with socket_dir() as tmp:
        path = f"{tmp}/control"
        async with asyncio.timeout(2), await asyncio.start_unix_server(hub.control, path):
            reader, writer = await asyncio.open_unix_connection(path)
            with closing(writer):
                writer.write(json.dumps(dict(req, token=hub.control_key.hex())).encode() + (b"\n" if complete else b""))
                writer.write_eof()
                return json.loads(await reader.readuntil(b"\n"))


@asynccontextmanager
async def app_session(hub, tmp, name):
    """The app connected: one session for as long as the block runs."""
    before = set(hub.sessions)
    async with ws_connection(hub.websocket, f"{tmp}/{name}") as ws:
        await send(ws, "session.create", mode="dry-run", modes=["dry-run"], **owner_fields())
        await until(ws, "session.created", brain="letitcook/0.1")
        (s,) = set(hub.sessions) - before
        yield ws, s
    for _ in range(100):  # the brain drops the session when the socket closes
        if s not in hub.sessions:
            break
        await asyncio.sleep(0.01)
    assert s not in hub.sessions


def hub():
    return Hub(Config(provider="fake", decider="fake", stt="fake:search"), owner_token=APP_OWNER_TOKEN)


def test_bridge_stays_with_the_app_session_it_first_controlled(monkeypatch):
    from letitcook import mcp

    async def run(tmp):
        h, client = hub(), mcp.Bridge()
        path = f"{tmp}/control"
        monkeypatch.setattr(mcp, "socket_path", lambda _: path)
        token = pair_control(path, h)
        async with await asyncio.start_unix_server(h.control, path):
            async with app_session(h, tmp, "before"):
                assert await client.call("tasks") == []
                previous = token.read_bytes()
            async with app_session(h, tmp, "after") as (_, s):
                assert token.read_bytes() != previous
                with pytest.raises(PermissionError, match="changed"):
                    await client.call("run_task", text="Open Safari")
                assert s.job is None and await mcp.Bridge().call("tasks") == []
                token.write_bytes(previous)
                with pytest.raises(ValueError, match="authorization"):
                    await client.call("tasks")

    with socket_dir() as tmp:
        asyncio.run(run(tmp))


def test_an_id_from_before_a_reconnect_never_answers_for_a_newer_task():
    async def run():
        h = hub()
        with socket_dir() as tmp:
            async with app_session(h, tmp, "a") as (_, a):
                first = a.tasks.add("Open the report", activate=True)
                a.stopped.add(first.id)
                assert "error" in await control(h, op="task_status", id=first.id, complete=False)
                status = await control(h, op="task_status", id=first.id)
                assert status["value"]["state"] == "stopped"
                assert status["value"]["task_id"] == first.id
            # The app reconnects: a new session, nothing started yet.
            async with app_session(h, tmp, "b") as (_, b):
                gone = await control(h, op="task_status", id=first.id)
                assert gone == {"error": "unknown task: not started in this app session"}
                # Its first task, with the same title, gets a new id.
                second = b.tasks.add("Open the report", activate=True)
                assert second.id != first.id
                b.tasks.done(second.id)
                assert await control(h, op="task_status", id=first.id) == gone, "never the newer task"
                # Polling the new task in its own session works as before.
                mine = await control(h, op="task_status", id=second.id)
                assert mine["value"]["state"] == "done" and mine["value"]["task_id"] == second.id
                listed = await control(h, op="tasks")
                assert [t["task_id"] for t in listed["value"]] == [second.id]

    asyncio.run(run())


def test_ids_keep_counting_across_many_reconnects():
    async def run():
        seen = []
        with socket_dir() as tmp:
            for n in range(4):
                async with app_session(hub(), tmp, f"s{n}") as (_, s):
                    seen += [s.tasks.add(f"task {n}.{k}").id for k in range(3)]
        assert seen == sorted(seen) and len(set(seen)) == len(seen) == 12
        assert all(0 < key < 2**53 and int(float(key)) == key for key in seen)

    asyncio.run(run())


def test_two_connected_apps_are_still_refused():
    async def run():
        h = hub()
        with socket_dir() as tmp:
            async with app_session(h, tmp, "a") as (_, a), app_session(h, tmp, "b") as (_, b):
                ta, tb = a.tasks.add("Open the report"), b.tasks.add("Open the report")
                assert ta.id != tb.id, "ids are unique while both are connected too"
                assert await control(h, op="task_status", id=ta.id) == {"error": "connect only one app for MCP control"}
            assert await control(h, op="task_status", id=ta.id) == {"offline": True}

    asyncio.run(run())


def test_a_store_without_the_brain_counter_still_counts_from_one(tmp_path):
    # The CLI's own task file still counts locally.
    with closing(TaskStore()) as store:
        assert [store.add(t).id for t in ("a", "b")] == [1, 2]
    disk = TaskStore(tmp_path / "tasks.sqlite")
    assert disk.add("a").id == 1
    disk.close()
    again = TaskStore(tmp_path / "tasks.sqlite")
    assert again.add("b").id == 2, "a file keeps counting where it stopped"
    again.close()
    ids = iter([41, 42])
    with closing(TaskStore(next_id=lambda: next(ids))) as shared:
        assert [shared.add("a").id, shared.add("b").id] == [41, 42]
        assert shared.get(41).title == "a" and shared.get(1) is None
