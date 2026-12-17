"""Google Gemini Computer Use provider (`streamGenerateContent` SSE over httpx).

Calls a Gemini computer-use model (default `gemini-4-neon`) with the native
`computerUse` tool enabled for `ENVIRONMENT_DESKTOP`, maps the model's
normalized 0-999 grid coordinates into screenshot pixel space, and streams
Let it Cook line commands as each action arrives.

Unknown or unsupported actions (and blocked/unconfirmed safety decisions)
become `say "..."` lines and are never silently dropped.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ..act.keys import normalize_key
from ..commands import MAX_TYPE_CHARS, MAX_WAIT_MS, quote
from .base import Frame, Message, ToolSpec
from .gemini import GeminiProvider, _conversation

DEFAULT_MODEL = "gemini-4-neon"
DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_ENVIRONMENT = "ENVIRONMENT_DESKTOP"
GRID_SIZE = 1000
DEFAULT_SCROLL_MAGNITUDE = 300

# Extra key aliases emitted by Gemini Computer Use (X11 / Playwright / W3C names)
# mapped into canonical `letitcook.act.keys` names.
_GEMINI_KEY_ALIASES: dict[str, str] = {
    "control_l": "control",
    "control_r": "rightcontrol",
    "ctrl_l": "control",
    "ctrl_r": "rightcontrol",
    "shift_l": "shift",
    "shift_r": "rightshift",
    "alt_l": "option",
    "alt_r": "rightoption",
    "option_l": "option",
    "option_r": "rightoption",
    "super_l": "cmd",
    "super_r": "rightcmd",
    "meta_l": "cmd",
    "meta_r": "rightcmd",
    "command_l": "cmd",
    "command_r": "rightcmd",
    "caps_lock": "capslock",
    "arrow_left": "left",
    "arrow_right": "right",
    "arrow_up": "up",
    "arrow_down": "down",
    "kp_enter": "return",
    "linefeed": "return",
    "prior": "pageup",
    "next": "pagedown",
    "bracketleft": "[",
    "bracketright": "]",
    "apostrophe": "'",
    "grave": "`",
    "audio_raise_volume": "volumeup",
    "audio_lower_volume": "volumedown",
    "audio_mute": "mute",
}


_POINT_ACTIONS = {
    "click": "click {} {}",
    "click_at": "click {} {}",
    "double_click": "double {} {}",
    "triple_click": "click {} {} left x3",
    "right_click": "click {} {} right",
    "middle_click": "click {} {} middle",
    "move": "move {} {}",
    "hover_at": "move {} {}",
}
_KEY_ACTIONS = {"press_key": "press", "key_down": "hold", "key_up": "release"}


def format_say(text: str) -> str:
    cleaned = " ".join(text.strip().split())
    return f"say {quote(cleaned or 'action noted')}"


def denormalize_coord(value: int | float, size: int) -> int:
    """Map a normalized 0-999 coordinate to `[0, size - 1]` screenshot pixels."""
    if size <= 0:
        raise ValueError(f"screenshot dimension must be positive, got {size}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"invalid coordinate: {value!r}")
    clamped = max(0.0, min(float(GRID_SIZE - 1), float(value)))
    px = int((clamped / float(GRID_SIZE)) * size)
    return max(0, min(size - 1, px))


def denormalize_point(x: int | float, y: int | float, width: int, height: int) -> tuple[int, int]:
    """Map a normalized `(x, y)` pair on the 0-999 grid to screenshot pixels."""
    return denormalize_coord(x, width), denormalize_coord(y, height)


def denormalize_magnitude(magnitude: int | float, axis_size: int) -> int:
    """Map a 0-999 scroll magnitude into positive screenshot pixels."""
    if axis_size <= 0:
        raise ValueError(f"axis dimension must be positive, got {axis_size}")
    if isinstance(magnitude, bool) or not isinstance(magnitude, (int, float)) or not math.isfinite(magnitude):
        raise ValueError(f"invalid scroll magnitude: {magnitude!r}")
    clamped = max(0.0, min(float(GRID_SIZE), abs(float(magnitude))))
    return max(1, int(round((clamped / float(GRID_SIZE)) * axis_size)))


def normalize_gemini_key(raw: str) -> str | None:
    """Normalize a Gemini Computer Use key name to `letitcook.act.keys`."""
    if not isinstance(raw, str):
        return None
    if raw == " ":
        return "space"
    token = raw.strip().lower()
    if not token:
        return None
    if token == "delete":
        # X11 / Playwright `Delete` is forward delete; macOS Backspace is `BackSpace`.
        return "forwarddelete"
    return normalize_key(_GEMINI_KEY_ALIASES.get(token, token))


def _extract_xy(
    args: Mapping[str, Any], width: int, height: int, x_key: str = "x", y_key: str = "y"
) -> tuple[int, int] | None:
    if x_key not in args or y_key not in args:
        return None
    try:
        return denormalize_point(args[x_key], args[y_key], width, height)
    except ValueError:
        return None


def _unsupported_say(name: str, detail: str = "") -> str:
    # Keep raw action arguments, URLs and typed values out of spoken diagnostics.
    message = f"Unsupported Gemini action {name or 'unknown'}"
    return format_say(f"{message}. {detail}" if detail else message)


def action_to_lines(
    name: str,
    args: Mapping[str, Any] | None,
    *,
    width: int,
    height: int,
    require_confirmation_blocks: bool = True,
) -> list[str]:
    """Convert one Gemini Computer Use function call into Let it Cook command lines.

    Every returned line conforms to the command grammar and parses
    cleanly with `letitcook.commands.parse_line(..., width=width, height=height)`.
    """
    action = (name or "").strip().lower()
    if not isinstance(args, Mapping):
        return [_unsupported_say(action, "invalid arguments")]
    data = args

    if "safety_decision" in data:
        safety = data["safety_decision"]
        decision = str(safety.get("decision", "")).strip().lower() if isinstance(safety, Mapping) else ""
        if decision == "blocked":
            return [format_say(f"Blocked action {action}")]
        if decision == "require_confirmation":
            if require_confirmation_blocks:
                return [format_say(f"Confirmation required for {action}")]
        elif decision not in ("allowed", "allow", "safe"):
            return [_unsupported_say(action, "unknown safety decision")]

    if action in _POINT_ACTIONS:
        pt = _extract_xy(data, width, height)
        if pt is None:
            return [_unsupported_say(action, "missing or invalid x/y")]
        return [_POINT_ACTIONS[action].format(*pt)]

    if action == "drag_and_drop":
        start = _extract_xy(data, width, height, "start_x", "start_y")
        if start is None:
            start = _extract_xy(data, width, height, "x", "y")
        end = _extract_xy(data, width, height, "end_x", "end_y")
        if end is None:
            end = _extract_xy(data, width, height, "destination_x", "destination_y")
        if start is None or end is None:
            return [_unsupported_say(action, "missing or invalid drag coordinates")]
        return [f"drag {start[0]} {start[1]} {end[0]} {end[1]}"]

    if action in {"scroll", "scroll_at", "scroll_document"}:
        pt = _extract_xy(data, width, height)
        if pt is None:
            if action == "scroll_at" or "x" in data or "y" in data:
                return [_unsupported_say(action, "missing or invalid x/y")]
            pt = denormalize_point(500, 500, width, height)
        direction = str(data.get("direction", "down")).strip().lower()
        raw_mag = data.get("magnitude_in_pixels", data.get("magnitude", DEFAULT_SCROLL_MAGNITUDE))
        try:
            if direction == "down":
                dx, dy = 0, denormalize_magnitude(raw_mag, height)
            elif direction == "up":
                dx, dy = 0, -denormalize_magnitude(raw_mag, height)
            elif direction == "right":
                dx, dy = denormalize_magnitude(raw_mag, width), 0
            elif direction == "left":
                dx, dy = -denormalize_magnitude(raw_mag, width), 0
            else:
                return [_unsupported_say(action, "unknown scroll direction")]
        except ValueError:
            return [_unsupported_say(action, "invalid scroll distance")]
        return [f"scroll {pt[0]} {pt[1]} {dx} {dy}"]

    if action in {"type", "type_text_at"}:
        text = data.get("text")
        if not isinstance(text, str) or not text:
            return [_unsupported_say(action, "empty type text")]
        if any(type(data.get(k, False)) is not bool for k in ("press_enter", "clear_before_typing")):
            return [_unsupported_say(action, "invalid typing option")]
        lines = []
        if action == "type_text_at" or "x" in data or "y" in data:
            pt = _extract_xy(data, width, height)
            if pt is None:
                return [_unsupported_say(action, "invalid x/y for type")]
            lines.append(f"click {pt[0]} {pt[1]}")
        if data.get("clear_before_typing"):
            lines.extend(("press cmd+a", "press delete"))
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        for idx in range(0, len(text), MAX_TYPE_CHARS):
            lines.append("type " + quote(text[idx : idx + MAX_TYPE_CHARS]))
        if data.get("press_enter"):
            lines.append("press return")
        return lines

    if action in _KEY_ACTIONS or action in {"hotkey", "key_combination"}:
        keys = [data.get("key")] if action in _KEY_ACTIONS else data.get("keys")
        if isinstance(keys, str):
            keys = keys[:-2].split("+") + ["plus"] if keys.endswith("++") else keys.split("+")
        if not isinstance(keys, list) or not keys:
            return [_unsupported_say(action, "missing keys")]
        normalized = []
        for key in keys:
            if not (name := normalize_gemini_key(key)):
                return [_unsupported_say(action, "unknown key")]
            normalized.append("plus" if name == "+" else name)
        return [_KEY_ACTIONS.get(action, "press") + " " + "+".join(normalized)]

    if action in {"wait", "wait_5_seconds"}:
        raw_sec = 5 if action == "wait_5_seconds" else data.get("seconds", 1)
        if isinstance(raw_sec, bool) or not isinstance(raw_sec, (int, float)) or not math.isfinite(raw_sec):
            return [_unsupported_say(action, "invalid wait time")]
        ms = round(max(0, min(raw_sec, MAX_WAIT_MS / 1000)) * 1000)
        return [f"wait {ms}"]

    if action in {"mouse_down", "mouse_up"}:
        # Map onto `hold mouse` / `release mouse`, moving first when Gemini gives a point
        # (a move while the button is held becomes a drag in the executor).
        button = str(data.get("button", "left")).strip().lower()
        if action == "mouse_down" and button not in {"left", "right", "middle"}:
            return [_unsupported_say(action, "unknown mouse button")]
        lines = []
        if "x" in data or "y" in data:
            pt = _extract_xy(data, width, height)
            if pt is None:
                return [_unsupported_say(action, "invalid x/y")]
            lines.append(f"move {pt[0]} {pt[1]}")
        lines.append(f"hold mouse {button}" if action == "mouse_down" else "release mouse")
        return lines

    return [_unsupported_say(action)]


def build_payload(
    messages: list[Message],
    images: Sequence[Frame],
    *,
    tools: Sequence[ToolSpec] = (),
    max_tokens: int = 800,
    environment: str = DEFAULT_ENVIRONMENT,
    excluded_predefined_functions: Sequence[str] = (),
    enable_prompt_injection_detection: bool | None = None,
    thinking_level: str | None = None,
) -> dict[str, Any]:
    """Build a `streamGenerateContent` request body with the `computerUse` tool."""
    system, contents = _conversation(messages, images, camel=True)
    if not contents:
        contents.append({"role": "user", "parts": [{"text": "Inspect the screen and choose the next action."}]})

    cu_cfg: dict[str, Any] = {"environment": environment}
    if excluded_predefined_functions:
        cu_cfg["excludedPredefinedFunctions"] = list(excluded_predefined_functions)
    if enable_prompt_injection_detection is not None:
        cu_cfg["enablePromptInjectionDetection"] = bool(enable_prompt_injection_detection)

    request_tools: list[dict[str, Any]] = [{"computerUse": cu_cfg}]
    if tools:
        decls = [
            {
                "name": t.name,
                "description": t.description,
                **({"parameters": t.parameters} if t.parameters else {}),
            }
            for t in tools
        ]
        request_tools.append({"functionDeclarations": decls})

    gen_cfg: dict[str, Any] = {"maxOutputTokens": max_tokens}
    if thinking_level:
        gen_cfg["thinkingConfig"] = {"thinkingLevel": thinking_level}

    payload: dict[str, Any] = {
        "contents": contents,
        "tools": request_tools,
        "generationConfig": gen_cfg,
    }
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    return payload


class GeminiComputerUseProvider(GeminiProvider):
    """Provider that drives a Gemini Computer Use model and emits command lines."""

    supports_images = True
    supports_audio_in = False
    coordinate_space = "pixels"  # denormalizes the 0-999 grid itself before emitting lines

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        *,
        environment: str = DEFAULT_ENVIRONMENT,
        default_width: int = 1280,
        default_height: int = 800,
        excluded_predefined_functions: Sequence[str] = (),
        enable_prompt_injection_detection: bool | None = None,
        thinking_level: str | None = "auto",
        require_confirmation_blocks: bool = True,
    ) -> None:
        super().__init__(model or DEFAULT_MODEL, api_key, (base_url or DEFAULT_BASE_URL).rstrip("/"))
        self.name = f"gemini-computer-use:{self.model}"
        self.environment = environment
        self.default_width = default_width
        self.default_height = default_height
        self.excluded_predefined_functions = tuple(excluded_predefined_functions)
        self.enable_prompt_injection_detection = enable_prompt_injection_detection
        if thinking_level != "auto":
            self.thinking = {"thinkingLevel": thinking_level} if thinking_level else None
        self.require_confirmation_blocks = require_confirmation_blocks

    @property
    def thinking_level(self):
        return (self.thinking or {}).get("thinkingLevel")

    def stream_text(self, messages, *, max_tokens=800, **_):
        # Keep the exact model, endpoint and account. No computerUse declarations or command conversion.
        return GeminiProvider(self.model, self._key, self.base_url).stream(messages, max_tokens=max_tokens)

    def payload(self, messages, images, max_tokens, *, tools=()):
        return build_payload(
            messages,
            images,
            tools=tools,
            max_tokens=max_tokens,
            environment=self.environment,
            excluded_predefined_functions=self.excluded_predefined_functions,
            enable_prompt_injection_detection=self.enable_prompt_injection_detection,
            thinking_level=self.thinking_level,
        )

    async def _chunks(self, payload, images, tools):
        width = images[-1].width if images else self.default_width
        height = images[-1].height if images else self.default_height
        buffer = []

        def flush():
            text = "".join(buffer).strip()
            buffer.clear()
            if text:
                yield format_say(text) + "\n"

        async for part in self._parts(payload):
            call = part.get("functionCall") or part.get("function_call")
            if isinstance(call, Mapping):
                for chunk in flush():
                    yield chunk
                for line in action_to_lines(
                    str(call.get("name", "")),
                    call.get("args"),
                    width=width,
                    height=height,
                    require_confirmation_blocks=self.require_confirmation_blocks,
                ):
                    yield line + "\n"
            elif isinstance(text := part.get("text"), str):
                buffer.append(text)
                if "\n" in text:
                    for chunk in flush():
                        yield chunk
        for chunk in flush():
            yield chunk


def create(model: str, config: Any) -> GeminiComputerUseProvider:
    return GeminiComputerUseProvider(
        model=model or DEFAULT_MODEL,
        api_key=config.api_key("gemini"),
        base_url=config.base_url("gemini") or DEFAULT_BASE_URL,
    )
