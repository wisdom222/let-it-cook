"""Google Gemini `streamGenerateContent` (SSE) over httpx."""

from __future__ import annotations

import re
from typing import AsyncIterator, Sequence

from ..redact import redact_provider_text
from ._http import sse_json
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec


def default_thinking(model: str) -> dict | None:
    """Lowest-latency thinking setting for a control loop.

    Gemini 2.x Flash takes `thinkingBudget: 0`; Gemini 3.x Flash (except 3.8)
    uses `thinkingLevel: minimal`; Gemini 4 models and `gemini-3.8-flash`
    reject `minimal` and support `low` as their lowest level. Gemini 2/3 Pro
    models keep defaults.
    """
    m = re.search(r"gemini-(\d+)(?:\.(\d+))?", model)
    major = int(m.group(1)) if m else 2
    minor = int(m.group(2)) if m and m.group(2) is not None else 0
    if major >= 4:
        if any(tag in model for tag in ("live", "image", "tts", "embedding", "decision")):
            return None
        return {"thinkingLevel": "low"}
    if "flash" not in model:
        return None
    if major < 3:
        return {"thinkingBudget": 0}
    if major == 3 and minor >= 8:
        return {"thinkingLevel": "low"}
    return {"thinkingLevel": "minimal"}


def _conversation(messages, images, *, camel=False):
    system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
    contents: list[dict] = []
    for m in messages:
        if m.role == "system":
            continue
        role = "model" if m.role == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": m.content}]})
    if images:
        if not contents or contents[-1]["role"] != "user":
            contents.append({"role": "user", "parts": []})
        data, mime = ("inlineData", "mimeType") if camel else ("inline_data", "mime_type")
        parts = [{data: {mime: f.mime, "data": f.b64()}} for f in images]
        contents[-1]["parts"] = parts + contents[-1]["parts"]
    return system, contents


def build_payload(messages: list[Message], images: Sequence[Frame], max_tokens: int, thinking: dict | None) -> dict:
    system, contents = _conversation(messages, images)
    gen: dict = {"maxOutputTokens": max_tokens, "temperature": 0.2}
    if thinking:
        gen["thinkingConfig"] = dict(thinking)
    payload: dict = {"contents": contents, "generationConfig": gen}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    return payload


def _drop_thinking_for_retry(payload: dict, exc: ProviderError) -> bool:
    """Retry a bad request once, reusing the frames encoded for this turn."""
    # Only the prefix comes from the HTTP status. The error body or an SSE
    # error on a successful response can also mention "HTTP 400".
    if not str(exc).startswith("HTTP 400 from "):
        return False
    return payload["generationConfig"].pop("thinkingConfig", None) is not None


class GeminiProvider:
    supports_images = True
    supports_audio_in = True  # via inline audio parts; the MVP streams text only
    # Gemini writes points on a 0-1000 grid whatever the prompt asks; the brain
    # converts them to the frame's pixels (commands.grid_to_frame).
    coordinate_space = "norm1000"

    def __init__(self, model: str, api_key: str | None, base_url: str, thinking: dict | None | str = "auto"):
        self.model = model.removeprefix("models/")
        self.name = f"gemini:{self.model}"
        self._key = api_key
        self.base_url = base_url
        # Flash models think by default; for a control loop latency matters more.
        self.thinking = default_thinking(self.model) if thinking == "auto" else thinking
        self.timing = StreamTiming()

    def _payload(self, messages, images, tools, max_tokens):
        return build_payload(messages, images, max_tokens, self.thinking)

    async def _parts(self, payload):
        url = f"{self.base_url}/models/{self.model}:streamGenerateContent?alt=sse"
        headers = {"x-goog-api-key": self._key, "content-type": "application/json"}
        async for event in sse_json(url, headers=headers, payload=payload, timing=self.timing, base_url=self.base_url):
            if "error" in event:
                err = event["error"] if isinstance(event["error"], dict) else {}
                status = err.get("status") or err.get("code") or "unknown"
                detail = err.get("message") if "tools" not in payload else None
                message = str(status) + (f": {detail}" if detail else "")
                raise ProviderError("Gemini error: " + redact_provider_text(message, (self._key,))[:240])
            usage = event.get("usageMetadata")
            if isinstance(usage, dict):
                if usage.get("promptTokenCount") is not None:
                    self.timing.input_tokens = usage["promptTokenCount"]
                if usage.get("candidatesTokenCount") is not None:
                    self.timing.output_tokens = usage["candidatesTokenCount"]
            # Alternatives are independent answers, never more steps of the same plan.
            candidates = event.get("candidates", [])
            if not isinstance(candidates, list) or not all(isinstance(c, dict) for c in candidates):
                raise ProviderError("Invalid Gemini candidates")
            for i, candidate in enumerate(candidates):
                if candidate.get("index", i) != 0:
                    continue
                content = candidate.get("content", {})
                parts = content.get("parts", []) if isinstance(content, dict) else None
                if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
                    raise ProviderError("Invalid Gemini content")
                for part in parts:
                    if not part.get("thought"):
                        yield part
                break

    async def _chunks(self, parts, images):
        async for part in parts:
            if isinstance(text := part.get("text"), str) and text:
                yield text

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        if not self._key:
            raise ProviderError("no Gemini API key (set GEMINI_API_KEY)")
        payload = self._payload(messages, images, tools, max_tokens)
        for retry in (False, True):
            self.timing = StreamTiming()
            yielded = False
            try:
                async for chunk in self._chunks(self._parts(payload), images):
                    self.timing.mark_token()
                    # Never retry after emitting output. A blank retry alone
                    # does not establish that the fallback works.
                    yielded = yielded or not retry or not chunk.isspace()
                    yield chunk
            except ProviderError as exc:
                if not retry and not yielded and _drop_thinking_for_retry(payload, exc):
                    continue
                raise
            if retry and yielded:
                self.thinking = None
            self.timing.mark_done()
            return


def create(model: str, config) -> GeminiProvider:
    return GeminiProvider(model, config.api_key("gemini"), config.base_url("gemini"))
