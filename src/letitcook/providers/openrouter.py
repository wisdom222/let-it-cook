"""OpenRouter: one key, most models. Any model id OpenRouter lists works,
e.g. openrouter:google/gemini-3.1-flash-lite or openrouter:qwen/qwen2.5-vl-72b-instruct."""

from .anthropic import cache_instructions
from .openai_compatible import OpenAICompatibleProvider

# Some models require reasoning. Keep the configured total token cap.
MANDATORY = {"effort": "low", "exclude": True}


class OpenRouterProvider(OpenAICompatibleProvider):
    vendor = "openrouter"
    reasoning_required = False

    def headers(self):
        return super().headers() | {"x-title": "Let it Cook"}

    def payload(self, messages, images, max_tokens, *, tools=()):
        p = super().payload(messages, images, max_tokens)
        if self.model.startswith("anthropic/claude-") and self.fixed_instructions(messages, tools):
            p["messages"][0]["content"] = cache_instructions(messages[0].content)
        p["reasoning"] = MANDATORY.copy() if self.reasoning_required else {"enabled": False}
        p["usage"] = {"include": True}
        return p

    def _adapt(self, payload, error):
        if payload["reasoning"].get("enabled") is False and "reasoning is mandatory" in str(error).lower():
            payload["reasoning"] = MANDATORY.copy()
            return True
        return False

    def _remember_adaptation(self):
        self.reasoning_required = True


def create(model: str, config) -> OpenRouterProvider:
    return OpenRouterProvider(model, config.api_key("openrouter"), config.base_url("openrouter"))
