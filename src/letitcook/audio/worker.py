"""Keep ONNX model loading off the Mac service's interpreter lock."""

import asyncio
import os
import struct
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

if __name__ == "__main__":
    # -I ignores the caller's Python path. Import the app next to this file.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from letitcook.audio import local_speech as speech
from letitcook.audio.utterance import MAX_TALK_BYTES, TALK_RATE

_REQUEST = struct.Struct("!I4p")  # PCM byte count and optional 2-3 letter language
_SIZE = struct.Struct("!I")
_TEXT = 1 << 20
_TIMEOUT = 180
_IDLE_S = 300  # longer than a complete push-to-talk recording
_ENV = ("HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "LET_IT_COOK_SPEECH_LANGUAGE")


def _serve(model, source, reply):
    reply.write(b"R")
    reply.flush()
    while header := source.read(_REQUEST.size):
        n, language = _REQUEST.unpack(header)
        if n > MAX_TALK_BYTES or n % 2:
            return
        pcm = source.read(n)
        if len(pcm) != n:
            return
        text = model.transcribe(pcm, TALK_RATE, language.decode("ascii")).encode()
        if len(text) > _TEXT:
            return
        reply.write(_SIZE.pack(len(text)) + text)
        reply.flush()
        del pcm, text  # Do not hold the last recording while waiting for the next one.


class _Worker:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.proc = None
        self.closed = False
        self.active = None
        self.warming = self.idle = None

    async def _expire(self):
        await asyncio.sleep(_IDLE_S)
        async with self.lock:
            self.idle = None
            await self.stop()

    async def stop(self):
        proc, self.proc = self.proc, None
        if proc:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()

    async def start(self, spec):
        await self.stop()
        if why := await asyncio.to_thread(speech.problem, spec):
            raise speech.LocalSpeechError(why)
        env = {k: os.environ[k] for k in _ENV if k in os.environ}
        env["LET_IT_COOK_MODELS_DIR"] = str(speech.models_root().resolve())
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            __file__,
            spec,
            env=env,
            limit=_TEXT + _SIZE.size,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        if await self.proc.stdout.readexactly(1) != b"R":
            raise ValueError
        self.spec = spec

    async def run(self, spec, pcm=None, rate=TALK_RATE, language=""):
        if pcm is not None and (len(pcm) > MAX_TALK_BYTES or len(pcm) % 2 or rate != TALK_RATE):
            raise ValueError("Invalid Mac recording")
        if language and not (2 <= len(language) <= 3 and language.isascii() and language.isalpha()):
            raise ValueError("Invalid speech language")
        async with self.lock:
            if self.closed or not speech.is_local(spec):
                raise speech.LocalSpeechError("Local speech unavailable")
            if self.idle:
                self.idle.cancel()
            self.active = asyncio.current_task()
            sent = False
            try:
                async with asyncio.timeout(_TIMEOUT):
                    if not self.proc or self.proc.returncode is not None or self.spec != spec:
                        await self.start(spec)
                    if pcm is None:
                        return ""
                    src, dst = self.proc.stdout, self.proc.stdin
                    dst.write(_REQUEST.pack(len(pcm), language.encode("ascii")))
                    sent = True
                    dst.write(pcm)
                    await dst.drain()
                    (n,) = _SIZE.unpack(await src.readexactly(_SIZE.size))
                    if n > _TEXT:
                        raise ValueError
                    return (await src.readexactly(n)).decode()
            except BaseException as exc:
                # A late or partial reply must never become the next request.
                await self.stop()
                if isinstance(exc, (OSError, EOFError, ValueError, struct.error)):
                    # Only a setup failure can trigger an on-device fallback.
                    if sent:
                        raise RuntimeError("Incomplete local speech reply") from None
                    raise speech.LocalSpeechError("Local speech unavailable") from None
                raise
            finally:
                self.active = None
                self.idle = asyncio.create_task(self._expire()) if self.proc and not self.closed else None


def prepare_speech(spec):
    """Overlap a cold load with recording. Never send audio or start a network recognizer."""
    worker = speech._service.get()
    if not worker or worker.closed or worker.active or not speech.is_local(spec):
        return
    if not worker.warming or worker.warming.done():
        worker.warming = asyncio.create_task(worker.run(spec))
        worker.warming.add_done_callback(lambda t: None if t.cancelled() else t.exception())


@asynccontextmanager
async def server_speech(spec):
    """One model across connections, including on-demand offline retries."""
    worker = _Worker()
    token = speech._service.set(worker)
    prepare_speech(spec)
    try:
        yield worker
    finally:
        speech._service.reset(token)
        worker.closed = True
        if worker.active:
            worker.active.cancel()
        if worker.warming:
            await asyncio.gather(worker.warming, return_exceptions=True)
        async with worker.lock:
            if worker.idle:
                worker.idle.cancel()
            await worker.stop()


if __name__ == "__main__":
    out, sys.stdout = sys.stdout.buffer, sys.stderr
    _serve(speech.Model(sys.argv[1]), sys.stdin.buffer, out)
