"""Start one Codex app-server after the Mac accepts the session. Stub Codex only."""

import asyncio
import json
import time
from tempfile import TemporaryDirectory

import pytest
from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve

from test_chatgpt_provider import _stub_codex, _ignore_real_codex_install, jpeg_frame, send  # noqa: F401  (autouse fixture)

from letitcook.config import Config
from letitcook.providers import chatgpt
from letitcook.server import Hub
from letitcook.server import session as session_mod


def stub_settings(codex, **env):
    path = codex.home / "stub-settings.json"
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings.update({k: str(v) for k, v in env.items()})
    path.write_text(json.dumps(settings), encoding="utf-8")


def app_servers(codex):
    return [e for e in codex.entries() if e.get("argv", [None])[0] == "app-server"]


def check_one_start(codex):
    argv = [e["argv"] for e in codex.entries() if "argv" in e]
    assert len(app_servers(codex)) == 1
    assert argv.count(["features", "list"]) == 1
    assert sum(a[-3:] == ["mcp", "list", "--json"] for a in argv) == 1


async def session(hub, work):
    with TemporaryDirectory(dir="/tmp") as tmp:
        async with (
            unix_serve(hub.websocket, tmp + "/ws"),
            unix_connect(tmp + "/ws", uri="ws://localhost/v1/session") as ws,
        ):
            await send(ws, "session.create", mode="dry-run", modes=["dry-run"], target_app="FixtureApp")
            async with asyncio.timeout(5):
                while json.loads(await ws.recv())["type"] != "session.created":
                    pass
            return await work(ws, next(iter(hub.sessions)))


async def run_task(ws, text="open a new Safari tab"):
    """Send a task, acknowledge its commands; seconds from sending it to
    its first command, and the final task state."""
    await ws.send(jpeg_frame())
    t0 = time.monotonic()
    first = None
    await send(ws, "input.text.append", text=text)
    async with asyncio.timeout(20):
        while True:
            ev = json.loads(await ws.recv())
            d = ev["data"]
            if ev["type"] == "computer.commands":
                first = first or time.monotonic() - t0
                for c in d["cmds"]:
                    await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
            elif ev["type"] == "task.updated" and d.get("state") in ("done", "stopped", "failed"):
                return first, d["state"]


def config(codex):
    return Config(provider="chatgpt:", decider="local", codex_bin=codex.exe, data_dir=str(codex.home / "data"))


START_S = 2.0  # the stub app-server's injected start


async def sync(ws, s, audio=False):
    previous = s.state
    if audio:
        await ws.send(session_mod.HEADER.pack(2, 0, 1) + b"\0\0")
    else:
        await send(ws, "memory.set", text="")
    await send(ws, "client.state", held=[])  # wait for the service to process the preceding packet
    async with asyncio.timeout(5):
        while s.state is previous:
            await asyncio.sleep(0.01)


def run(codex, work):
    async def go():
        try:
            return await session(Hub(config(codex)), work)
        finally:
            await chatgpt.close_all()

    return asyncio.run(go())


def test_unaccepted_session_never_launches_codex(codex):
    async def work(ws, s):
        await ws.send(jpeg_frame())
        await send(ws, "client.state", held=[])
        await ws.send(session_mod.HEADER.pack(4, 0, 1) + b"\0\0")  # Live, not push to talk
        await ws.send(session_mod.HEADER.pack(2, 0, 1) + b"\0")  # broken recording
        await send(ws, "memory.set", text=42)
        async with asyncio.timeout(5):
            for _ in range(2):
                while json.loads(await ws.recv())["type"] != "error":
                    pass
        assert s.warming is None

    run(codex, work)
    assert codex.entries() == []


@pytest.mark.parametrize("audio", [False, True])
def test_accepted_session_warms_once_and_serves_the_first_task(codex, audio):
    stub_settings(codex, CODEX_STUB_START_MS=int(START_S * 1000))

    async def work(ws, s):
        assert s.warming is None
        await sync(ws, s, audio)
        started = s.warming
        assert started is not None
        await sync(ws, s)
        await asyncio.wait_for(asyncio.shield(s.warming), 30)
        assert started is s.warming
        assert len(app_servers(codex)) == 1  # started before any request
        assert not [e for e in codex.entries() if "in" in e and e["in"].get("method") == "thread/start"]
        return await run_task(ws)

    first, state = run(codex, work)
    assert state == "done"
    check_one_start(codex)
    # A request that waited for a start would take at least START_S.
    assert first < START_S, f"first command {first * 1000:.0f} ms: the {START_S:.0f} s start was not hidden"


def test_a_request_during_the_start_waits_for_it_and_starts_no_second_one(codex):
    stub_settings(codex, CODEX_STUB_START_MS=600)

    async def work(ws, s):
        await sync(ws, s)
        return await run_task(ws)  # at once, while the app-server is still starting

    _, state = run(codex, work)
    assert state == "done"
    check_one_start(codex)


def test_closing_the_session_mid_start_leaves_no_app_server(codex):
    stub_settings(codex, CODEX_STUB_START_MS=3000)

    async def work(ws, s):
        await sync(ws, s)
        await asyncio.sleep(0.3)
        assert s.warming is not None and not s.warming.done()
        return s

    async def go():
        hub = Hub(config(codex))
        s = await session(hub, work)
        # The server closes the session (and cancels the warm-up) after the socket.
        await asyncio.wait({s.warming}, timeout=10)
        assert s.warming.done()
        return dict(chatgpt._CLIENTS)

    assert asyncio.run(go()) == {}


def test_other_planners_start_nothing(monkeypatch):
    built = []
    monkeypatch.setattr(session_mod, "get_provider", lambda *a, **k: built.append(a) or None)

    async def work(ws, s):
        await sync(ws, s)
        await sync(ws, s, audio=True)
        return s.warming

    for provider in ("fake:demo", "openai:gpt-6-luna", "openrouter:google/gemini-3.1-flash-lite"):
        assert asyncio.run(session(Hub(Config(provider=provider, decider="fake")), work)) is None
    assert built == []
