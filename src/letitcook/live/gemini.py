"""Gemini Live backend for the always-on session (default: gemini-4-live).

Audio and video go in through `realtimeInput`, function calls come back as
`toolCall` and are answered with `toolResponse`. Built on
`providers.gemini_live.GeminiLiveSession`, which handles the 1 fps video cap,
context window compression (past the 2-minute audio+video cap) and session
resumption (past the 10-minute socket cap and the 120 s idle close).
"""

from __future__ import annotations

import base64
import re
from typing import Any, AsyncIterator, Sequence

from ..providers.gemini_live import (
    DEFAULT_BASE_URL,
    GeminiLiveSession,
    LiveSessionConfig,
    ProviderError,
    output_parts,
    turn_complete,
)
from ..types import Frame, ToolSpec
from .base import LiveEvent, Usage, resample_pcm16

_INPUT_LIMIT = 4096  # characters per utterance, independent of the 400-character caption


def _offset(packet, name):
    """Compare protobuf duration strings at nanosecond precision."""
    value = packet.get(name + "Offset") or packet.get(name + "_offset")
    if isinstance(value, str) and (m := re.fullmatch(r"([0-9]{1,12})(?:\.([0-9]{1,9}))?s", value)):
        return int(m[1] + (m[2] or "").ljust(9, "0"))


class _Utterance:
    """Only an explicit final or matching audio times can close a sentence."""

    def __init__(self, start=None):
        self.start = start
        self.end = self.through = None
        self.text = ""
        self.complete = False

    def ended(self, activity):
        if self.complete:
            return
        self.end = _offset(activity, "audio")
        if self.end and self.end == self.through:
            return self._finish(self.end)

    def read(self, tx):
        offset = _offset(tx, "end")
        if offset is not None and self.start is not None and offset <= self.start:
            return  # a previous utterance arrived late
        part = tx.get("text", "")
        if self.complete and part == "":
            return  # repeated final marker
        self.complete = False
        marker = tx.get("finished")
        self.through = offset if marker is None else None
        final = marker is True or (self.end and self.end == self.through)
        # The last packet may contain one syllable, the whole sentence or no text.
        if self.text is not None and isinstance(part, str):
            prefix = "" if (final or self.through) and part.startswith(self.text) else self.text
            self.text = prefix + part if len(prefix) + len(part) <= _INPUT_LIMIT else None
        else:
            self.text = None  # never classify a truncated suffix as a new request or a stop
        if final:
            return self._finish(offset)
        return LiveEvent("transcript_in", text=part if self.text is not None else "")

    def _finish(self, offset):
        event = LiveEvent("transcript_in", text=self.text or "", final=True)
        self.text = ""
        self.complete = True
        self.start = offset or self.start
        self.end = self.through = None
        return event


def usage_from(meta: dict[str, Any]) -> Usage:
    """`usageMetadata` -> Usage. Each turn bills the whole context window."""
    u = Usage()

    def counts(section):
        rows = meta.get(section + "TokensDetails")
        return rows or [{"tokenCount": meta.get(section + "TokenCount")}]

    for d in counts("prompt"):
        n = int(d.get("tokenCount") or 0)
        m = d.get("modality")
        if m == "AUDIO":
            u.in_audio += n
        elif m in ("IMAGE", "VIDEO"):
            u.in_image += n
        else:
            u.in_text += n
    for d in counts("response"):
        n = int(d.get("tokenCount") or 0)
        if d.get("modality") == "AUDIO":
            u.out_audio += n
        else:
            u.out_text += n
    u.out_text += int(meta.get("thoughtsTokenCount") or 0)
    return u


class GeminiLiveBackend:
    max_fps = 1.0
    audio_rate = 16_000  # native rate; the API also resamples other rates
    prefers_crops = False  # frames are a video stream: keep them whole
    transcribe = True

    def __init__(
        self,
        model: str = "gemini-4-live",
        *,
        api_key: str | None,
        base_url: str = DEFAULT_BASE_URL,
        silence_ms: int | None = 300,
        proactive_video: bool = False,
        thinking_level: str | None = None,
        media_resolution: str | None = "MEDIA_RESOLUTION_LOW",
    ):
        if not api_key:
            raise ProviderError("no Gemini API key (set GEMINI_API_KEY)")
        self.model = model.removeprefix("models/")
        self.name = f"gemini-live:{self.model}"
        self._key = api_key
        self.base_url = base_url
        self.config = LiveSessionConfig(
            input_audio_transcription=self.transcribe,
            silence_duration_ms=silence_ms,
            proactive_video=proactive_video,
            thinking_level=thinking_level,
            media_resolution=media_resolution,
            max_reconnects=1_000_000,
        )
        self.session: GeminiLiveSession | None = None

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        self.session = GeminiLiveSession(
            model=self.model,
            api_key=self._key,
            base_url=self.base_url,
            config=self.config,
            system_instruction=system,
            tools=tools,
        )
        await self.session.connect()

    @property
    def idle_s(self) -> float:
        s = self.session
        if s is None or s.last_send_at is None:
            return 0.0
        return s._clock() - s.last_send_at

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        chunk = resample_pcm16(pcm, rate, self.audio_rate)
        await self.session.send_audio(chunk, sample_rate=self.audio_rate)

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        return await self.session.send_frame(frame, wait=False)

    async def send_text(self, text: str) -> None:
        await self.session.send_text(text)

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        await self.session.send_tool_response([{"id": call_id, "name": name, "response": result}])

    async def events(self) -> AsyncIterator[LiveEvent]:
        s = self.session
        user = _Utterance()
        while True:
            try:
                msg = await s.recv_message()
            except ProviderError as exc:
                yield LiveEvent("error", text=str(exc))
                yield LiveEvent("closed")
                return
            if "error" in msg:
                err = msg["error"]
                yield LiveEvent("error", text=str(err.get("status") or err.get("code") or "error"))
                continue
            # A single packet can include the tail of an interrupted turn.
            # Cancel before yielding any transcript, then admit only fresh calls.
            sc = msg.get("serverContent") or msg.get("server_content")
            interrupted = isinstance(sc, dict) and sc.get("interrupted")
            va = msg.get("voiceActivity") or msg.get("voice_activity")
            started = isinstance(va, dict) and va.get("type") == "ACTIVITY_START"
            call = msg.get("toolCall")
            calls = (call.get("functionCalls") or []) if isinstance(call, dict) else []
            cancel = msg.get("toolCallCancellation") or msg.get("tool_call_cancellation")
            ids = [str(i) for i in (cancel.get("ids") or [])] if isinstance(cancel, dict) else []
            if interrupted or started:
                ids.extend(str(fc["id"]) for fc in calls if fc.get("id"))
                calls = []
            if ids:
                yield LiveEvent("tool_cancel", args={"ids": ids})
            if interrupted:
                yield LiveEvent("interrupted")
            if isinstance(va, dict) and va.get("type") in ("ACTIVITY_START", "ACTIVITY_END"):
                if started:
                    user = _Utterance(_offset(va, "audio"))
                yield LiveEvent("activity", active=started)
                if not started and (event := user.ended(va)):
                    yield event
            if isinstance(sc, dict):
                tx = sc.get("inputTranscription") or sc.get("input_transcription")
                if isinstance(tx, dict) and (event := user.read(tx)):
                    yield event
                if not (interrupted or started):
                    for kind, data in output_parts(sc):
                        if kind == "text":
                            yield LiveEvent("transcript_out", text=data)
                        else:
                            yield LiveEvent("audio_out", audio=base64.b64decode(data))
                if turn_complete(sc):
                    yield LiveEvent("turn_complete")
            for fc in calls:
                cid = str(fc.get("id", ""))
                if cid not in ids:
                    yield LiveEvent("tool_call", call_id=cid, name=fc.get("name", ""), args=fc.get("args") or {})
            meta = msg.get("usageMetadata") or msg.get("usage_metadata")
            if isinstance(meta, dict):
                yield LiveEvent("usage", usage=usage_from(meta))

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()


def create(model: str, config, **kw) -> GeminiLiveBackend:
    return GeminiLiveBackend(
        model or "gemini-4-live",
        api_key=config.api_key("gemini"),
        base_url=config.base_url("gemini") or DEFAULT_BASE_URL,
        **kw,
    )
