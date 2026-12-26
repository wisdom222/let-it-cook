"""Audio sources yielding mono PCM16 chunks: WAV files (real-time paced or
fast) and the live microphone (optional `voice` extra)."""

from __future__ import annotations

import array
import asyncio
import os
import wave
from collections import deque
from pathlib import Path
from typing import AsyncIterator, BinaryIO

CHUNK_MS = 30


def _check_rate(rate, channels=1):
    # The byte rate in a PCM WAV header must fit a uint32. Check before opening a file for writing.
    if type(rate) is not int or not 0 < rate * channels * 2 < 2**32:
        raise ValueError("invalid PCM WAV sample rate")


def read_wav(path: str | Path, *, require_mono: bool = False) -> tuple[bytes, int]:
    """Return (mono PCM16LE bytes, sample_rate). Reject incomplete frames before transcription."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("only 16-bit PCM WAV is supported")
        rate = w.getframerate()
        ch = w.getnchannels()
        _check_rate(rate, ch)
        if require_mono and ch != 1:
            raise ValueError("need 16-bit mono WAV")
        frames = w.getnframes()
        data = w.readframes(frames)
        if len(data) != frames * ch * 2:
            raise ValueError("truncated PCM WAV: audio ends before the declared frame count")
        # getnframes() rounds down. A further read stays inside the WAV data chunk.
        if w.readframes(1):
            raise ValueError("truncated PCM WAV: incomplete final frame")
    if ch == 1:
        return data, rate
    samples = array.array("h")
    samples.frombytes(data)
    mono = array.array("h", (sum(samples[i : i + ch]) // ch for i in range(0, len(samples), ch)))
    return mono.tobytes(), rate


def write_wav(path: str | Path | BinaryIO, pcm: bytes, rate: int) -> None:
    _check_rate(rate)
    if len(pcm) % 2:
        raise ValueError("PCM16 audio must contain whole samples")
    with wave.open(str(path) if isinstance(path, os.PathLike) else path, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes(pcm)


def resample(pcm: bytes, src: int, dst: int, *, packet: bool = False) -> bytes:
    """Mono PCM16. Live preserves its rounding and keeps the first sample of short packets."""
    if src == dst or not pcm:
        return pcm
    s = array.array("h")
    s.frombytes(pcm[:-1] if packet and len(pcm) % 2 else pcm)
    n = len(s) * dst // src
    if packet and not n:
        return s[:1].tobytes()
    if src > dst > 0 and src % dst == 0:
        # Every output lands on an input sample. Keep the same floor length.
        step = src // dst
        return s[: n * step : step].tobytes()
    out = array.array("h", [0]) * n
    if 2 * src == 3 * dst:
        # 24 kHz to 16 kHz: each triple yields its first sample and the midpoint
        # of the other two. A trailing pair contributes only its first sample.
        out[::2] = s[:-1:3]
        for i, a, b in zip(range(1, n, 2), s[1::3], s[2::3]):
            out[i] = int((a + b) / 2)  # truncate toward zero, including negative halves
        return out.tobytes()
    ratio = src / dst
    for i in range(n):
        pos = i * ratio if packet else i * src / dst
        j = int(pos)
        frac = pos - j
        a = s[j] if j < len(s) else 0
        b = s[j + 1] if j + 1 < len(s) else a
        out[i] = int(a + (b - a) * frac)
    return out.tobytes()


async def wav_chunks(
    path: str | Path, realtime: bool = True, chunk_ms: int = CHUNK_MS
) -> AsyncIterator[tuple[bytes, int]]:
    # Expand quoted home paths. Keep explicit ./~/ paths literal.
    source = Path(path).expanduser() if str(path).startswith(("~/", "~" + os.sep)) else path
    try:
        pcm, rate = read_wav(source)
    except OSError as exc:
        # Keep the user's spelling in errors so a profile name cannot break redirected output.
        if exc.filename == str(source):
            exc.filename = str(path)
        raise
    if chunk_ms <= 0:
        raise ValueError("chunk duration must be positive")
    step = 2 * max(1, rate * chunk_ms // 1000)
    if realtime:
        now = asyncio.get_running_loop().time
        start = now()
    for i in range(0, len(pcm), step):
        chunk = pcm[i : i + step]
        if realtime:
            # Deliver at the last sample, including time spent in the consumer.
            await asyncio.sleep(max(0, start + (i + len(chunk)) / (2 * rate) - now()))
        yield chunk, rate


async def mic_chunks(rate: int = 16000, chunk_ms: int = CHUNK_MS) -> AsyncIterator[tuple[bytes, int]]:
    """Live microphone via sounddevice (pip install 'letitcook[voice]')."""
    from ..capture.displays import require_desktop

    try:
        import sounddevice as sd
    except ImportError as exc:  # pragma: no cover - optional
        raise RuntimeError("live mic needs the voice extra: pip install 'letitcook[voice]'") from exc
    loop, ready = asyncio.get_running_loop(), asyncio.Event()
    blocksize = rate * chunk_ms // 1000
    # Bound the callback thread too, even while the event loop is blocked.
    pending: deque[bytes] = deque()
    limit = max(1, 5000 // chunk_ms)
    broken = False

    def finished():
        nonlocal broken
        broken = True
        loop.call_soon_threadsafe(ready.set)

    def cb(indata, frames, t, status):
        if broken:
            return
        if status or frames != blocksize or len(indata) != 2 * frames or len(pending) >= limit:
            return finished()
        pending.append(bytes(indata))
        if len(pending) == 1:
            loop.call_soon_threadsafe(ready.set)

    require_desktop()
    with sd.RawInputStream(
        samplerate=rate, channels=1, dtype="int16", blocksize=blocksize, callback=cb, finished_callback=finished
    ):
        while True:
            while not pending and not broken:
                await ready.wait()
                ready.clear()
            require_desktop()
            if broken:
                raise RuntimeError("Audio cut out. Please repeat.")
            yield pending.popleft(), rate
