"""Google Gemini `streamGenerateContent` (SSE) over httpx."""

from __future__ import annotations

import re
from typing import Sequence

from ..config import DEFAULT_BASE_URLS
from ..redact import redact_provider_text
from ._http import SSEProvider, first_choice, sse_json
from .base import Frame, Message, ProviderError, ReplyCut

DEFAULT_BASE_URL = DEFAULT_BASE_URLS["gemini"]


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


def _request(system, generation, *, functions=(), level=None, non_blocking=False, **body):
    """Shared Gemini instructions and functions. Keep any native computerUse tool first."""
    if level:
        generation["thinkingConfig"] = {"thinkingLevel": level}
    body["generationConfig"] = generation
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if functions:
        declarations = []
        for tool in functions:
            item = {"name": tool.name, "description": tool.description}
            if tool.parameters:
                item["parameters"] = tool.parameters
            if non_blocking:
                item["behavior"] = "NON_BLOCKING"
            declarations.append(item)
        body.setdefault("tools", []).append({"functionDeclarations": declarations})
    return body


def build_payload(messages: list[Message], images: Sequence[Frame], max_tokens: int, thinking: dict | None) -> dict:
    system, contents = _conversation(messages, images)
    gen: dict = {"maxOutputTokens": max_tokens, "temperature": 0.2}
    if thinking:
        gen["thinkingConfig"] = dict(thinking)
    return _request(system, gen, contents=contents)


def visible_parts(event: dict):
    """One answer shared by speech, text and computer use."""
    candidate = first_choice(event.get("candidates", []), "Gemini")
    if candidate is None:
        return
    if candidate.get("finishReason") == "MAX_TOKENS":
        raise ReplyCut("Incomplete Gemini answer")
    if candidate.get("finishReason") not in (None, "STOP"):
        raise ProviderError("Incomplete Gemini answer")
    content = candidate.get("content", {})
    parts = content.get("parts", []) if isinstance(content, dict) else None
    if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
        raise ProviderError("Invalid Gemini content")
    for part in parts:
        if not part.get("thought"):
            yield part


class GeminiProvider(SSEProvider):
    vendor = "gemini"
    supports_audio_in = True  # via inline audio parts; the MVP streams text only
    # Gemini writes points on a 0-1000 grid whatever the prompt asks; the brain
    # converts them to the frame's pixels (commands.grid_to_frame).
    coordinate_space = "norm1000"

    def __init__(self, model: str, api_key: str | None, base_url: str, thinking: dict | None | str = "auto"):
        super().__init__(model.removeprefix("models/"), api_key, base_url)
        # Flash models think by default; for a control loop latency matters more.
        self.thinking = default_thinking(self.model) if thinking == "auto" else thinking

    def payload(self, messages, images, max_tokens, *, tools=()):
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
            self.timing.tokens(event.get("usageMetadata"), "promptTokenCount", "candidatesTokenCount")
            for part in visible_parts(event):
                yield part

    async def _chunks(self, payload, images, tools):
        async for part in self._parts(payload):
            if isinstance(text := part.get("text"), str) and text:
                yield text

    def _adapt(self, payload, error):
        return payload["generationConfig"].pop("thinkingConfig", None) is not None

    def _remember_adaptation(self):
        self.thinking = None


def create(model: str, config) -> GeminiProvider:
    return GeminiProvider(model, config.api_key("gemini"), config.base_url("gemini"))
