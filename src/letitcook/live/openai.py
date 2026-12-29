"""OpenAI Realtime backend for the always-on session (gpt-realtime-2.1).

One persistent WebSocket with server VAD (barge-in cancels the reply), audio
in at 24 kHz, screen frames as still `input_image` conversation items, and
function calling. Realtime has no video input, so every frame is a separate
image item that stays in the context: we send changed regions when they are
small and delete old image items so the 128K context does not fill up.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections import deque
from typing import Any, AsyncIterator, Sequence

from websockets.exceptions import ConnectionClosed

from ..providers._ws import LiveSocket, connect
from ..providers.base import ProviderError
from ..providers.openai_realtime import PCM_RATE, audio_input, message, realtime_url, session_update
from ..providers.openai_responses import function_tools
from ..types import Frame, ToolSpec
from .base import LiveEvent, Usage, resample_pcm16


def usage_from(u: dict[str, Any]) -> Usage:
    i = u.get("input_token_details") or {}
    o = u.get("output_token_details") or {}
    out = Usage(
        in_text=int(i.get("text_tokens") or 0),
        in_audio=int(i.get("audio_tokens") or 0),
        in_image=int(i.get("image_tokens") or 0),
        out_text=int(o.get("text_tokens") or 0),
        out_audio=int(o.get("audio_tokens") or 0),
    )
    if not i and u.get("input_tokens"):
        out.in_text = int(u["input_tokens"])
    if not o and u.get("output_tokens"):
        out.out_text = int(u["output_tokens"])
    return out


def _final_text(response, source, speak):
    """A completed message may repair a gap only in its own caption stream."""
    entries = response.get("output")
    if response.get("status") != "completed" or not isinstance(entries, list):
        return ""
    messages = [(i, m) for i, m in enumerate(entries) if isinstance(m, dict) and m.get("type") == "message"]
    if len(messages) != 1:
        return ""
    i, message = messages[0]
    match message:
        case {"role": "assistant", "id": str(key), "status": "completed", "content": [dict(content)]} if key:
            if source is not None and source != (key, i, 0):
                return ""
            if content.get("type") == ("output_audio" if speak else "output_text"):
                text = content.get("transcript" if speak else "text")
                if isinstance(text, str) and text.strip() and not re.search(r"[\ud800-\udfff]", text):
                    return text
    return ""


class OpenAIRealtimeBackend(LiveSocket):
    max_fps = 0.5  # every image is a separate item billed on each reply
    audio_rate = PCM_RATE
    prefers_crops = True
    keep_images = 2
    vendor = "openai"
    function_call_event = "response.output_item.done"

    def __init__(
        self,
        model: str = "gpt-realtime-2.1",
        *,
        api_key: str | None,
        base_url: str = "https://api.openai.com/v1",
        silence_ms: int = 300,
        speak: bool = False,
        transcribe: str | None = "gpt-4o-mini-transcribe",
    ):
        if not api_key:
            raise ProviderError(f"no {self.vendor} API key")
        self.model = model
        self.name = f"{self.vendor}-realtime:{model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.silence_ms = silence_ms
        self.speak = speak
        self.transcribe = transcribe
        self._lock = asyncio.Lock()
        self._images: list[str] = []
        self._crops_since_full = 0
        self._seq = 0
        self.frames_sent = 0
        self.reconnects = 0
        self._interruptions = 0

    def session_update(self, system: str, tools: Sequence[ToolSpec]) -> dict:
        return session_update(
            instructions=system,
            speak=self.speak,
            transcribe=self.transcribe,
            tools=function_tools(tools),
            tool_choice="auto",
            turn_detection={
                "type": "server_vad",
                "silence_duration_ms": self.silence_ms,
                "create_response": True,
                "interrupt_response": True,
            },
        )

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        url = realtime_url(self.base_url, self.model)
        cm = connect(url, additional_headers={"Authorization": f"Bearer {self._key}"}, max_size=16 << 20)
        async with self._setup(cm) as ws:
            await ws.send(json.dumps(self.session_update(system, tools)))
        self._ws = ws
        self._images.clear()
        self._crops_since_full = 0
        self.prefers_crops = False  # no full screen in the new conversation yet

    async def _send(self, payload: dict, *, respond=False) -> None:
        ws, turn = self._ws, self._interruptions
        async with self._lock:
            if ws is None or self._ws is not ws:
                raise ProviderError("Realtime WebSocket is not connected")
            await ws.send(json.dumps(payload))
            if self._ws is not ws:
                raise ProviderError("Realtime session was closed")
            # A barge-in while waiting to send must not restart the old reply.
            if respond and turn == self._interruptions:
                await ws.send('{"type":"response.create"}')

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        chunk = resample_pcm16(pcm, rate, self.audio_rate)
        await self._send(audio_input(chunk))

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        crop = "crop" in frame.meta
        if crop and (not self._images or not self.prefers_crops):
            return False
        self._seq += 1
        item_id = f"img_{self._seq:06d}"
        await self._send(message(note or None, frame=frame, id=item_id))
        # Crops are relative to the previous update. Keep the whole chain
        # from its full screen, then replace it with a fresh full screen.
        rebase = self._crops_since_full > 0 and not crop
        while self._images and (rebase or len(self._images) >= self.keep_images):
            index = -1 if rebase else 0  # retire dependent crops before their base
            await self._send({"type": "conversation.item.delete", "item_id": self._images[index]})
            self._images.pop(index)
        self._images.append(item_id)
        self._crops_since_full = self._crops_since_full + 1 if crop else 0
        self.prefers_crops = self._crops_since_full + 1 < self.keep_images
        self.frames_sent += 1
        return True

    async def send_text(self, text: str) -> None:
        await self._send(message(text), respond=True)

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        await self._send(
            {
                "type": "conversation.item.create",
                "item": {"type": "function_call_output", "call_id": call_id, "output": json.dumps(result)},
            },
            respond=not result.get("interrupted"),
        )

    async def events(self) -> AsyncIterator[LiveEvent]:
        current = utterance = finished = source = None
        caption = "response.output_audio_transcript" if self.speak else "response.output_text"
        closed = deque(maxlen=8)
        ws = self._ws
        while ws is not None and self._ws is ws:
            try:
                raw = await ws.recv()
            except ConnectionClosed as exc:
                if self._ws is not ws:
                    return
                yield LiveEvent("error", text=f"closed ({exc.code})")
                yield LiveEvent("closed")
                return
            if self._ws is not ws:
                return
            ev = json.loads(raw)
            kind = ev.get("type", "")
            rid = ev.get("response_id")
            if rid in closed or (current and rid != current and (rid or kind.startswith("response.output_"))):
                continue  # Once a reply is identified, unscoped output cannot join it.
            item = ev.get("item_id")
            # A late transcript or end cannot finish the current utterance.
            same_input = not utterance or item == utterance
            if item and item == finished and kind.startswith("conversation.item.input_audio_transcription."):
                continue
            if kind == "response.created":
                new = (ev.get("response") or {}).get("id")
                if not isinstance(new, str) or not new or new in closed or new == current:
                    continue
                if current and current not in closed:
                    closed.append(current)
                    yield LiveEvent("interrupted")
                current, source = new, None
                yield LiveEvent("reply_started")
            elif kind.startswith(("response.output_text.", "response.output_audio_transcript.")):
                channel, _, phase = kind.rpartition(".")
                if phase not in ("delta", "done"):
                    continue
                i, j = ev.get("output_index"), ev.get("content_index")
                part = (item, i, j)
                valid = channel == caption and type(i) is int and type(j) is int
                source = part if valid and source in (None, part) else ()  # mixed or incomplete identity
                if phase == "delta" and isinstance(text := ev.get("delta"), str):
                    yield LiveEvent("transcript_out", text=text)
            elif kind == "response.output_audio.delta":
                yield LiveEvent("audio_out", audio=base64.b64decode(ev.get("delta", "")))
            elif kind == "conversation.item.input_audio_transcription.delta" and same_input:
                yield LiveEvent("transcript_in", text=ev.get("delta", ""))
            elif same_input and kind in (
                "conversation.item.input_audio_transcription.completed",
                "conversation.item.input_audio_transcription.failed",
            ):
                finished = item
                words = ev.get("transcript") if kind.endswith(".completed") else ""
                yield LiveEvent("transcript_in", text=words if isinstance(words, str) else "", final=True)
            elif kind == "input_audio_buffer.speech_started":
                if item and item == utterance:
                    continue
                utterance = item
                self._interruptions += 1
                if current and current not in closed:
                    closed.append(current)  # Speech can end before cancellation arrives.
                yield LiveEvent("activity", active=True)
            elif kind == "input_audio_buffer.speech_stopped" and same_input:
                yield LiveEvent("activity", active=False)
            elif kind == self.function_call_event:
                if kind == "response.output_item.done":
                    # The argument stream can end even when the call is interrupted.
                    ev = ev.get("item") or {}
                    if ev.get("type") != "function_call" or ev.get("status") != "completed":
                        continue
                try:
                    args = json.loads(ev.get("arguments") or "{}")
                except ValueError:
                    args = {"_raw": ev.get("arguments")}
                yield LiveEvent("tool_call", call_id=ev.get("call_id", ""), name=ev.get("name", ""), args=args)
            elif kind == "response.done":
                resp = ev.get("response") or {}
                if resp.get("usage"):
                    yield LiveEvent("usage", usage=usage_from(resp["usage"]))
                active = current and current not in closed
                if end := resp.get("id"):
                    stale = end != current and (current is not None or end in closed)
                    if end not in closed:
                        closed.append(end)
                    if stale:
                        continue  # Do not clear a newer reply.
                final = _final_text(resp, source, self.speak) if end and end == current and active else ""
                current = None
                if resp.get("status") in ("cancelled", "incomplete", "failed"):
                    self._interruptions += 1
                    yield LiveEvent("interrupted")
                yield LiveEvent("turn_complete", text=final)
            elif kind == "error":
                err = ev.get("error") or {}
                yield LiveEvent("error", text=str(err.get("code") or err.get("message") or "error"))


def create(model: str, config, **kw) -> OpenAIRealtimeBackend:
    return OpenAIRealtimeBackend(
        model or "gpt-realtime-2.1",
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
        **kw,
    )
