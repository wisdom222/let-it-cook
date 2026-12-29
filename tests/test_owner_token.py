"""Drive consent, confirmations and the Live provider are the brain's own
settings (public #958). Only the app that started the brain, which presents
the owner token it handed the brain, may loosen them; any other client (letitcook
connect, the Rust clients, a remote client) can only make them stricter."""

import asyncio
import json
import os
import socket
import struct
from pathlib import Path

import pytest
from websockets.exceptions import ConnectionClosed
from test_server import client, send
from ws_test_server import APP_OWNER_TOKEN, owner_fields, pair_control, socket_dir, ws_connection

from letitcook.config import Config
from letitcook.server import OWNER_APP_ROLE, OWNER_BRAIN_ROLE, OWNER_TOKEN_ENV, Hub, owner_proof, take_owner_token
from letitcook.server.session import LiveStartError, Session

STRANGERS = [
    {},  # no proof: another local process or user
    {"owner_token": APP_OWNER_TOKEN},  # the old raw token is no longer accepted
    owner_fields("wrong-token-" + "0" * 32),
    {**owner_fields(), "owner_proof": "0" * 64},
    {"owner_nonce": "short", "owner_proof": owner_proof(APP_OWNER_TOKEN, OWNER_APP_ROLE, "short")},
    # The brain's own answer replayed as the app's proof.
    {"owner_nonce": "a" * 64, "owner_proof": owner_proof(APP_OWNER_TOKEN, OWNER_BRAIN_ROLE, "a" * 64)},
    {"owner_nonce": 12345, "owner_proof": None},
]


async def _create(hub, **data):
    """session.create on `hub`; the brain's first answer, or the close."""
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await ws.send(json.dumps({"type": "session.create", "data": {"modes": ["dry-run"], **data}}))
            try:
                async with asyncio.timeout(3):
                    return json.loads(await ws.recv())
            except ConnectionClosed as exc:
                return exc.rcvd


@pytest.mark.parametrize("fields", STRANGERS)
def test_the_apps_brain_gives_another_local_client_no_session(fields, monkeypatch):
    """A brain the app started serves that app only. Any other
    local process gets the socket closed before a session exists, so it
    cannot plan on the user's keys or read the per-app notes."""

    async def run():
        opened = []
        monkeypatch.setattr("letitcook.server.Session", lambda *args: opened.append(True))
        hub = Hub(Config(provider="fake", decider="fake"), owner_token=APP_OWNER_TOKEN)
        answer = await _create(hub, **fields)
        assert answer.code == 1008 and "only the app that started it" in answer.reason
        assert not hub.sessions and not opened

    asyncio.run(run())


def test_the_brain_proves_the_owner_token_only_to_the_app():
    async def run():
        hub = Hub(Config(provider="fake", decider="fake"), owner_token=APP_OWNER_TOKEN)
        fields = owner_fields()
        created = await _create(hub, **fields)
        assert created["type"] == "session.created"
        assert created["data"]["owner_proof"] == owner_proof(APP_OWNER_TOKEN, OWNER_BRAIN_ROLE, fields["owner_nonce"])
        assert APP_OWNER_TOKEN not in json.dumps(created)
        # The same proof a second time (a replay of what the app sent) is refused.
        again = await _create(hub, **fields)
        assert again.code == 1008
        # A brain started by hand has no token: it proves nothing, so the app
        # never treats it as the brain it started.
        plain = await _create(Hub(Config(provider="fake", decider="fake")), **owner_fields())
        assert plain["type"] == "session.created" and "owner_proof" not in plain["data"]

    asyncio.run(run())


def test_mcp_control_still_reaches_the_apps_session(monkeypatch):
    """MCP reaches the app's brain over the owner-only control channel, not a
    WebSocket session, so closing every other session leaves it working."""
    from letitcook import mcp

    async def run():
        hub = Hub(Config(provider="fake", decider="fake"), owner_token=APP_OWNER_TOKEN)
        with socket_dir() as tmp:
            path = Path(tmp) / "control"
            pair_control(path, hub)
            control = await asyncio.start_unix_server(hub.control, str(path))
            monkeypatch.setattr(mcp, "socket_path", lambda _port: path)
            async with control, ws_connection(hub.websocket, tmp + "/ws") as app:
                await app.send(json.dumps({"type": "session.create", "data": {"modes": ["dry-run"], **owner_fields()}}))
                async with asyncio.timeout(3):
                    assert json.loads(await app.recv())["type"] == "session.created"
                assert (await _create(hub)).code == 1008  # a stranger is refused; the app stays the only session
                bridge = mcp.Bridge()
                assert await bridge.call("tasks") == []
                assert bridge.local is None  # the app's session answered, not a local fallback
                assert await bridge.call("set_mode", mode="dry-run") == {"mode": "dry-run"}
                assert len(hub.sessions) == 1

    asyncio.run(run())


def test_an_unverified_control_request_never_reaches_the_app(monkeypatch, tmp_path):
    from letitcook import server

    def fail_write(*_):
        raise OSError("storage unavailable")

    async def run():
        hub = Hub(Config())
        token = pair_control(tmp_path / "control", hub)
        previous = token.read_bytes()
        monkeypatch.setattr(server, "write_private", fail_write)
        hub.renew_control()
        assert token.read_bytes() == previous and previous != hub.control_key

        class App:
            async def call(self, **options):
                pytest.fail("unapproved control operation")

        hub.sessions.add(App())
        for value in (None, {}, 42, previous.hex(), "x" * 72, "𝕒" * 72):
            reader = asyncio.StreamReader()
            body = dict(op="observe")
            if value is not None:
                body["token"] = value
            reader.feed_data(json.dumps(body).encode() + b"\n")
            reply = await hub._reply(reader)
            assert "authorization" in reply and previous.hex() not in reply

    asyncio.run(run())


@pytest.mark.parametrize("bad", ["wrong_pid", "public", "symlink", "short", "missing"])
def test_untrusted_mac_control_file_sends_no_task_or_key(monkeypatch, bad):
    from letitcook import mcp

    async def run(path):
        monkeypatch.setattr(mcp, "socket_path", lambda _: path)
        token = pair_control(path)
        if bad == "wrong_pid":
            token.write_bytes(struct.pack("=i", os.getpid() + 1) + token.read_bytes()[4:])
        elif bad == "public":
            token.chmod(0o644)
        elif bad == "symlink":
            token.symlink_to(token.rename(token.with_suffix(".old")))
        elif bad == "short":
            token.write_bytes(token.read_bytes()[:-1])
        else:
            token.unlink()
        seen = asyncio.get_running_loop().create_future()

        async def read(reader, writer):
            seen.set_result(await reader.read())
            writer.close()

        bridge = mcp.Bridge(accept_whole_screen=True)
        async with asyncio.timeout(2), await asyncio.start_unix_server(read, path):
            with pytest.raises(PermissionError, match="verify"):
                await bridge.call("run_task", text="Personal task")
            assert await seen == b""
        with pytest.raises(ValueError, match="Reconnect"):
            await bridge.call("observe")

    with socket_dir() as tmp:
        asyncio.run(run(Path(tmp) / "control"))


def test_control_requires_the_current_mac_account_and_a_known_credential_layout():
    from letitcook.control import check_peer

    class Peer:
        family = socket.AF_UNIX

        def __init__(self, data):
            self.data = data

        def getsockopt(self, level, option, size):
            assert (level, option) == (0, socket.LOCAL_PEERCRED)
            return self.data[:size]

    user = os.geteuid()
    valid = struct.pack("=II", 0, user)
    check_peer(Peer(valid))
    for data in (b"", valid[:-1], struct.pack("=II", 1, user), struct.pack("=II", 0, user + 1)):
        with pytest.raises(PermissionError):
            check_peer(Peer(data))


@pytest.mark.parametrize("side", ["service", "bridge"])
def test_control_refusal_never_reads_the_app_or_expands_capture(monkeypatch, side):
    from letitcook import server, mcp

    def refuse(sock):
        raise PermissionError("unverified")

    async def run(path):
        hub, bridge = Hub(Config()), mcp.Bridge()
        pair_control(path, hub)
        monkeypatch.setattr(mcp, "socket_path", lambda _: path)
        monkeypatch.setattr(mcp, "load_config", lambda: pytest.fail("rejected connection started local capture"))
        monkeypatch.setattr(server if side == "service" else mcp, "check_peer", refuse)

        done, reads = asyncio.Event(), []

        async def inspect(reader):
            reads.append(await reader.readline())
            return "{}"

        async def accept(reader, writer):
            await hub.control(reader, writer)
            done.set()

        hub._reply = inspect
        async with asyncio.timeout(1), await asyncio.start_unix_server(accept, path):
            with pytest.raises((ValueError, OSError)):
                await bridge.call("tasks")
            await done.wait()
        assert reads == ([] if side == "service" else [b""])
        with pytest.raises(ValueError, match="Reconnect"):
            await bridge.call("observe")
        assert bridge.local is None

    with socket_dir() as tmp:
        asyncio.run(run(f"{tmp}/control"))


@pytest.mark.parametrize("token", [None])
def test_another_client_cannot_turn_confirmations_off_or_allow_drive(token):
    """On a brain started by hand any local client may connect, but only to
    make the brain's own settings stricter."""

    async def run():
        async with client("background", owner_token=token, drive_consent=True, confirmations=False) as (ws, s):
            assert not s.owner
            assert s.confirmations is True
            assert s.consent is False
            with pytest.raises(ValueError):
                s.validate_mode("drive")
            # A later client.state cannot grant Drive either.
            await send(ws, "client.state", drive_consent=True)
            await asyncio.sleep(0.05)
            assert s.consent is False

    asyncio.run(run())


def test_another_client_asking_for_drive_at_session_create_is_refused():
    async def run():
        # The brain closes the socket: Drive without consent (policy violation).
        with pytest.raises(ConnectionClosed):
            async with client("drive", owner_token=None, drive_consent=True):
                pass

    asyncio.run(run())


def test_the_app_that_started_the_brain_sets_the_users_settings():
    async def run():
        async with client("background", drive_consent=True, confirmations=False) as (ws, s):
            assert s.owner
            assert s.confirmations is False
            assert s.consent is True
            s.validate_mode("drive")
            await send(ws, "client.state", drive_consent=False)  # the user turned it off
            await asyncio.sleep(0.05)
            assert s.consent is False

    asyncio.run(run())


def test_any_client_may_make_a_session_stricter():
    async def run():
        s = Session(Config(confirmations=False, drive_allowed=True))
        try:
            await s.create({"modes": ["dry-run", "drive"], "confirmations": True, "drive_consent": False})
            assert s.confirmations is True and s.consent is False
        finally:
            await s.close()

    asyncio.run(run())


def test_drive_allowed_in_the_brains_config_lets_other_clients_ask_for_drive():
    async def run():
        s = Session(Config(drive_allowed=True))
        try:
            await s.create({"modes": ["dry-run", "drive"], "drive_consent": True, "confirmations": False})
            assert s.consent is True
            assert s.confirmations is True  # confirmations stay the brain's: on
        finally:
            await s.close()
        s = Session(Config())  # drive_allowed is off by default
        try:
            await s.create({"modes": ["dry-run", "drive"], "drive_consent": True})
            assert s.consent is False
        finally:
            await s.close()

    asyncio.run(run())


def test_the_brains_own_confirmations_off_applies_to_every_client():
    async def run():
        s = Session(Config(confirmations=False))
        try:
            await s.create({"modes": ["dry-run"]})
            assert s.confirmations is False
        finally:
            await s.close()

    asyncio.run(run())


def test_another_client_cannot_pick_a_cloud_live_provider():
    async def run():
        async with client("dry-run", owner_token=None) as (_, s):
            with pytest.raises(LiveStartError, match="not allowed"):
                await s.live_start("openai-realtime:gpt-realtime")
            assert s.live is None

    asyncio.run(run())


def test_the_owner_token_leaves_the_environment_and_the_session_data(monkeypatch):
    monkeypatch.setenv(OWNER_TOKEN_ENV, APP_OWNER_TOKEN)
    assert take_owner_token() == APP_OWNER_TOKEN
    assert OWNER_TOKEN_ENV not in __import__("os").environ  # programs the brain starts never see it
    monkeypatch.setenv(OWNER_TOKEN_ENV, "short")
    assert take_owner_token() is None  # too short to be the app's random token
    hub = Hub(Config(), owner_token=APP_OWNER_TOKEN)
    data = {**owner_fields(), "owner_token": APP_OWNER_TOKEN, "modes": ["dry-run"]}
    assert hub.is_owner(data)
    assert data == {"modes": ["dry-run"]}  # never stored or logged with the rest


def test_without_an_owner_token_no_client_is_the_owner():
    hub = Hub(Config())
    for fields in [owner_fields(), {"owner_token": APP_OWNER_TOKEN}, {}]:
        assert not hub.is_owner(fields)
    assert not hub.owner_only
