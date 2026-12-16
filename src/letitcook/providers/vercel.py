"""Vercel AI Gateway. Use text commands unless the caller declares tools."""

from __future__ import annotations

import json
import math
from dataclasses import asdict
from typing import Sequence

from ..commands import quote
from .base import ProviderError, ToolSpec
from .openai_compatible import OpenAICompatibleProvider

BASE_URL = "https://ai-gateway.vercel.sh/v1"
KEY_ENV = "AI_GATEWAY_API_KEY"


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _arg(value, kind):
    if kind == "boolean" and type(value) is bool:
        return str(value).lower()
    if kind == "string" and isinstance(value, str):
        return quote(value)
    if kind in ("integer", "number") and type(value) in (int, float):
        if type(value) is int or value.is_integer():
            return str(int(value))
        if kind == "number" and math.isfinite(value):
            return str(value)
    raise ProviderError("Invalid Vercel tool argument")


def tool_call_line(name: str, arguments: str, tools: Sequence[ToolSpec]) -> str:
    """Resolve one complete declared call in schema order, never JSON order."""
    spec = next((t for t in tools if t.name == name), None)
    if spec is None:
        raise ProviderError("Unexpected Vercel tool")
    try:
        args = json.loads(arguments, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ProviderError("Invalid Vercel tool arguments") from None
    props = spec.parameters.get("properties", {})
    required = spec.parameters.get("required", ())
    if not isinstance(args, dict) or not set(required) <= args.keys() <= props.keys():
        raise ProviderError("Unexpected Vercel tool arguments")
    if len(args) == 1 and name == "act" and (key := next(iter(args))) in ("line", "command"):
        line = args[key]
    else:
        line = " ".join([name] + [_arg(args[k], p.get("type")) for k, p in props.items() if k in args])
    if not isinstance(line, str) or line.splitlines() != [line] or not line.strip():
        raise ProviderError("Invalid Vercel tool line")
    return line.strip()


class VercelProvider(OpenAICompatibleProvider):
    vendor = "vercel"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError(f"no Vercel AI Gateway key (set {KEY_ENV})")
        return super().headers()

    async def _chunks(self, payload, tools):
        if tools:
            payload["tools"] = [{"type": "function", "function": asdict(t)} for t in tools]
            for item in payload["tools"]:
                if not item["function"]["parameters"]:
                    item["function"]["parameters"] = {"type": "object", "properties": {}}
            payload["tool_choice"] = "auto"
        calls = {}
        complete = False
        async for delta, finish in self._deltas(payload):
            if complete:
                raise ProviderError("Unexpected Vercel content after tools")
            complete = finish == "tool_calls"
            if text := delta.get("content"):
                yield text
            if not tools:
                continue
            fragments = delta.get("tool_calls", [])
            if not isinstance(fragments, list):
                raise ProviderError("Invalid Vercel tool calls")
            for part in fragments:
                if not isinstance(part, dict) or part.get("type", "function") != "function":
                    raise ProviderError("Invalid Vercel tool call")
                index, fn = part.get("index"), part.get("function")
                if type(index) is not int or index < 0 or not isinstance(fn, dict):
                    raise ProviderError("Invalid Vercel tool fragment")
                slot = calls.setdefault(index, {"name": "", "arguments": ""})
                for field in slot:
                    fragment = fn.get(field, "")
                    if not isinstance(fragment, str):
                        raise ProviderError("Invalid Vercel tool fragment")
                    slot[field] += fragment
        if calls:
            if not complete or sorted(calls) != list(range(len(calls))):
                raise ProviderError("Incomplete Vercel tool calls")
            # Validate the full batch before yielding even the first command.
            lines = [tool_call_line(**calls[i], tools=tools) for i in range(len(calls))]
            yield "\n" + "\n".join(lines) + "\n"


def create(model: str, config) -> VercelProvider:
    return VercelProvider(model, config.api_key("vercel"), config.base_url("vercel") or BASE_URL)
