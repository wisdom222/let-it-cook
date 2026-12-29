"""Unix sockets keep test traffic local and avoid TCP port conflicts."""

from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve


def socket_dir() -> TemporaryDirectory:
    return TemporaryDirectory(dir="/tmp")


def pair_control(path, hub=None):
    from letitcook.control import new_key
    from letitcook.storage import write_private

    token = Path(path).with_suffix(".token")
    if hub is None:
        write_private(token, new_key())
    else:
        hub.control_file = token
        hub.renew_control()
    return token


@asynccontextmanager
async def ws_endpoint(handler, path):
    async with unix_serve(handler, str(path)):
        yield lambda uri: unix_connect(str(path), uri=uri)


@asynccontextmanager
async def ws_connection(handler, path, uri="ws://localhost/v1/session"):
    """Serve `handler` and yield one connected client websocket."""
    async with ws_endpoint(handler, path) as connect_to:
        async with connect_to(uri) as ws:
            yield ws


# The owner token the app hands to the brain it starts (public #958): test
# clients that stand for the app present it, so they may set Drive consent,
# turn confirmations off and pick the Live provider.
APP_OWNER_TOKEN = "test-owner-token-" + "0" * 32


def owner_fields(token=APP_OWNER_TOKEN, nonce=None):
    """What the app puts in session.create to prove the owner token (never
    the token itself): a fresh nonce and its HMAC."""
    import secrets

    from letitcook.server import OWNER_APP_ROLE, owner_proof

    nonce = nonce or secrets.token_hex(32)
    return {"owner_nonce": nonce, "owner_proof": owner_proof(token, OWNER_APP_ROLE, nonce)}
