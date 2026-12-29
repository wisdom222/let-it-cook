"""Stream text commands from the OpenAI Responses SSE endpoint."""

import json
import re

from ._http import SSEProvider, _safe_error_text, sse_json
from .base import Frame, ProviderError, ReplyCut


def image_part(frame: Frame):
    return {"type": "input_image", "image_url": frame.data_url()}


def function_tools(tools):
    return [
        {"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters} for t in tools
    ]


def inputs(messages, images):
    items = [{"role": m.role, "content": m.content} for m in messages]
    if images:
        if not items or items[-1]["role"] != "user":
            items.append({"role": "user", "content": ""})
        text = items[-1]["content"]
        parts = [{"type": "input_text", "text": text}] if text else []
        items[-1]["content"] = parts + [image_part(f) for f in images]
    return items


class OpenAIResponses(SSEProvider):
    vendor = "openai"

    def __init__(self, model="gpt-6-luna", *, api_key=None, base_url="https://api.openai.com/v1"):
        super().__init__(model, api_key, base_url)

    def payload(self, messages, images, max_tokens, *, tools=()):
        body = {
            "model": self.model,
            "input": inputs(messages, images),
            "stream": True,
            "store": False,
            "max_output_tokens": max_tokens,
        }
        if self.fixed_instructions(messages, tools) and re.match(r"gpt-(?:6(?:\.\d+)?|5\.[6-9])(?:-|$)", self.model):
            body["prompt_cache_options"] = {"mode": "explicit"}
            body["input"][0]["content"] = [
                {"type": "input_text", "text": messages[0].content, "prompt_cache_breakpoint": {"mode": "explicit"}}
            ]
        if tools:
            body["tools"] = function_tools(tools)
        return body

    async def _chunks(self, body, images, tools):
        key = self._key
        async for event in sse_json(
            f"{self.base_url}/responses",
            headers={"Authorization": f"Bearer {key}"},
            payload=body,
            timing=self.timing,
            base_url=self.base_url,
            terminal="response.completed",
        ):
            kind = event.get("type")
            if kind == "response.output_text.delta":
                text = event.get("delta")
                if not isinstance(text, str):
                    raise ProviderError("Invalid OpenAI text delta")
                if text:
                    yield text
            elif kind == "response.completed":
                response = event.get("response")
                if not isinstance(response, dict) or response.get("status", "completed") != "completed":
                    raise ProviderError("Incomplete OpenAI response")
                self.timing.tokens(response.get("usage"))
                return
            elif kind in ("error", "response.failed", "response.incomplete", "response.refusal.done"):
                if kind == "response.incomplete" and isinstance(response := event.get("response"), dict):
                    details = response.get("incomplete_details")
                    if isinstance(details, dict) and details.get("reason") == "max_output_tokens":
                        raise ReplyCut("OpenAI Responses: response.incomplete")
                raise ProviderError(f"OpenAI Responses: {kind}" + _event_reason(event, key))
        raise ProviderError("Responses stream ended prematurely")


def _event_reason(event: dict, key: str) -> str:
    """ ": <code>: <message>" of an error event, scrubbed, or ""."""
    err = event.get("error")
    if not isinstance(err, dict):
        response = event.get("response")
        err = response.get("error") or response.get("incomplete_details") if isinstance(response, dict) else None
    if not isinstance(err, dict):
        return ""
    text = _safe_error_text(json.dumps({"error": err}).encode(), limit=200, extra=(key,))
    return f": {text}" if text else ""


def create(model, config):
    return OpenAIResponses(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
    )
