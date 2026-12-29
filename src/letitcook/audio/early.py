"""Transcribe during a pause to hide recognition time behind push-to-talk
release or VAD hangover. Reuse the result only if the rest stays quiet.
A soft continuation can change the entire instruction.

Auto enables this for on-device models and loopback Whisper. Explicitly
enabling it for cloud recognition can incur a second upload and charge.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field

from .local_speech import _service
from .stt import STT, voice_stays_local
from .utterance import SILENCE_DBFS, heard_speech, window_bytes
from .vad import rms_dbfs

MODES = ("auto", "on", "off")


def check_mode(value) -> str:
    """The stt_early setting, normalized; ValueError with the choices when it is not one."""
    mode = str(value or "auto").strip().lower()
    if mode not in MODES:
        raise ValueError(f"stt_early must be one of {', '.join(MODES)} (got {value!r})")
    return mode


def early_enabled(config) -> bool:
    """Whether `config` asks for early transcription with its speech-to-text."""
    mode = check_mode(getattr(config, "stt_early", "auto"))
    if mode == "off":
        return False
    if mode == "on":
        return True
    try:
        return voice_stays_local(config)
    except Exception:
        return False


@dataclass
class EarlyStats:
    started: int = 0  # early transcriptions begun
    used: int = 0  # ... whose transcript became the answer
    discarded: int = 0  # ... dropped because the speaker went on
    wait_ms: float = 0.0  # last use: how long the end of the recording still waited for the early transcript


@dataclass
class EarlyTranscriber:
    """Watches one recording as it arrives and transcribes it early.

    feed(chunk, audio) after appending `chunk` to `audio` (the whole recording
    so far); take() when the recording ends: the transcript, or None when the
    caller should transcribe the whole recording itself.
    """

    stt: STT | None  # None checks for silence without transcribing until release.
    rate: int
    pause_ms: int = 250
    margin_db: float = 12.0  # above the noise floor counts as voice
    min_db: float = -45.0  # absolute floor for voice
    after_margin_db: float = 6.0  # quiet is at most this far above the floor ...
    after_min_db: float = SILENCE_DBFS  # absolute floor for a continuation
    noise_db: float = -60.0
    stats: EarlyStats = field(default_factory=EarlyStats)
    _heard: bool = False
    _ceiling: float = 0.0  # dBFS of the room when the latest transcript started
    _silent: int = 0  # samples of quiet since the last voiced window
    _valid: bool = False  # only quiet audio arrived after the snapshot
    _task: asyncio.Task | None = None
    _rest: bytes = b""  # an incomplete window carried to the next chunk
    _audible: bool = False

    @property
    def audible(self) -> bool:
        """Only a partial window remains to check on push-to-talk release."""
        return self._audible or rms_dbfs(self._rest) > SILENCE_DBFS

    def _observe(self, window: bytes) -> None:
        db = rms_dbfs(window)
        self._audible |= db > SILENCE_DBFS
        voice = db > max(self.min_db, self.noise_db + self.margin_db)
        sound = db > max(self.after_min_db, self.noise_db + self.after_margin_db)
        if not voice and not (self._heard and sound):
            # A quiet continuation can grow slowly enough to raise its own
            # threshold. Keep adapting below the room level at the pause.
            self.noise_db = min(self._ceiling, 0.95 * self.noise_db + 0.05 * db)
            self._silent += len(window) // 2
            return
        self._heard = True
        self._silent = 0
        if self._valid:
            self._valid = False
            self.stats.discarded += 1

    def feed(self, chunk: bytes, audio: bytes | bytearray | Callable[[], bytes]) -> None:
        """`audio` is the recording so far, or a function returning it: it is
        copied only when an early run starts."""
        if self._audible and self.stt is None:
            return
        data = self._rest + chunk
        step = window_bytes(self.rate)
        whole = len(data) - len(data) % step
        self._rest = data[whole:]
        if self.stt is None:
            self._audible = heard_speech(data[:whole], self.rate)
            return
        for i in range(0, whole, step):
            self._observe(data[i : i + step])
        if (
            self._heard
            and self._silent * 1000 >= self.pause_ms * self.rate
            and not self._valid
            and (self._task is None or self._task.done())
        ):
            self._start(audio() if callable(audio) else bytes(audio))

    def _start(self, pcm: bytes) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no event loop: the caller transcribes at the end as before
        if self._task is not None:
            self.cancel()  # consume a superseded failure before replacing the task
        self._rest = b""  # this snapshot includes the partial window, too
        self._ceiling = self.noise_db
        self._valid = True
        self.stats.started += 1
        self._task = loop.create_task(self.stt.transcribe(pcm, self.rate))

    async def take(self, *, final: bool = False) -> str | None:
        """The early transcript when it covers everything that was said, else None.

        Push-to-talk treats a complete recording as final, including an
        empty result or failure. Only new speech justifies another upload."""
        if self._valid and self._rest:
            self._observe(self._rest)  # the last packet can end mid-window
        task, valid = self._task, self._valid
        self._task, self._valid = None, False
        if task is None:
            return None
        if not valid:
            # A correction can outlive an almost complete local request. Drain
            # that reply briefly to keep the model warm. Stop still cancels it.
            if (worker := _service.get()) and worker.active is task:
                with suppress(TimeoutError):
                    async with asyncio.timeout(0.12):
                        await asyncio.gather(task, return_exceptions=True)
            else:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            return None
        t0 = time.perf_counter()
        try:
            text = await task
        except asyncio.CancelledError:
            raise
        except Exception:
            if final:
                raise
            return None
        if not (text or "").strip():
            return "" if final else None
        self.stats.used += 1
        self.stats.wait_ms = (time.perf_counter() - t0) * 1000
        return text

    def cancel(self) -> None:
        """Drop any early run (the recording was discarded)."""
        task = self._task
        if task is not None:
            if task.done():
                if not task.cancelled():
                    task.exception()  # retrieved: no "never retrieved" warning for a failed run
            else:
                task.cancel()
        self._task, self._valid = None, False
