"""Provider contract shared by every model adapter.

A provider streams plain text. The brain parses complete command lines out of
that text while the model is still writing, so adapters must yield text
deltas as soon as they arrive and never buffer the whole reply.

Adapter conventions (all providers, including the OpenAI ones):

- Module exposes `create(model: str, config) -> Provider`. `config` is an
  `letitcook.config.Config`; use `config.api_key(vendor)` and
  `config.base_url(vendor)` instead of reading env vars directly.
- Set `self.timing` (a `StreamTiming`) at the start of every `stream()` call so
  the brain can split transport time from inference time. Optional: the brain
  falls back to first-token time if it is missing.
- Use httpx directly. No vendor SDKs.
- Never log or raise with the API key in the message.
- An adapter that can see the same text twice (a retried turn, a reconnect
  that resends, a tool call delivered again) yields `Delta`s: text with its
  position in the reply and the attempt it belongs to. The brain then runs
  each line once (`brain/stream_guard.py`). Plain `str` deltas are taken as
  they come.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Protocol, Sequence, runtime_checkable

from ..config import APP_KEYS_ENV, DEFAULT_KEY_ENVS
from ..types import Frame, Message, ToolSpec

__all__ = [
    "Frame",
    "Message",
    "ToolSpec",
    "Provider",
    "StreamTiming",
    "ProviderError",
    "ReplyCut",
    "Delta",
]


class Delta(str):
    """A text delta that says where it belongs: `offset` is its position in
    the reply's text for this `attempt`. A provider that starts the reply over
    (a retried turn, a reconnect that resends) counts `attempt` up and starts
    again at offset 0. The text is the str itself."""

    offset: int
    attempt: int

    def __new__(cls, text: str, offset: int, attempt: int = 0) -> Delta:
        d = super().__new__(cls, text)
        d.offset = offset
        d.attempt = attempt
        return d


class ProviderError(RuntimeError):
    """Raised for HTTP or protocol errors. The message is scrubbed of
    configured keys and token shapes (`letitcook.redact`) as a backstop;
    adapters should still never put a key in it."""

    def __init__(self, *args: object, status: int | None = None, retry_after: str | None = None) -> None:
        from ..redact import redact

        super().__init__(*(redact(a) if isinstance(a, str) else a for a in args))
        self.status = status
        self.retry_after = retry_after


def require_key(vendor: str, key: str | None) -> str:
    """A launched app gets its credentials from Keychain. Never substitute another account."""
    if key:
        return key
    if APP_KEYS_ENV in os.environ:
        raise ProviderError(f"Add a key for {vendor} in Settings > Models or choose another model.")
    raise ProviderError(f"Missing {vendor} API key (set {DEFAULT_KEY_ENVS[vendor][0]})")


class ReplyCut(ProviderError):
    """Output token limit. A planner may keep finished lines, never its pending tail."""


def unreadable_reply(exc: BaseException) -> bool:
    """Ollama can reject Qwen's tool markup even without tools (#1060)."""
    if not isinstance(exc, ProviderError) or exc.status is not None:
        return False
    text = str(exc).lower()
    return "xml syntax error" in text or "tool call parsing failed" in text


def retry_delay(exc: Exception) -> float | None:
    """Only transport failures or real HTTP status codes qualify. Respect long backoffs by stopping."""
    import httpx

    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError)):
        return 0.3
    if not isinstance(exc, ProviderError) or exc.status not in (429, 500, 502, 503, 504):
        return None
    if exc.retry_after is None:
        return 1.0 if exc.status == 429 else 0.5
    try:
        delay = float(exc.retry_after)
    except ValueError:
        from email.utils import parsedate_to_datetime

        try:
            date = parsedate_to_datetime(exc.retry_after)
            if date.tzinfo is None:
                return None
            delay = max(0.0, date.timestamp() - time.time())
        except (ValueError, OverflowError, OSError):
            return None
    return delay if 0 <= delay <= 5 else None


@dataclass
class StreamTiming:
    """Wall-clock marks (time.monotonic seconds) for one streamed request."""

    request_start: float = field(default_factory=time.monotonic)
    headers_at: float | None = None  # response headers received (transport done)
    first_token_at: float | None = None  # first non-empty text delta
    done_at: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None

    def tokens(self, usage, prompt="input_tokens", completion="output_tokens") -> None:
        """Partial usage updates may arrive on separate events."""
        if not isinstance(usage, dict):
            return
        details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details")
        if not isinstance(details, dict):
            details = {}
        cached = usage.get(
            "cache_read_input_tokens", usage.get("cachedInputTokens", usage.get("cachedContentTokenCount"))
        )
        writes = usage.get("cache_creation_input_tokens")
        for name, n in (
            ("input_tokens", usage.get(prompt)),
            ("output_tokens", usage.get(completion)),
            ("cached_tokens", details.get("cached_tokens", cached)),
            ("cache_write_tokens", details.get("cache_write_tokens", writes)),
        ):
            if type(n) is int and n >= 0:
                setattr(self, name, n)

    def mark_headers(self) -> None:
        if self.headers_at is None:
            self.headers_at = time.monotonic()

    def mark_token(self) -> None:
        if self.first_token_at is None:
            self.first_token_at = time.monotonic()

    def mark_done(self) -> None:
        self.done_at = time.monotonic()


@runtime_checkable
class Provider(Protocol):
    name: str  # "openai:gpt-6.1-terra"
    supports_images: bool
    supports_audio_in: bool

    def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        """Yield text deltas. Implemented as `async def ... yield`."""
        ...
