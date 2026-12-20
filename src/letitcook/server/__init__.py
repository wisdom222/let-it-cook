"""WebSocket sessions and an owner-only local control channel."""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import struct
from contextlib import closing, suppress
from pathlib import Path

from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed, InvalidMessage, InvalidUpgrade

from ..config import _is_loopback
from ..instant import InstantError
from ..providers import provider_lifetime
from .dispatch import DryRunOnly, MissingKey
from .session import Session


def socket_path(port):
    directory = Path.home() / ".letitcook"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.stat()
    if info.st_uid == os.getuid() and info.st_mode & 0o077 and not info.st_mode & 0o022:
        # Made earlier under the default umask: others could read it but never
        # write to it, so nothing can have been planted and tightening is safe.
        directory.chmod(0o700)
        info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("~/.letitcook must be private (0700)")
    return directory / f"control-{port}.sock"


# The app that starts this brain puts a fresh random token here (public
# #958). Read once and removed from the environment, so programs the brain
# starts never inherit it; never logged, never written anywhere.
OWNER_TOKEN_ENV = "LET_IT_COOK_OWNER_TOKEN"

# The token itself never crosses the socket. The app sends a fresh nonce and
# HMAC(token, APP_ROLE + nonce); the brain answers HMAC(token, BRAIN_ROLE +
# nonce) in session.created. Each side proves it holds the token, and the
# two labels keep one side's proof from being replayed as the other's.
OWNER_APP_ROLE = b"letitcook owner app\n"
OWNER_BRAIN_ROLE = b"letitcook owner brain\n"


def take_owner_token() -> str | None:
    token = os.environ.pop(OWNER_TOKEN_ENV, None)
    return token if token and len(token) >= 32 else None


def owner_proof(token: str, role: bytes, nonce: str) -> str:
    return hmac.new(token.encode(), role + nonce.encode(), hashlib.sha256).hexdigest()


def _valid_nonce(nonce) -> bool:
    return isinstance(nonce, str) and 32 <= len(nonce) <= 128 and nonce.isascii() and nonce.isalnum()


class Hub:
    def __init__(self, cfg, owner_token=None):
        self.cfg = cfg
        self.sessions = set()
        # A session that proves this token in session.create is the app that
        # started the brain: it may set the user's settings (Drive,
        # confirmations, the Live provider). A brain started with a token
        # serves that app only; a brain started by hand (no token) serves any
        # local client, and those can only make settings stricter.
        self._owner_token = owner_token
        self._nonces = set()  # owner nonces already used: a proof is good once

    @property
    def owner_only(self) -> bool:
        return self._owner_token is not None

    def owner_proof(self, data) -> str | None:
        """The brain's answer when `data` proves the owner token, else None.
        Pops the owner fields so nothing after this sees them."""
        nonce = data.pop("owner_nonce", None)
        presented = data.pop("owner_proof", None)
        data.pop("owner_token", None)  # the old form: the raw token is no longer accepted
        token = self._owner_token
        if token is None or not _valid_nonce(nonce) or not isinstance(presented, str) or nonce in self._nonces:
            return None
        if not hmac.compare_digest(presented.encode(), owner_proof(token, OWNER_APP_ROLE, nonce).encode()):
            return None
        self._nonces.add(nonce)
        return owner_proof(token, OWNER_BRAIN_ROLE, nonce)

    def is_owner(self, data) -> bool:
        return self.owner_proof(data) is not None

    async def websocket(self, ws):
        if ws.request.path != "/v1/session":
            await ws.close(1008, "expected /v1/session")
            return
        s = Session(self.cfg, ws)
        try:
            async with asyncio.timeout(10):
                raw = await ws.recv()
            if not isinstance(raw, str):
                raise ValueError
            first = json.loads(raw)
            if not isinstance(first["data"], dict):
                raise ValueError
            if first["type"] != "session.create":
                raise ValueError
            proof = self.owner_proof(first["data"])  # pops the owner fields before anything sees the data
            if proof is None and self.owner_only:
                # The app's brain: another local process or user gets no
                # session, so no planning on the user's keys and no notes.
                await ws.close(1008, "this brain serves only the app that started it")
                return
            s.owner = proof is not None
            s.owner_proof = proof
            await s.create(first["data"])
            self.sessions.add(s)
            async for msg in ws:
                try:
                    await s.receive(msg)
                except DryRunOnly as exc:
                    await s.emit("error", code="dry_run_only", message=str(exc))
                except MissingKey as exc:
                    await s.emit("error", code="missing_key", message=str(exc))
                except InstantError as exc:
                    await s.emit("error", code="instant", message=str(exc))
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    RecursionError,
                    OverflowError,
                    SyntaxError,
                    struct.error,
                    OSError,
                ):
                    await s.emit(
                        "error",
                        code="bad_event",
                        message="Invalid event or busy session",
                    )
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, TimeoutError):
            await ws.close(1008, "invalid session.create or missing consent")
        except ConnectionClosed:
            pass
        finally:
            self.sessions.discard(s)
            await s.close()

    async def control(self, reader, writer):
        with closing(writer), suppress(OSError):
            writer.write((await self._reply(reader)).encode() + b"\n")
            await writer.drain()

    async def _reply(self, reader):
        try:
            async with asyncio.timeout(5):
                line = await reader.readline()
            req = json.loads(line)
            if not self.sessions:
                return '{"offline":true}'
            if len(self.sessions) > 1:
                raise ValueError("connect only one app for MCP control")
            return json.dumps({"value": await next(iter(self.sessions)).call(**req)})
        except ValueError as exc:
            return json.dumps({"error": str(exc)})
        except Exception:
            return '{"error":"control request failed"}'


class _ProbeFilter(logging.Filter):
    """Drop websockets' "opening handshake failed" traceback when the peer was
    only checking the port: the macOS app connects and closes to see whether a
    brain is listening, and plain HTTP clients send `Connection: close`. Any
    other handshake failure keeps its traceback."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.getMessage() != "opening handshake failed" or not record.exc_info:
            return True
        exc = record.exc_info[1]
        probe = isinstance(exc, InvalidUpgrade) or (
            isinstance(exc, InvalidMessage) and isinstance(exc.__cause__, EOFError)
        )
        return not probe


def ws_logger() -> logging.Logger:
    log = logging.getLogger("letitcook.server.ws")
    if not any(isinstance(f, _ProbeFilter) for f in log.filters):
        log.addFilter(_ProbeFilter())
    return log


@provider_lifetime()
async def serve(host, port, cfg, ready=None):
    hub = Hub(cfg, owner_token=take_owner_token())

    def accept(reader, writer):
        clients.create_task(hub.control(reader, writer))

    # Leave time to close sessions and reap the provider child within the
    # Mac's three-second grace period, even with a half-open local socket.
    handshake = 0.75 if _is_loopback(host) else 10
    async with listen(
        hub.websocket,
        host,
        port,
        max_size=8 << 20,
        origins=[None],
        logger=ws_logger(),
        start_serving=False,
        open_timeout=handshake,
        close_timeout=handshake,
    ) as ws:
        bound = ws.sockets[0].getsockname()[1]
        path = socket_path(bound)
        # Cancel stalled reads and screen waits before the socket waits for clients to exit.
        async with (
            await asyncio.start_unix_server(accept, path, start_serving=False) as control,
            asyncio.TaskGroup() as clients,
        ):
            opened = os.lstat(path)
            try:
                await control.start_serving()
                await ws.start_serving()
                if ready:
                    ready(bound)
                await asyncio.Future()
            finally:
                control.close()
                # Python before 3.13 leaves the file. A replacement belongs to its new owner.
                with suppress(FileNotFoundError):
                    if os.path.samestat(opened, os.lstat(path)):
                        os.unlink(path)
