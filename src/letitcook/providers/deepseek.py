"""DeepSeek Chat Completions (OpenAI format), streamed.

`deepseek:deepseek-flash` always names the newest Flash model, which reads
images. `deepseek-v4-pro` is text only, so it cannot plan from the screen."""

from ..commands import NORM1000
from .openai_compatible import OpenAICompatibleProvider


class DeepSeekProvider(OpenAICompatibleProvider):
    vendor = "deepseek"

    coordinate_space = NORM1000  # DeepSeek Flash misses vertically when asked for pixels.

    def payload(self, messages, images, max_tokens, *, tools=()):
        p = super().payload(messages, images, max_tokens)
        # Thinking is on by default at high effort. It would delay the first
        # command and can use up max_tokens before any command is written.
        p["thinking"] = {"type": "disabled"}
        return p


def create(model: str, config) -> DeepSeekProvider:
    return DeepSeekProvider(model, config.api_key("deepseek"), config.base_url("deepseek"))
