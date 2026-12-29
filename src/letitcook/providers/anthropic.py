"""Anthropic Messages API (streaming SSE) over httpx."""

from __future__ import annotations

from typing import Sequence

from ._http import SSEProvider, sse_json
from .base import Frame, Message, ProviderError, ReplyCut

API_VERSION = "2023-06-01"


def cache_instructions(text: str) -> list[dict]:
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def build_payload(model: str, messages: list[Message], images: Sequence[Frame], max_tokens: int) -> dict:
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    convo: list[dict] = []
    for m in messages:
        if m.role == "system":
            continue
        convo.append({"role": m.role, "content": [{"type": "text", "text": m.content}]})
    if images:
        if not convo or convo[-1]["role"] != "user":
            convo.append({"role": "user", "content": []})
        blocks = [
            {"type": "image", "source": {"type": "base64", "media_type": f.mime, "data": f.b64()}} for f in images
        ]
        # Images before the text of the last user turn, as Anthropic recommends.
        convo[-1]["content"] = blocks + convo[-1]["content"]
    payload = {"model": model, "max_tokens": max_tokens, "messages": convo, "stream": True}
    if system:
        payload["system"] = system
    return payload


class AnthropicProvider(SSEProvider):
    vendor = "anthropic"

    def payload(self, messages, images, max_tokens, *, tools=()):
        body = build_payload(self.model, messages, images, max_tokens)
        if self.fixed_instructions(messages, tools):
            body["system"] = cache_instructions(body["system"])
        return body

    async def _chunks(self, payload, images, tools):
        headers = {"x-api-key": self._key, "anthropic-version": API_VERSION, "content-type": "application/json"}
        async for ev in sse_json(
            f"{self.base_url}/messages",
            headers=headers,
            payload=payload,
            timing=self.timing,
            base_url=self.base_url,
            terminal="message_stop",
        ):
            kind = ev.get("type")
            if kind == "content_block_delta":
                delta = ev.get("delta")
                if not isinstance(delta, dict):
                    raise ProviderError("Anthropic sent an invalid content block delta")
                if delta.get("type") != "text_delta":
                    continue
                text = delta.get("text")
                if not isinstance(text, str):
                    raise ProviderError("Anthropic sent an invalid content block delta")
                if text:
                    yield text
            elif kind == "message_start":
                self.timing.tokens(ev.get("message", {}).get("usage"))
            elif kind == "message_delta":
                self.timing.tokens(ev.get("usage"))
                delta = ev.get("delta", {})
                if not isinstance(delta, dict):
                    raise ProviderError("Invalid Anthropic message delta")
                reason = delta.get("stop_reason")
                if reason == "max_tokens":
                    raise ReplyCut("Anthropic reply was incomplete")
                if reason not in (None, "end_turn"):
                    raise ProviderError("Anthropic reply was incomplete")
            elif kind == "error":
                raise ProviderError(f"Anthropic error: {ev.get('error', {}).get('type', 'unknown')}")
            elif kind == "message_stop":
                return
        raise ProviderError("Anthropic stream ended before message_stop")


def create(model: str, config) -> AnthropicProvider:
    return AnthropicProvider(model, config.api_key("anthropic"), config.base_url("anthropic"))
