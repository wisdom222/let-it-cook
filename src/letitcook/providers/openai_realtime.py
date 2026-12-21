"""One explicit turn per WebSocket. Audio chunks are raw mono PCM16LE at 24 kHz."""

import asyncio
import base64
import json
from urllib.parse import urlencode

from ._ws import connect
from .base import ProviderError, StreamTiming, require_key
from .openai_responses import function_tools, image_part

PCM_RATE = 24_000


def realtime_url(base_url: str, model: str) -> str:
    if base_url.startswith(("https://", "http://")):
        base_url = "ws" + base_url[4:]
    return base_url + "/realtime?" + urlencode({"model": model})


def message(text=None, *, role="user", frame=None, **fields):
    content = []
    if text is not None:
        content.append({"type": "output_text" if role == "assistant" else "input_text", "text": text})
    if frame is not None:
        content.append(image_part(frame))
    item = {"type": "message", "role": role, "content": content, **fields}
    return {"type": "conversation.item.create", "item": item}


def audio_input(chunk):
    return {"type": "input_audio_buffer.append", "audio": base64.b64encode(chunk).decode("ascii")}


def session_update(*, turn_detection=None, speak=False, transcribe=None, **fields):
    audio = {"format": {"type": "audio/pcm", "rate": PCM_RATE}, "turn_detection": turn_detection}
    if transcribe:
        audio["transcription"] = {"model": transcribe}
    session = {
        "type": "realtime",
        "output_modalities": ["audio" if speak else "text"],
        "audio": {"input": audio},
        **fields,
    }
    return {"type": "session.update", "session": session}


class OpenAIRealtime:
    supports_images = True
    supports_audio_in = True

    def __init__(
        self,
        model="gpt-realtime-2.1",
        *,
        api_key=None,
        base_url="https://api.openai.com/v1",
    ):
        self.model = model
        self.name = f"openai-realtime:{model}"
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800, audio=None):
        """Supply a finite async iterable of PCM chunks via audio to stream an utterance."""
        self.timing = StreamTiming()
        key = require_key("openai", self.api_key)
        url = realtime_url(self.base_url, self.model)
        async with connect(url, additional_headers={"Authorization": f"Bearer {key}"}) as ws:
            self.timing.mark_headers()

            async def send(payload):
                await ws.send(json.dumps(payload))

            session = {"max_output_tokens": max_tokens}
            if tools:
                session["tools"] = function_tools(tools)
            instructions = [m.content for m in messages if m.role in ("system", "developer")]
            if instructions:
                session["instructions"] = "\n".join(instructions)
            await send(session_update(**session))
            for m in messages:
                if m.role not in ("system", "developer"):
                    await send(message(m.content, role=m.role))
            for frame in images:
                await send(message(frame=frame))
            appended = False
            if audio is not None:
                async for chunk in audio:
                    if chunk:
                        await send(audio_input(chunk))
                        appended = True
            if appended:
                await send({"type": "input_audio_buffer.commit"})
            await send({"type": "response.create"})
            while True:
                # asyncio.timeout around the read only (never the yield), not
                # wait_for: on Python 3.11 wait_for drops a cancel that lands
                # as a message arrives.
                async with asyncio.timeout(60):
                    raw = await ws.recv()
                event = json.loads(raw)
                if event["type"] == "response.output_text.delta":
                    self.timing.mark_token()
                    yield event["delta"]
                elif event["type"] == "error":
                    raise ProviderError(f"Realtime error: {event['error'].get('code')}")
                elif event["type"] == "response.done":
                    self.timing.mark_done()
                    status = event["response"]["status"]
                    if status != "completed":
                        raise ProviderError(f"Realtime response: {status}")
                    return


def create(model, config):
    return OpenAIRealtime(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
    )
