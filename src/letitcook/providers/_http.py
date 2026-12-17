"""Small shared HTTP helpers for adapters (httpx only, no vendor SDKs)."""

from __future__ import annotations

import asyncio
import json
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, AsyncIterator

import httpx

from ..config import DEFAULT_KEY_ENVS, SELF_HOSTED, _is_loopback
from ..redact import redact_provider_text
from .base import ProviderError, StreamTiming, require_key

USER_AGENT = "letitcook/0.1"

# base URL -> (event loop, pooled client). An httpx.AsyncClient belongs to
# the loop that first used it (its pool holds loop-owned sockets and locks),
# so a client from a finished loop must never be handed to the next one: the
# CLI runs several asyncio.run() blocks in one process.
_clients: dict[str, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}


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
    loop = asyncio.get_running_loop()
    entry = _clients.get(base_url)
    if entry is None or entry[0] is not loop or entry[1].is_closed:
        # Match doctor: a local model should not require NO_PROXY to be reachable.
        local = _is_loopback(httpx.URL(base_url).host)
        c = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10, read=300 if local else 60, write=30, pool=10),
            # Keep sockets warm without carrying server cookies across Mac tasks.
            cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
            headers={"user-agent": USER_AGENT},
            trust_env=not local,
        )
        _clients[base_url] = (loop, c)
    else:
        c = entry[1]
    return c


async def aclose_all() -> None:
    """Close this loop's pooled clients. Clients from another loop cannot be
    closed safely from here; they are dropped and reclaimed by the GC."""
    loop = asyncio.get_running_loop()
    for key in [k for k, (owner, _) in _clients.items() if owner is loop]:
        await _clients.pop(key)[1].aclose()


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


async def _finish_stream(lines):
    """Reach HTTP EOF for reuse. Never wait on an open-ended stream."""
    try:
        async with asyncio.timeout(0.02):
            for _ in range(4):
                if await anext(lines, None) is None:
                    break
    except (TimeoutError, httpx.HTTPError):
        pass  # the terminal event was already received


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
    async with c.stream("POST", url, headers=headers, json=payload) as resp:
        if timing:
            timing.mark_headers()
        if not resp.is_success:
            try:
                await resp.aread()
            except httpx.HTTPError:
                pass  # a dropped error body must never turn a 401 into a retry
            raise _http_error(resp, headers, payload)
        pending: list[str] = []
        lines = resp.aiter_lines()
        decode = json.JSONDecoder().decode
        seen = done = False
        while not done:
            line = await anext(lines, None)
            if line:
                if not line.startswith("data:") or not (raw := line[5:].strip()):
                    continue
                if raw == "[DONE]":
                    done = True
                    await _finish_stream(lines)
                elif pending:
                    pending.append(raw)
                    continue
            else:
                done = line is None
            if not line or done:
                if not pending:
                    continue
                raw = "\n".join(pending)
                pending.clear()
            try:
                # Most events fit one line. Some servers even omit the blank separator.
                event = decode(raw)
            except json.JSONDecodeError as exc:
                # Only an incomplete first line can continue after a newline.
                if line and not done and exc.pos == len(raw):
                    pending.append(raw)
                elif seen or terminal:
                    raise ProviderError(f"{httpx.URL(url).host} sent a reply that is not valid JSON") from None
                continue
            if not isinstance(event, dict):
                raise ProviderError("Invalid stream event")
            seen = True
            if terminal and event.get("type") == terminal and not done:
                await _finish_stream(lines)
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
