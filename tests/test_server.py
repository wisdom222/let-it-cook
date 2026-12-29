"""No TCP, external services or real OS input. Exercise actual WebSocket frames."""

import asyncio
import json
from contextlib import asynccontextmanager
from io import BytesIO

import pytest
from PIL import Image
from mcp.shared.memory import create_connected_server_and_client_session

from ws_test_server import APP_OWNER_TOKEN, owner_fields, pair_control, socket_dir, ws_connection

from letitcook.config import Config
from letitcook.mcp import build
from letitcook.decide.fake import FakeDecider
from letitcook.providers.fake import FakeProvider
from letitcook.server import Hub
from letitcook.server.session import HEADER, Session
from letitcook.server.dispatch import WireGate, stale
from letitcook.commands import parse_line

# Use a shortcut that triggers the real platform's confirmation rule.
# A Mac delete shortcut the gate always asks about; the tests using it run as a
# Mac brain (brain_host.as_brain_host), on every runner.
DELETE = "press cmd+delete"


def frame(seq=17, color="white", *, ts=0.5):
    buf = BytesIO()
    Image.new("RGB", (128, 96), color).save(buf, "JPEG")
    return HEADER.pack(1, ts, seq) + buf.getvalue()


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def until(ws, kind, **fields):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            assert event["session"] and event["id"] and event["ts"] >= 0
            data = event["data"]
            if event["type"] == kind and fields.items() <= data.items():
                return data
            assert event["type"] != "computer.commands", event


@asynccontextmanager
async def client(mode="dry-run", **create):
    """A session from the app that started the brain (it proves the owner
    token); owner_token=None: any client of a brain started by hand (no
    owner token), which serves every local client."""
    token = create.pop("owner_token", APP_OWNER_TOKEN)
    hub = Hub(
        Config(provider="fake", decider="fake", stt="fake:search"),
        owner_token=None if token is None else APP_OWNER_TOKEN,
    )
    if token is not None:
        create.update(owner_fields(token))
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(
                ws,
                "session.create",
                mode=mode,
                modes=["dry-run", "background", "drive"],
                **create,
            )
            await until(ws, "session.created", brain="letitcook/0.1")
            await until(ws, "computer.label.updated", label="Listening")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


async def ack(ws, c, ok=True):
    await send(
        ws,
        "computer.command.results",
        results=[dict(cmd_id=c["cmd_id"], at=1, ok=ok, error="" if ok else "stale_target")],
    )


@pytest.mark.parametrize("stop", ["live.stop", "escape"])
def test_stop_reaches_a_connecting_live_provider(monkeypatch, stop):
    from letitcook.live.fake import FakeLiveBackend
    from unittest.mock import AsyncMock

    started, cancelled = asyncio.Event(), asyncio.Event()

    async def slow(self, *args):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # A handshake finishing despite cancellation cannot activate its pumps.
            cancelled.set()

    async def run():
        async with client() as (ws, s):
            with monkeypatch.context() as m:
                m.setattr(FakeLiveBackend, "connect", slow)
                close, send_frame, send_audio = AsyncMock(), AsyncMock(), AsyncMock()
                m.setattr(FakeLiveBackend, "close", close)
                m.setattr(FakeLiveBackend, "send_frame", send_frame)
                m.setattr(FakeLiveBackend, "send_audio", send_audio)
                await ws.send(json.dumps(dict(type="live.start", id="first", data=dict(provider="fake:fixture"))))
                await started.wait()
                await send(ws, "live.start", provider="fake:fixture")
                for kind in (2, 4):
                    await ws.send(HEADER.pack(kind, 1, 1) + bytes(1024))
                if stop == "escape":
                    await send(ws, "computer.input.nack", scope="escape", cmd_ids=[], released=[])
                else:
                    await send(ws, stop)
                off = await until(ws, "live.state")
                assert off["on"] is False and off["request_id"] == "first"
                assert cancelled.is_set() and not s.audio and s.live is None and s._opening is None
                close.assert_awaited_once()
                send_frame.assert_not_awaited()
                send_audio.assert_not_awaited()
            await ws.send(json.dumps(dict(type="live.start", id="second", data=dict(provider="fake:fixture"))))
            on = await until(ws, "live.state")
            assert on["on"] is True and on["request_id"] == "second"
            await send(ws, "live.stop")
            off = await until(ws, "live.state")
            assert off["on"] is False and off["request_id"] == "second"

    asyncio.run(asyncio.wait_for(run(), 4))


def test_streaming_and_audio(monkeypatch):
    ready = asyncio.Event()

    class Planner(FakeProvider):
        async def stream(self, *a, **kw):
            yield "click 4"
            yield " 6\n"
            await ready.wait()
            yield 'done "ok"'

    monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: Planner())

    async def run():
        async with client() as (ws, s):
            # Not silence: the brain skips transcribing a silent recording.
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 40)
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search")
            await until(ws, "computer.safety.started")
            await until(ws, "computer.safety.finished", outcome="allow")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["seq"] == 17 and c["target"] == dict(x=4, y=6, display=7)
            await ack(ws, c)
            assert (await until(ws, "clock.report"))["disp"] >= 0
            ready.set()
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_nack_stops_pending_and_requires_fresh_frame():
    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="test")
            await until(ws, "computer.commands")
            await send(ws, "computer.input.nack", scope="user-input", cmd_ids=[])
            await until(ws, "computer.label.updated", label="Paused")
            await until(ws, "task.updated", state="stopped")
            assert not s.pending and s.job.done()
            await send(ws, "input.text.append", text="retry")
            await until(ws, "computer.label.updated", label="Thinking")
            # The ring stamps frames with SessionClock.now(), which on Windows
            # only ticks every ~15.6 ms: wait one tick so this frame is newer.
            await asyncio.sleep(0.02)
            await ws.send(frame(18))
            assert (await until(ws, "computer.commands"))["cmds"][0]["seq"] == 18

    asyncio.run(run())


def test_held_modifier_runs_without_confirmation_but_delete_asks(monkeypatch):

    async def run():
        async with client("background") as (ws, s):
            # Holding keys is not irreversible: no prompt (a prompt would
            # stall here until the 3 s timeout).
            lines = ["hold cmd", "press t", "release cmd"]  # cmd+t: cmd+q would ask (it quits)
            work = asyncio.create_task(s.call("act", lines=lines))
            for line in lines:
                command = (await until(ws, "computer.commands"))["cmds"][0]
                assert command["line"] == line
                await ack(ws, command)
            assert all("denied" not in r for r in await work)
            assert not s.held
            # Deleting still asks, and a no is a no.
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            assert "denied" in (await work)[-1]

    asyncio.run(run())


def test_direct_batch_releases_held_key_after_a_refused_shortcut():
    async def run():
        async with client("background") as (ws, s):
            work = asyncio.create_task(s.call("act", lines=["hold cmd", "press tab", "press a"]))
            for line in ("hold cmd", "release cmd"):
                cmd = (await until(ws, "computer.commands"))["cmds"][0]
                assert cmd["line"] == line
                await ack(ws, cmd)
            assert any("refused" in line for line in await work)
            assert not s.held

    asyncio.run(run())


def test_confirmations_off_never_asks():
    async def run():
        async with client("background", confirmations=False) as (ws, s):
            assert s.confirmations is False and s.capture_mode == "screen"
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert command["line"] == DELETE
            await ack(ws, command)
            assert (await work) == [f"{DELETE} (ok)"]

    asyncio.run(run())


def test_consent_confirmation_and_revocation(monkeypatch):

    async def run():
        async with client() as (ws, s):
            with pytest.raises(ValueError):
                await s.call("set_mode", mode="drive")
            await send(ws, "client.state", drive_consent=True)
            await send(ws, "bad")
            await until(ws, "error")
            await s.call("set_mode", mode="drive")
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            assert "denied" in (await work)[0]
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            await until(ws, "confirm.request")
            await send(ws, "client.state", drive_consent=False)
            with pytest.raises(ValueError):
                await work
            await until(ws, "computer.label.updated", label="Paused")
            assert not s.pending

    asyncio.run(run())


def test_drive_consent_omitted_from_planner_hints():
    async def run():
        async with client() as (ws, s):
            await send(ws, "client.state", drive_consent=False, frontmost_app="Notes")
            await asyncio.sleep(0.05)
            hints = "\n".join(s.brain(planning=False).hints)
            assert "drive_consent" not in hints
            assert "Notes" in hints

    asyncio.run(run())


def test_stale_replans(monkeypatch):
    planner = FakeProvider(script=["click 2 3\npress space\n", 'done "new"'])
    monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="test")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ws.send(frame(18, "red"))
            await ack(ws, c, False)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["seq"] == 18 and c["line"] == 'done "new"'
            await ack(ws, c)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_wire_gate_honors_risk_check_off_in_dry_run_only():
    decider = FakeDecider({"risk": 4})
    s = Session(Config(decider="fake", risk_check="off"))
    try:
        s.cmd_id = "c_test"
        assert s.mode == "dry-run"
        gate = WireGate(s, decider)
        assert gate.mode == "off"
        verdict = asyncio.run(gate.check(parse_line('type "hello"')))
        assert verdict.action == "allow" and decider.calls == []
    finally:
        s.tasks.close()


@pytest.mark.parametrize("mode", ["background", "drive"])
def test_wire_gate_still_asks_in_live_modes_with_risk_check_off(mode):
    # A config file must not turn off the send/delete/pay confirmation when input is real.
    decider = FakeDecider({"risk": 4})
    s = Session(Config(decider="fake", risk_check="off"))
    try:
        s.cmd_id = "c_test"
        s.mode = mode
        gate = WireGate(s, decider)
        assert gate.mode == "mutating" and gate.live
        asked = []

        async def confirm(cmd, verdict):
            asked.append(cmd.raw)
            return False

        gate.confirm = confirm
        verdict = asyncio.run(gate.check(parse_line("click 10 10")))
        assert decider.calls and asked == ["click 10 10"]
        assert verdict.action == "deny" and "not confirmed" in verdict.reason
    finally:
        s.tasks.close()


def test_region_freshness():
    s = Session(Config())
    s.media(frame())
    old = s.ring.newest()
    cmd = parse_line("click 5 5")
    s.media(frame(18))
    assert not stale(cmd, old, s.ring.newest(), old.t + 2)
    s.media(frame(19, "red"))
    assert not stale(cmd, old, s.ring.newest(), old.t + 1)
    assert stale(cmd, old, s.ring.newest(), old.t + 2)
    s.tasks.close()


def test_brain_rejects_browser_origins_and_bad_handshakes(monkeypatch):
    from pathlib import Path
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus, ConnectionClosedError
    from letitcook import server

    async def run():
        ready = asyncio.get_running_loop().create_future()

        monkeypatch.setattr(server, "socket_path", lambda port: Path(directory) / "test.sock")
        task = asyncio.create_task(server.serve("127.0.0.1", 0, Config(), ready.set_result))
        try:
            uri = f"ws://127.0.0.1:{await asyncio.wait_for(ready, 5)}/v1/session"
            with pytest.raises(InvalidStatus) as error:
                await connect(uri, origin="https://example.invalid", proxy=None)
            assert error.value.response.status_code == 403
            for bad in (b"{}", '{"type":"session.create","data":null}', "[" * 2000):
                async with connect(uri, proxy=None) as ws:
                    await ws.send(bad)
                    with pytest.raises(ConnectionClosedError):
                        await ws.recv()
                    assert ws.close_code == 1008
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with socket_dir() as directory:
        asyncio.run(run())


def test_manual_service_requires_explicit_authenticated_network_access(monkeypatch, capsys):
    from letitcook import server
    from letitcook.cli import main

    monkeypatch.setattr(server, "listen", lambda *a, **kw: pytest.fail("opened an unprotected listener"))
    monkeypatch.delenv("LET_IT_COOK_WS_TOKEN", raising=False)
    monkeypatch.setenv("LET_IT_COOK_MCP_TOKEN", "m" * 48)
    for host in ("0.0.0.0", "::", "192.0.2.1", "example.invalid", ""):
        assert main(["serve", "--host", host, "--provider", "fake", "--stt", "off"]) == 2
        assert "--allow-remote" in capsys.readouterr().err
    for token in ("", "short", "ab " * 17, "x" * 32 + "汉"):
        monkeypatch.setenv("LET_IT_COOK_WS_TOKEN", token)
        assert main(["serve", "--host", "::", "--allow-remote", "--stt", "off"]) == 2
        err = capsys.readouterr().err
        assert "LET_IT_COOK_WS_TOKEN" in err and (not token or token not in err)


def test_service_bearer_is_separate_from_mac_ownership(monkeypatch, caplog):
    import logging
    from pathlib import Path
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus
    from letitcook import server

    token = "session-" + "z" * 42
    caplog.set_level(logging.DEBUG, logger="letitcook.server.ws")
    monkeypatch.setenv("LET_IT_COOK_WS_TOKEN", token)
    monkeypatch.setenv(server.OWNER_TOKEN_ENV, APP_OWNER_TOKEN)

    async def run(directory):
        monkeypatch.setattr(server, "socket_path", lambda port: Path(directory) / "test.sock")
        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(server.serve("127.0.0.1", 0, Config(), ready.set_result, allow_remote=True))
        try:
            uri = f"ws://127.0.0.1:{await asyncio.wait_for(ready, 3)}/v1/session"
            auth = ("Authorization", "Bearer " + token)
            for headers in ([], [("Authorization", "Bearer wrong")], [auth, auth]):
                with pytest.raises(InvalidStatus) as error:
                    await connect(uri, additional_headers=headers, proxy=None)
                assert error.value.response.status_code == 401
                assert error.value.response.headers["WWW-Authenticate"] == "Bearer"
            async with connect(uri, additional_headers=[auth], proxy=None) as ws:
                await send(ws, "session.create", modes=["dry-run"])
                await asyncio.wait_for(ws.wait_closed(), 2)
                assert ws.close_code == 1008
            async with connect(uri, additional_headers=[auth], proxy=None) as ws:
                await send(ws, "session.create", modes=["dry-run"], **owner_fields())
                assert (await until(ws, "session.created"))["owner_proof"]
            assert token not in caplog.text
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with socket_dir() as directory:
        asyncio.run(run(directory))


def test_incomplete_owner_setup_cannot_start_a_public_session(monkeypatch):
    import os
    from letitcook import server
    from letitcook.cli import main

    monkeypatch.setenv(server.OWNER_TOKEN_ENV, "too-short")
    monkeypatch.setattr(server, "listen", lambda *a, **kw: pytest.fail("opened a listener without its owner"))
    assert main(["serve", "--stt", "off"]) == 2
    assert server.OWNER_TOKEN_ENV not in os.environ


def test_http_auth(monkeypatch):
    import httpx
    import secrets

    monkeypatch.delenv("LET_IT_COOK_MCP_TOKEN", raising=False)
    with pytest.raises(ValueError, match="LET_IT_COOK_MCP_TOKEN"):
        build(http=True).streamable_http_app()
    token = secrets.token_hex(32)
    monkeypatch.setenv("LET_IT_COOK_MCP_TOKEN", token)

    async def run():
        app = build(http=True).streamable_http_app()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8786") as c,
        ):
            auth = ("Authorization", "Bearer " + token)
            for headers in ([], [("Authorization", "Bearer wrong")], [auth, auth]):
                assert (await c.post("/mcp", headers=headers)).status_code == 401
            response = await c.post(
                "/mcp",
                headers=[auth, ("Accept", "application/json, text/event-stream")],
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            assert response.status_code == 200 and "letitcook_observe" in response.text

    asyncio.run(run())


def test_sdk_tools():
    async def run():
        async with (
            client() as (ws, s),
            create_connected_server_and_client_session(build(s)) as c,
        ):
            tools = (await c.list_tools()).tools
            assert len(tools) == 9 and all(t.description and t.inputSchema for t in tools)
            assert (await c.call_tool("letitcook_observe", {})).content[1].mimeType == "image/jpeg"
            assert (await c.call_tool("letitcook_set_mode", {"mode": "drive"})).isError
            q = dict(name="ok", kind="predicate", instructions="Ready?")
            assert "probability" in (await c.call_tool("letitcook_decide", {"questions": [q]})).content[0].text
            assert "denied" in (await c.call_tool("letitcook_act", {"lines": ['type "sudo test"']})).content[0].text
            assert (await c.call_tool("letitcook_act", {"lines": ["click 500 500"]})).isError
            result = await c.call_tool("letitcook_run_task", {"text": "hello"})
            key = json.loads(result.content[0].text)["task_id"]
            await until(ws, "computer.commands")
            assert not (await c.call_tool("letitcook_stop", {})).isError
            assert "stopped" in (await c.call_tool("letitcook_task_status", {"id": key})).content[0].text
            assert "hello" in (await c.call_tool("letitcook_tasks", {})).content[0].text

    asyncio.run(run())


def test_local_observe_uses_capture_settings(monkeypatch):
    from base64 import b64decode

    from letitcook.capture.capturer import Capturer
    from letitcook.capture.gate import downscale
    from letitcook.types import DisplayGeometry

    screen = Image.new("RGB", (128, 96), "white")
    display = DisplayGeometry(1, 0, 0, 128, 96, 1)

    class Backend:
        name = "synthetic"

        def grab(self, display, max_edge):
            return downscale(screen, max_edge)

    def capture_one(self):
        self.capture_once()
        return self

    monkeypatch.setattr("letitcook.capture.displays.desktop_active", lambda: True)
    monkeypatch.setattr("letitcook.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr("letitcook.capture.backends.make_backend", lambda *_: Backend())
    monkeypatch.setattr(Capturer, "start", capture_one)

    async def run():
        cfg = Config(
            fps=1.0,
            max_edge=64,
            jpeg_quality=50,
            change_threshold=4.0,
            heartbeat_s=5.0,
        )
        session = Session(cfg)
        async with create_connected_server_and_client_session(build(session)) as client:
            result = await client.call_tool("letitcook_observe", {})
        assert not result.isError
        with Image.open(BytesIO(b64decode(result.content[1].data))) as image:
            assert image.size == (64, 48)
        assert session.capture.fps == cfg.fps
        assert session.capture.jpeg_quality == cfg.jpeg_quality
        assert session.capture.gate.threshold == cfg.change_threshold
        assert session.capture.gate.heartbeat_s == cfg.heartbeat_s

    asyncio.run(run())


def test_an_app_disconnect_does_not_expand_an_mcp_session_to_full_screen(monkeypatch):
    from letitcook import mcp

    async def run(path):
        monkeypatch.setattr(mcp, "socket_path", lambda _: path)
        monkeypatch.setattr(mcp, "load_config", lambda: pytest.fail("unexpected local session"))
        hub = Hub(Config())
        app = Session(hub.cfg, ws=object())
        pair_control(path, hub)
        bridge = mcp.Bridge(accept_whole_screen=True)
        async with await asyncio.start_unix_server(hub.control, path):
            hub.sessions.add(app)
            assert await bridge.call("tasks") == []
            hub.sessions.clear()
            await app.close()
            with pytest.raises(ValueError, match="Reconnect"):
                await bridge.call("observe")
        with pytest.raises(ValueError, match="Reconnect"):
            await bridge.call("act", lines=["click 2 3"])

    with socket_dir() as tmp:
        asyncio.run(run(f"{tmp}/control"))


@pytest.mark.parametrize(
    "response",
    [
        b'{"offline":true}',
        b"{}",
        b"null",
        b'{"value":[],"error":"x"}',
        b'{"value":1}',
        b'{"value":[]',
        b"\xff",
        b'{"value":"' + b"x" * 64 + b'"}',
    ],
)
def test_first_control_reply_cannot_switch_to_display_capture(monkeypatch, response):
    from letitcook import mcp

    async def run(path):
        monkeypatch.setattr(mcp, "socket_path", lambda _: path)
        monkeypatch.setattr(mcp, "load_config", lambda: pytest.fail("unexpected local session"))
        monkeypatch.setattr(mcp, "REPLY_LIMIT", 48)
        pair_control(path)

        async def reply(reader, writer):
            await reader.readline()
            writer.write(response + (b"" if response == b'{"value":1}' else b"\n"))
            await writer.drain()
            writer.close()

        bridge = mcp.Bridge(accept_whole_screen=True)
        async with await asyncio.start_unix_server(reply, path):
            with pytest.raises(ValueError):
                await bridge.call("tasks")
        with pytest.raises(ValueError, match="Reconnect"):
            await bridge.call("observe")
        assert bridge.local is None

    with socket_dir() as tmp:
        asyncio.run(run(f"{tmp}/control"))


def test_control_deadline_applies_only_to_queries(monkeypatch):
    from letitcook import mcp

    async def run(path):
        monkeypatch.setattr(mcp, "socket_path", lambda _: path)
        monkeypatch.setattr(mcp, "QUERY_TIMEOUT", 0.03)
        pair_control(path)

        async def reply(reader, writer):
            req = json.loads(await reader.readline())
            if req["op"] == "act":
                await asyncio.sleep(0.05)
                writer.write(b'{"value":["simulated"]}\n')
                await writer.drain()
            else:
                await reader.read()
            writer.close()

        bridge = mcp.Bridge()
        async with asyncio.timeout(2), await asyncio.start_unix_server(reply, path):
            for op in ("tasks", "task_status", "observe"):
                with pytest.raises(ValueError, match="timed out"):
                    await bridge.call(op)
            assert await bridge.call("act", lines=[]) == ["simulated"]

    with socket_dir() as tmp:
        asyncio.run(run(f"{tmp}/control"))


def test_stopping_the_service_closes_idle_and_inflight_controls(monkeypatch):
    from pathlib import Path
    from letitcook import server

    async def run(path):
        hub = Hub(Config())
        app = Session(hub.cfg, ws=object())
        hub.sessions.add(app)
        monkeypatch.setattr(server, "Hub", lambda *args, **kwargs: hub)
        monkeypatch.setattr(server, "socket_path", lambda _: path)
        ready = asyncio.get_running_loop().create_future()
        serve = asyncio.create_task(server.serve("127.0.0.1", 0, hub.cfg, ready.set_result))
        clients = []
        try:
            async with asyncio.timeout(3):
                assert await ready > 0 and path.exists()
                for _ in range(2):
                    clients.append(await asyncio.open_unix_connection(path))
                clients[0][1].write(json.dumps(dict(op="observe", token=hub.control_key.hex())).encode() + b"\n")
                while not app.ring._waiters:
                    await asyncio.sleep(0.01)
            serve.cancel()
            assert (await asyncio.wait([serve], timeout=1))[0] == {serve}
            assert serve.cancelled() and not app.ring._waiters and not path.exists()
            for reader, _ in clients:
                assert await asyncio.wait_for(reader.read(), 1) == b""
        finally:
            for _, writer in clients:
                writer.close()
            serve.cancel()
            await asyncio.gather(serve, return_exceptions=True)
            await app.close()

    with socket_dir() as tmp:
        asyncio.run(run(Path(tmp) / "control"))


def test_mcp_must_start_with_permission_before_standalone_capture(monkeypatch):
    from letitcook import mcp

    monkeypatch.setattr(mcp, "socket_path", lambda _: "unused")
    monkeypatch.setattr(mcp, "load_config", lambda: pytest.fail("starting unapproved display capture"))
    for op in ("act", "observe", "run_task", "decide"):
        with pytest.raises(ValueError, match="Reconnect"):
            asyncio.run(mcp.Bridge().call(op, accept_whole_screen=True))


def test_fallback_starts_capture_and_simulates(monkeypatch, tmp_path):
    from letitcook.mcp import Bridge
    from letitcook.capture.capturer import Capturer
    from letitcook.types import DisplayGeometry, Frame

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("letitcook.mcp.socket_path", lambda _: "unused")
    monkeypatch.setattr("letitcook.mcp.load_config", lambda: Config(provider="fake", decider="fake"))
    display = DisplayGeometry(1, 0, 0, 128, 96, 1)
    monkeypatch.setattr("letitcook.capture.displays.desktop_active", lambda: True)
    monkeypatch.setattr("letitcook.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr("letitcook.capture.backends.make_backend", lambda *_: None)

    def fake_start(self):
        self.ring.push(Frame(frame()[13:], 128, 96, 0, display=display))
        return self

    monkeypatch.setattr(Capturer, "start", fake_start)

    async def run():
        bridge = Bridge(accept_whole_screen=True)
        try:
            assert (await bridge.call("observe"))["mode"] == "dry-run"
            assert "simulated" in (await bridge.call("act", lines=["click 2 3"]))[0]
            for mode in ("background", "drive"):
                with pytest.raises(ValueError):
                    await bridge.call("set_mode", mode=mode)
        finally:
            await bridge.close()

    asyncio.run(run())


def test_confirmation_approval_and_task_events(monkeypatch):
    # A background task needs a non-scripted planner (fake: runs in dry-run only),
    # so stand one in under a real-looking spec.
    monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: FakeProvider())
    monkeypatch.setenv(
        "OPENROUTER_API_KEY", "test-key"
    )  # stand-in planner: no real key, but a task's start checks that one is set (missing_key)

    async def run():
        async with client("background") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=True)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["mode"] == "background" and c["frame_seq"] == 17
            await ack(ws, c)
            assert (await work) == [f"{DELETE} (ok)"]
            task = s.tasks.add("one")
            await send(ws, "task.dismiss", task_id=task.id)
            await until(ws, "task.updated", state="stopped")
            await send(ws, "task.activate", task_id=task.id)
            await until(ws, "task.updated", state="active")
            await until(ws, "computer.commands")
            await send(ws, "task.finish", task_id=task.id)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_malformed_media_does_not_end_session():
    async def run():
        async with client() as (ws, s):
            for bad in (
                b"bad",
                HEADER.pack(1, float("nan"), 18) + frame(18)[HEADER.size :],
                '{"type":"client.state","data":{"held":null}}',
                '{"type":"client.state","data":[]}',
                "[" * 2000 + "]" * 2000,
                frame(16),
                HEADER.pack(2, 1, 2) + b"x",
                HEADER.pack(1, 1, 18) + b"bad",
            ):
                await ws.send(bad)
                await until(ws, "error", code="bad_event")
            await ws.send(frame(18))
            await send(ws, "input.text.append", text="continue")
            assert (await until(ws, "computer.commands"))["cmds"][0]["seq"] == 18

    asyncio.run(run())


def test_inspect_overlay_and_say():
    async def run():
        async with client() as (ws, s):
            result = asyncio.create_task(s.call("act", lines=["inspect 1 2 30 40", 'say "look"']))
            ink = await until(ws, "ink.draw", shape="rect")
            assert ink["params"]["w"] == 30
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "say", text="look")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            assert len(await result) == 2

    asyncio.run(run())


def test_port_probes_do_not_log_handshake_tracebacks(monkeypatch):
    """The app checks the port with a bare connect-and-close; plain HTTP
    clients send Connection: close. Neither is worth a traceback in
    brain.log. A malformed request still is."""
    import logging
    from pathlib import Path
    from letitcook import server

    records: list[logging.LogRecord] = []

    class Keep(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Keep()
    log = server.ws_logger()
    log.addHandler(handler)

    async def run():
        ready = asyncio.get_running_loop().create_future()

        monkeypatch.setattr(server, "socket_path", lambda port: Path(directory) / "test.sock")
        task = asyncio.create_task(server.serve("127.0.0.1", 0, Config(), ready.set_result))
        try:
            port = await asyncio.wait_for(ready, 5)

            async def send(data: bytes) -> None:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                if data:
                    writer.write(data)
                    await writer.drain()
                    await reader.read(100)
                writer.close()
                await writer.wait_closed()

            await send(b"")  # BrainProcess.listening: connect, close
            await send(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            await asyncio.sleep(0.2)
            assert [r.getMessage() for r in records] == []
            await send(b"NOT HTTP\r\n\r\n")  # a broken client, not a probe
            for _ in range(50):
                if records:
                    break
                await asyncio.sleep(0.02)
            assert [r.getMessage() for r in records] == ["opening handshake failed"]
            assert records[0].exc_info is not None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    try:
        with socket_dir() as directory:
            asyncio.run(run())
    finally:
        log.removeHandler(handler)


@pytest.mark.parametrize(
    "stt, label",
    [
        ("openai:gpt-4o-mini-transcribe", "OpenAI"),
        ("groq:whisper-large-v3-turbo", "Groq"),
        ("gemini:gemini-3.5-flash-lite", "Gemini"),
        ("deepseek:asr", "DeepSeek"),
    ],
)
def test_missing_speech_key_names_the_configured_vendor(monkeypatch, stt, label):
    async def run():
        async with client() as (ws, s):
            s.cfg.stt = stt
            monkeypatch.setattr(Config, "api_key", lambda self, vendor: None)
            # Not silence: the brain never transcribes a silent recording.
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 40)
            await send(ws, "input.audio.end")
            message = (await until(ws, "error", code="audio"))["message"]
            assert label in message and message.endswith("See Settings.") and len(message) <= 40

    asyncio.run(run())


@pytest.mark.parametrize(
    "bad",
    [
        b"\x02",
        HEADER.pack(2, float("nan"), 9) + b"ab",
        HEADER.pack(2, -1, 9) + b"ab",
        HEADER.pack(2, 0, 9),
        HEADER.pack(2, 0, 9) + b"x",
        HEADER.pack(2, 0, 8) + b"ab",  # repeated
        HEADER.pack(2, 0, 10) + b"ab",  # missing
    ],
)
def test_bad_audio_discards_the_entire_take_including_the_tail(monkeypatch, bad):
    """Losing 'do not' must never deliver the remaining 'open Notes'."""
    from unittest.mock import AsyncMock, Mock

    async def run():
        async with client(capabilities=["speech.local"]) as (ws, s):
            accepted = asyncio.Event()
            listen, early = AsyncMock(side_effect=lambda *_: accepted.set()), Mock()
            monkeypatch.setattr(s, "listen", listen)
            s.early = early
            await ws.send(HEADER.pack(2, 0, 8) + b"no")
            await ws.send(bad)
            await until(ws, "error", code="bad_event")
            early.cancel.assert_called_once()
            await ws.send(HEADER.pack(2, 0, 10) + b"open Notes")
            await ws.send(json.dumps(dict(type="input.audio.end", id="broken", data={})))
            await until(ws, "speech.local", request_id="broken", retry=False)
            assert (await until(ws, "error", code="audio"))["message"] == "Audio cut out. Please repeat."
            listen.assert_not_called()
            assert s.early is None and not s.audio and not s.pending
            await ws.send(HEADER.pack(2, 0, 0xFFFFFFFF) + b"ok")
            await ws.send(HEADER.pack(1, 0, 18) + b"bad JPEG")
            await until(ws, "error", code="bad_event")
            await ws.send(HEADER.pack(2, 0, 0) + b"ay")
            await send(ws, "input.audio.end", audio_bytes=4)
            await asyncio.wait_for(accepted.wait(), 1)
            take = listen.await_args.args[1]
            listen.assert_awaited_once_with(b"okay", take, None, None)
            assert take is not early and take.stt is None and take._task is None
            assert take._rest == b"okay"  # no samples from the rejected take

    asyncio.run(run())


def test_push_to_talk_over_the_cap_says_so_and_sends_nothing(monkeypatch):
    """Past 120 s (DeepSeek's cap, and the most the brain keeps) push to talk
    used to answer every extra chunk with "Invalid event or busy session".
    Now the rest is dropped quietly, the end says so plainly, and no audio
    leaves the Mac."""
    sent = []
    monkeypatch.setattr("letitcook.providers._http.client", lambda *_a, **_k: sent.append(1))

    async def run():
        async with client() as (ws, s):
            s.cfg.stt = "deepseek:asr"
            monkeypatch.setattr(Config, "api_key", lambda self, vendor: "test-key" if vendor == "deepseek" else None)
            # 121 s at 24 kHz, 16-bit mono: audible, sent in chunks like the app does.
            chunk = b"\x00\x10\x00\xf0" * 12000  # 1 s
            for i in range(121):
                await ws.send(HEADER.pack(2, i * 1000, i + 1) + chunk)
            await send(ws, "input.audio.end")
            message = (await until(ws, "error", code="audio"))["message"]
            assert message == "Over 120 s. Say it in parts."  # the detail is in brain.log
            # The next push to talk works again.
            assert not s.audio_issue and not s.audio

    asyncio.run(run())
    assert sent == []


@pytest.mark.parametrize("display", [{}, 1, {"id": True}, {"id": -1}, {"id": 2**32}])
def test_session_create_rejects_malformed_displays(display):
    async def run():
        session = Session(Config())
        try:
            with pytest.raises(ValueError):
                await session.create({"modes": ["dry-run"], "displays": [display]})
        finally:
            await session.close()

    asyncio.run(run())


def test_shutdown_releases_pooled_clients_after_the_last_session(monkeypatch):
    from pathlib import Path

    from letitcook import server
    from letitcook.providers import _http

    async def run():
        path = Path(directory) / "control.sock"
        monkeypatch.setattr(server, "socket_path", lambda _: path)
        ready = asyncio.get_running_loop().create_future()
        service = asyncio.create_task(server.serve("127.0.0.1", 0, Config(), ready.set_result))
        port = await asyncio.wait_for(ready, 5)
        _, half = await asyncio.open_connection("127.0.0.1", port)
        half.write(b"GET /v1/session HTTP/1.1\r\n")
        await half.drain()
        path.rename(path.with_suffix(".old"))
        path.write_text("replacement")
        pooled = _http.client("http://localhost:8765")
        assert not pooled.is_closed
        try:
            service.cancel()
            assert (await asyncio.wait([service], timeout=2))[0] == {service}
            assert service.cancelled() and pooled.is_closed
            assert path.read_text() == "replacement"
        finally:
            half.close()
            await asyncio.gather(service, return_exceptions=True)

    with socket_dir() as directory:
        asyncio.run(run())
