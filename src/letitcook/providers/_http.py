"""Small shared HTTP helpers for adapters (httpx only, no vendor SDKs)."""

from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, AsyncIterator

import httpx

from ..config import DEFAULT_BASE_URLS, DEFAULT_KEY_ENVS, SELF_HOSTED, _is_loopback
from ..redact import redact_provider_text
from . import detach
from .base import ProviderError, StreamTiming, require_key

USER_AGENT = "letitcook/0.1"
MAX_EVENT_BYTES = 16 << 20  # one SSE object, independent of the total number of tokens

_clients: dict[tuple[asyncio.AbstractEventLoop, str], httpx.AsyncClient] = {}
_tails: set[asyncio.Task] = set()


class SSEProvider:
    """Check credentials before encoding the screen. Reuse the body on one compatible HTTP 400."""

    vendor: str
    supports_images = supports_retry_check = True
    supports_audio_in = False

    def __init__(self, model: str, api_key: str | None, base_url: str):
        self.model = model
        self.name = f"{self.vendor}:{model}"
        self._key = api_key
        self.base_url = (base_url or "").rstrip("/")
        self.timing = StreamTiming()

    def fixed_instructions(self, messages, tools) -> bool:
        """Keep custom endpoints, tools, history and changing screen data outside explicit cache hints."""
        return (
            not tools
            and self.base_url == DEFAULT_BASE_URLS.get(self.vendor)
            and len(messages) == 2
            and messages[0].role == "system"
            and messages[0].cache_prefix is True
            and bool(messages[0].content)
            and messages[1].role == "user"
        )

    def _adapt(self, payload: dict, error: ProviderError) -> bool:
        return False

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800, allow_retry=None) -> AsyncIterator[str]:
        if not self.base_url:
            raise ProviderError(f"no base URL for {self.vendor}")
        if self.vendor in DEFAULT_KEY_ENVS and self.vendor not in SELF_HOSTED:
            require_key(self.vendor, self._key)
        self.timing = StreamTiming()
        payload = self.payload(messages, images, max_tokens, tools=tools)
        for retry in (False, True):
            yielded = False
            try:
                async for text in self._chunks(payload, images, tools):
                    if not yielded:
                        self.timing.mark_token()
                        # Any output prevents a retry. Only useful output validates an adaptation.
                        yielded = not retry or not text.isspace()
                    yield text
            except ProviderError as exc:
                if retry or yielded or exc.status != 400 or not self._adapt(payload, exc):
                    raise
                if allow_retry is not None and not await allow_retry():
                    raise
                self.timing = StreamTiming()
                continue
            if retry and yielded:
                self._remember_adaptation()
            self.timing.mark_done()
            return


def _origin(url: str) -> str:
    """Keep local and remote pools separate without caching paths or query strings."""
    target = httpx.URL(url)
    return f"{target.scheme}://{target.netloc.decode('ascii')}"


def client(base_url: str = "") -> httpx.AsyncClient:
    """One pooled client per base URL and event loop so TLS sessions are reused."""
    key = asyncio.get_running_loop(), base_url
    c = _clients.get(key)
    if c is None or c.is_closed:
        # Library callers can also run isolated, short-lived event loops.
        for old in _clients.copy():
            if old[0].is_closed():
                _clients.pop(old, None)
        # Match doctor: a local model should not require NO_PROXY to be reachable.
        local = _is_loopback(httpx.URL(base_url).host)
        c = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10, read=300 if local else 60, write=30, pool=10),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=4, keepalive_expiry=120),
            # Keep sockets warm without carrying server cookies across Mac tasks.
            cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
            headers={"user-agent": USER_AGENT},
            trust_env=not local,
        )
        _clients[key] = c
    return c


async def aclose_all() -> None:
    """Leave other loops' transports alone, even when the origin is identical."""
    clients = detach(_clients)
    loop = asyncio.get_running_loop()
    tails = [t for t in _tails.copy() if t.get_loop() is loop]
    if tails:
        await asyncio.sleep(0)  # let a just-scheduled cleanup enter its context
        for task in tails:
            task.cancel()
        await asyncio.gather(*tails, return_exceptions=True)
    await asyncio.gather(*(c.aclose() for c in clients), return_exceptions=True)


def _safe_error_text(body: bytes, limit: int = 400, *, extra=()) -> str:
    """Error message only, with credentials scrubbed. Drops account ids and
    other echoed fields; keeps the error code when the body has one."""
    text = body.decode("utf-8", "replace")
    try:
        data = json.loads(text)
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, list) and err and isinstance(err[0], dict):
            err = err[0].get("error", err[0])
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("type") or err.get("status") or err)
            code = err.get("code") or err.get("status")
            if isinstance(code, (str, int)) and str(code) not in text:
                # After the message, not before: "invalid_api_key: Incorrect..."
                # reads to redact() as "api_key: <value>" and loses a word.
                text = f"{text} ({code})"
        else:
            text = str(err)
    except (ValueError, AttributeError):
        pass
    # Scrub before cutting, so a key is never left half-visible at the limit.
    return redact_provider_text(text, extra)[:limit]


def _http_error(resp, headers, payload) -> ProviderError:
    keys = [
        v.removeprefix("Bearer ")
        for k, v in headers.items()
        if k.lower() in ("authorization", "x-api-key", "x-goog-api-key")
    ]
    try:
        detail = _safe_error_text(resp.content, extra=keys)
    except httpx.ResponseNotRead:
        detail = "could not read the error response"
    if resp.status_code == 404 and _is_loopback(resp.url.host) and (model := payload.get("model")):
        detail = f"Check the model name ({redact_provider_text(str(model), keys)[:80]}) in Settings > Models. {detail}"
    return ProviderError(
        f"HTTP {resp.status_code} from {resp.url.host}: {detail}",
        status=resp.status_code,
        retry_after=resp.headers.get("retry-after"),
    )


def first_choice(items, vendor: str) -> dict | None:
    """Only one plan can drive a turn. Some servers omit every index."""
    if not isinstance(items, list):
        raise ProviderError(f"Invalid {vendor} alternatives")
    indexed = False
    first = None
    for item in items:
        if not isinstance(item, dict):
            raise ProviderError(f"Invalid {vendor} alternative")
        if "index" in item:
            indexed = True
            index = item["index"]
            if type(index) is not int or index < 0:
                raise ProviderError(f"Invalid {vendor} alternative index")
            if index == 0 and first is None:
                first = item
    return first if indexed or not items else items[0]


async def _finish_stream(stack, chunks):
    """Only after a terminal event, release the socket without delaying the reply."""

    async def finish():
        try:
            async with cleanup, asyncio.timeout(0.25):
                for _ in range(4):
                    if await anext(chunks, None) is None:
                        break
        except (TimeoutError, httpx.HTTPError):
            pass

    cleanup = stack.pop_all()
    task = asyncio.create_task(finish())
    _tails.add(task)
    task.add_done_callback(_tails.discard)
    await asyncio.wait((task,), timeout=0)  # reuse an already buffered EOF without waiting for network I/O


async def _sse_lines(chunks):
    """SSE uses CR, LF or CRLF. Other Unicode line breaks belong to the JSON text."""
    buf = bytearray()
    cr, first = False, True
    async for chunk in chunks:
        if cr:
            chunk = chunk.removeprefix(b"\n")
        cr = chunk.endswith(b"\r")
        parts = chunk.splitlines()
        tail = parts.pop() if chunk and chunk[-1] not in (10, 13) else b""
        if buf and parts:
            buf.extend(parts[0])
            parts[0], buf = buf, bytearray()
        for line in parts:
            if len(line) > MAX_EVENT_BYTES:
                raise ProviderError("Stream event too large")
            yield line.removeprefix(b"\xef\xbb\xbf") if first else line
            first = False
        buf.extend(tail)
        if len(buf) > MAX_EVENT_BYTES:
            raise ProviderError("Stream event too large")
    if buf:
        yield buf.removeprefix(b"\xef\xbb\xbf") if first else buf


async def sse_json(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timing: StreamTiming | None = None,
    base_url: str = "",
    terminal: str = "",
) -> AsyncIterator[dict[str, Any]]:
    """POST `payload` and yield each SSE `data:` JSON object as it arrives."""
    c = client(base_url or _origin(url))
    async with AsyncExitStack() as stack:
        resp = await stack.enter_async_context(c.stream("POST", url, headers=headers, json=payload))
        if timing:
            timing.mark_headers()
        if not resp.is_success:
            try:
                await resp.aread()
            except httpx.HTTPError:
                pass  # a dropped error body must never turn a 401 into a retry
            raise _http_error(resp, headers, payload)
        pending = bytearray()
        chunks = resp.aiter_bytes()
        lines = _sse_lines(chunks)
        decode = json.JSONDecoder().decode
        seen = done = False
        while not done:
            line = await anext(lines, None)
            if line:
                if not line.startswith(b"data:") or not (raw := line[5:].strip()):
                    continue
                if raw == b"[DONE]":
                    done = True
                    await _finish_stream(stack, chunks)
                elif pending:
                    if len(pending) + len(raw) >= MAX_EVENT_BYTES:
                        raise ProviderError("Stream event too large")
                    pending.extend(b"\n")
                    pending.extend(raw)
                    continue
            else:
                done = line is None
            if not line or done:
                if not pending:
                    continue
                raw, pending = pending, bytearray()
            try:
                # Most events fit one line. Some servers even omit the blank separator.
                text = raw.decode()
                event = decode(text)
            except UnicodeDecodeError:
                raise ProviderError("Invalid UTF-8 in model response") from None
            except json.JSONDecodeError as exc:
                # Only an incomplete first line can continue after a newline.
                if line and not done and exc.pos == len(text):
                    pending.extend(raw)
                elif seen or terminal:
                    raise ProviderError(f"{httpx.URL(url).host} sent a reply that is not valid JSON") from None
                continue
            if not isinstance(event, dict):
                raise ProviderError("Invalid stream event")
            seen = True
            if terminal and event.get("type") == terminal and not done:
                await _finish_stream(stack, chunks)
                yield event
                return
            yield event
        if not seen and line is None:
            kind = resp.headers.get("content-type", "").split(";")[0] or "no content type"
            raise ProviderError(f"{httpx.URL(url).host} sent no stream events (reply type {kind})")


async def post_json(
    url: str, *, headers: dict[str, str], payload: dict[str, Any], base_url: str = "", timeout: float | None = None
) -> dict[str, Any]:
    c = client(base_url or _origin(url))
    resp = await c.post(url, headers=headers, json=payload, timeout=c.timeout if timeout is None else timeout)
    if not resp.is_success:
        raise _http_error(resp, headers, payload)
    return resp.json()
