"""Provider registry: "vendor:model" -> Provider instance (lazy imports)."""

from __future__ import annotations

import asyncio
import importlib
from contextlib import asynccontextmanager

from ..config import Config, split_spec
from .base import Frame, Message, Provider, ProviderError, StreamTiming, ToolSpec

__all__ = ["get_provider", "VENDORS", "Provider", "Message", "Frame", "ToolSpec", "StreamTiming", "ProviderError"]

# vendor alias -> module name inside letitcook.providers
VENDORS: dict[str, str] = {
    "openai": "openai_responses",
    "openai-responses": "openai_responses",
    "openai-realtime": "openai_realtime",
    "realtime": "openai_realtime",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "gemini": "gemini",
    "google": "gemini",
    "gemini-live": "gemini_live",
    "gemini-computer-use": "gemini_computer_use",
    "openrouter": "openrouter",
    "deepseek": "deepseek",
    "vercel": "vercel",
    "openai-compatible": "openai_compatible",
    "ollama": "openai_compatible",
    "lmstudio": "openai_compatible",
    "vllm": "openai_compatible",
    "chatgpt": "chatgpt",
    "codex": "chatgpt",
    "fake": "fake",
}


def detach(pool):
    """Detach this event loop's entries before awaiting any close."""
    loop = asyncio.get_running_loop()
    return [pool.pop(k) for k in pool.copy() if k[0] is loop]


@asynccontextmanager
async def provider_lifetime():
    """Keep connections warm across Mac sessions until the service or CLI exits."""
    try:
        yield
    finally:
        # Only imported adapters can own connections. Offline commands need neither.
        closing = []
        if http := globals().get("_http"):
            closing.append(http.aclose_all())
        if codex := globals().get("chatgpt"):
            closing.append(codex.close_all())
        await asyncio.gather(*closing)


def get_provider(spec: str, config: Config | None = None) -> Provider:
    config = config or Config()
    vendor, model = split_spec(spec)
    mod_name = VENDORS.get(vendor)
    if mod_name is None:
        raise ValueError(f"unknown provider vendor {vendor!r}; known: {', '.join(sorted(VENDORS))}")
    if not model and vendor not in ("fake", "chatgpt", "codex"):  # chatgpt: = Codex's default model
        raise ValueError(f"provider spec {spec!r} needs a model, e.g. {vendor}:<model>")
    try:
        module = importlib.import_module(f"{__name__}.{mod_name}")
    except ModuleNotFoundError as exc:
        raise ValueError(f"provider {vendor!r} is not available in this build ({exc.name})") from exc
    extra = {"vendor": vendor} if mod_name == "openai_compatible" else {}
    return module.create(model, config, **extra)
