"""One trust store for realtime providers. Each session owns its socket and headers."""

import asyncio
import ssl
import threading
from contextlib import AsyncExitStack, asynccontextmanager, suppress

import certifi
from websockets.asyncio import client

from ..config import check_base_url, ws_proxy
from .base import ProviderError

_context = None
_loading = threading.Lock()


def _tls():
    global _context
    with _loading:  # cold starts can overlap, even on different event loops
        if _context is None:
            _context = ssl.create_default_context(cafile=certifi.where())
        return _context


@asynccontextmanager
async def connect(url, **options):
    check_base_url("realtime", url.replace("ws", "http", 1))
    context = None
    if url.startswith("wss://"):
        context = _context or await asyncio.to_thread(_tls)
    async with client.connect(url, ssl=context, proxy=ws_proxy(url), close_timeout=2, **options) as ws:
        yield ws


class LiveSocket:
    """Only publish a socket after setup, and only to the session that opened it."""

    _connection = _ws = None

    @asynccontextmanager
    async def _setup(self, cm):
        if self._connection is not None:
            raise ProviderError("Realtime session already open")
        self._connection = current = AsyncExitStack()
        try:
            ws = await current.enter_async_context(cm)
            if self._connection is current:
                yield ws
            if self._connection is not current:
                raise ProviderError("Realtime session was closed")
        except BaseException:
            if self._connection is current:
                await self.close()
            else:
                # Stop can precede __aenter__ returning and registering its close.
                with suppress(Exception):
                    await current.aclose()
            raise

    async def close(self):
        current, self._connection, self._ws = self._connection, None, None
        if current is not None:
            with suppress(Exception):
                await current.aclose()
