"""Local speech service lifecycle. Use real pipes and a test-only recognizer."""

import asyncio
from pathlib import Path

import pytest

from letitcook.audio import local_speech as speech, worker

MODEL = "sensevoice:small"
OTHER = "whisper:small"


@pytest.fixture
def stub(tmp_path, monkeypatch):
    script = tmp_path / "test model.py"
    script.write_text(
        f"""
import os, sys, time
from pathlib import Path
sys.path.insert(0, {str(Path(worker.__file__).resolve().parents[2])!r})
from letitcook.audio.worker import _serve, _SIZE, _TEXT
assert sys.flags.isolated and sys.dont_write_bytecode
assert not ({{"OPENAI_API_KEY", "LET_IT_COOK_OWNER_TOKEN", "LET_IT_COOK_WS_TOKEN", "PYTHONPATH"}} & os.environ.keys())
assert os.environ["LET_IT_COOK_MODELS_DIR"] == {str(tmp_path.resolve())!r}
assert os.environ["LET_IT_COOK_SPEECH_LANGUAGE"] == "zh"
out = sys.stdout.buffer
class TestModel:
    def transcribe(self, pcm, rate, hint):
        if pcm.startswith(b"late"):
            Path(__file__).with_suffix(".busy").touch()
            time.sleep(0.045)
        if pcm == b"wait":
            Path(__file__).with_suffix(".busy").touch()
            time.sleep(20)
        if pcm == b"fail":
            raise RuntimeError("private voice content")
        if pcm == b"long":
            out.write(_SIZE.pack(_TEXT + 1))
            out.flush()
            time.sleep(20)
        if pcm == b"half":
            out.write(_SIZE.pack(8) + b"ab")
            sys.exit()
        if pcm == b"utf8":
            out.write(_SIZE.pack(1) + bytes([255]))
            sys.exit()
        return f"听到/{{sys.argv[1]}}/{{hint}}/{{rate}}/{{len(pcm)}}"
_serve(TestModel(), sys.stdin.buffer, out)
"""
    )
    for key in ("OPENAI_API_KEY", "LET_IT_COOK_OWNER_TOKEN", "LET_IT_COOK_WS_TOKEN", "PYTHONPATH"):
        monkeypatch.setenv(key, "test-only")
    monkeypatch.setenv("LET_IT_COOK_MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("LET_IT_COOK_SPEECH_LANGUAGE", "zh")
    monkeypatch.setattr(worker, "__file__", str(script))
    monkeypatch.setattr(speech, "problem", lambda _: None)
    monkeypatch.setattr(speech, "_run", lambda *a: pytest.fail("in-process model in service"))
    return script.with_suffix(".busy")


def test_service_reuses_one_isolated_model_and_reaps_it_on_change_and_exit(stub):
    async def run():
        async with worker.server_speech(MODEL) as service:
            await speech.LocalTranscription(MODEL).warm()
            first = service.proc
            requests = [(code, 64 << i) for i, code in enumerate(("", "en", "zh", "yue") * 3)]
            texts = await asyncio.gather(
                *(speech.LocalTranscription(MODEL, code).transcribe(bytes(n), 24000) for code, n in requests)
            )
            assert texts == [f"听到/{MODEL}/{code}/24000/{n}" for code, n in requests]
            assert service.proc is first
            await speech.LocalTranscription(OTHER).warm()
            second = service.proc
            assert first.returncode is not None and second is not first
        assert second.returncode is not None and speech._service.get() is None
        with pytest.raises(speech.LocalSpeechError):
            await service.run(MODEL)

    asyncio.run(run())


def test_idle_weights_are_released_and_the_first_packet_reloads_without_waiting_for_release(stub, monkeypatch):
    from letitcook.config import Config
    from letitcook.server.session import HEADER, Session

    async def run():
        monkeypatch.setattr(worker, "_IDLE_S", 0.03)
        async with worker.server_speech(MODEL) as service:
            await speech.LocalTranscription(MODEL).warm()
            first = service.proc
            await asyncio.wait_for(first.wait(), 2)
            assert service.proc is None
            monkeypatch.setattr(worker, "_IDLE_S", 60)
            session = Session(Config(stt=MODEL, stt_early="off", provider="fake:demo"))
            with pytest.raises(ValueError):
                session.media(HEADER.pack(2, 0.1, 1) + b"x")
            session.drop_audio()
            session.media(HEADER.pack(4, 0.1, 1) + b"OK")
            assert service.warming.done() and service.proc is None
            session.media(HEADER.pack(2, 0.1, 1) + b"OK")
            loading = service.warming
            session.media(HEADER.pack(2, 0.2, 2) + b"OK")
            assert service.warming is loading and not loading.done()
            await asyncio.wait_for(loading, 3)
            second = service.proc
            assert second is not None and second is not first
            assert await service.run(MODEL, bytes(session.audio)) == f"听到/{MODEL}//24000/4"
            assert service.proc is second
        assert second.returncode is not None

    asyncio.run(run())


def test_idle_deadline_never_terminates_an_in_flight_utterance(stub, monkeypatch):
    async def run():
        monkeypatch.setattr(worker, "_IDLE_S", 0.01)
        async with worker.server_speech("off") as service:
            await service.run(MODEL)
            proc = service.proc
            assert await service.run(MODEL, b"late") == f"听到/{MODEL}//24000/4"
            assert service.proc is proc
            await asyncio.wait_for(proc.wait(), 2)
            assert service.proc is None

    asyncio.run(run())


def test_only_local_models_warm_and_concurrent_recordings_share_one_load(stub):
    async def run():
        async with worker.server_speech("off") as service:
            for spec in ("off", "fake:demo", "openai:whisper-1", "local:whisper"):
                worker.prepare_speech(spec)
            assert not service.warming and not service.proc
            worker.prepare_speech(MODEL)
            loading = service.warming
            worker.prepare_speech(MODEL)
            assert service.warming is loading
            await loading
            proc, idle = service.proc, service.idle
            worker.prepare_speech(MODEL)
            await service.warming
            assert service.proc is proc and service.idle is not idle and idle.cancelled()
        assert proc.returncode is not None

    asyncio.run(run())


@pytest.mark.parametrize("data", [b"fail", b"half", b"long", b"wait", b"utf8"])
def test_unavailable_or_invalid_worker_never_supplies_a_partial_reply(stub, monkeypatch, data):
    from letitcook.audio.stt import can_retry_locally
    from letitcook.config import Config

    async def run():
        async with worker.server_speech("off") as service:
            assert service.proc is None
            recognizer = speech.LocalTranscription(MODEL)
            await recognizer.warm()
            proc = service.proc
            if data == b"wait":
                monkeypatch.setattr(worker, "_TIMEOUT", 0.1)
            with pytest.raises(RuntimeError) as exc:
                await recognizer.transcribe(data, 24000)
            assert "private" not in str(exc.value)
            assert not can_retry_locally(Config(stt=MODEL), exc.value)
            assert proc.returncode is not None and service.proc is None
            monkeypatch.setattr(worker, "_TIMEOUT", 5)
            assert await recognizer.transcribe(b"OK", 24000) == f"听到/{MODEL}//24000/2"

    asyncio.run(run())


def test_unavailable_model_can_still_use_an_installed_alternative(stub, monkeypatch):
    from letitcook.audio.stt import can_retry_locally
    from letitcook.config import Config

    async def run():
        monkeypatch.setattr(speech, "problem", lambda _: "Not installed")
        async with worker.server_speech(MODEL) as service:
            with pytest.raises(speech.LocalSpeechError, match="Not installed") as exc:
                await speech.LocalTranscription(MODEL).transcribe(b"OK", 24000)
            assert can_retry_locally(Config(stt=MODEL), exc.value)
            assert service.proc is None

    asyncio.run(run())


def test_cancel_a_busy_recording_and_keep_the_queued_one(stub):
    async def run():
        async with worker.server_speech(MODEL) as service:
            recognizer = speech.LocalTranscription(MODEL, "zh")
            busy = asyncio.create_task(recognizer.transcribe(b"wait", 24000))
            async with asyncio.timeout(5):
                while not stub.exists():
                    await asyncio.sleep(0.01)
            first = service.proc
            queued = asyncio.create_task(recognizer.transcribe(b"OK", 24000))
            busy.cancel()
            with pytest.raises(asyncio.CancelledError):
                await busy
            assert first.returncode is not None
            assert await queued == f"听到/{MODEL}/zh/24000/2"

    asyncio.run(run())


def test_quick_correction_drops_the_old_words_but_keeps_the_warm_model(stub):
    from letitcook.audio.early import EarlyTranscriber

    async def run():
        async with worker.server_speech(MODEL) as service:
            recognizer = speech.LocalTranscription(MODEL)
            early = EarlyTranscriber(recognizer, 24000)
            prefix = b"late" * 720 + bytes(14400)
            early.feed(prefix, prefix)
            async with asyncio.timeout(5):
                while not stub.exists():
                    await asyncio.sleep(0.005)
            first = service.proc
            correction = b"OK" * 1440
            early.feed(correction, prefix + correction)
            assert await early.take(final=True) is None
            assert early.stats.discarded == 1 and early.stats.used == 0
            assert await recognizer.transcribe(prefix + correction, 24000) == f"听到/{MODEL}//24000/20160"
            assert service.proc is first

    asyncio.run(run())


def test_close_during_startup_prevents_a_late_model_launch(stub, monkeypatch):
    async def run():
        starting, release = asyncio.Event(), asyncio.Event()

        async def check(*args):
            starting.set()
            await release.wait()

        monkeypatch.setattr(worker.asyncio, "to_thread", check)
        async with worker.server_speech("off") as service:
            future = asyncio.create_task(speech.LocalTranscription(MODEL).warm())
            await asyncio.wait_for(starting.wait(), 3)
        release.set()
        (result,) = await asyncio.gather(future, return_exceptions=True)
        try:
            assert isinstance(result, (asyncio.CancelledError, speech.LocalSpeechError))
            assert service.proc is None
        finally:
            await service.stop()

    asyncio.run(run())


def test_stop_during_a_correction_cannot_deliver_the_superseded_request(stub):
    from letitcook.audio.early import EarlyTranscriber

    async def run():
        async with worker.server_speech(MODEL) as service:
            early = EarlyTranscriber(speech.LocalTranscription(MODEL), 24000)
            early._start(b"wait")
            async with asyncio.timeout(5):
                while not stub.exists():
                    await asyncio.sleep(0.005)
            early.feed(b"OK" * 1440, b"wait" + b"OK" * 1440)
            assert early.stats.discarded == 1
            correction = asyncio.create_task(early.take(final=True))
            await asyncio.sleep(0)
            correction.cancel()
            with pytest.raises(asyncio.CancelledError):
                await correction
            assert service.proc is None and early.stats.used == 0

    asyncio.run(run())


def test_only_complete_mac_audio_and_language_hints_reach_the_child(stub):
    async def run():
        async with worker.server_speech("off") as service:
            for args in [
                (b"x", 24000, "en"),
                (b"xx", 16000, ""),
                (b"xx", 24000, "en-US"),
                (bytes(worker.MAX_TALK_BYTES + 2), 24000, "zh"),
            ]:
                with pytest.raises(ValueError):
                    await service.run(MODEL, *args)
            assert service.proc is None
            n = worker.MAX_TALK_BYTES
            assert await service.run(MODEL, bytes(n), 24000, "yue") == f"听到/{MODEL}/yue/24000/{n}"

    asyncio.run(run())


def test_service_connections_share_one_child_until_shutdown(stub, monkeypatch):
    from test_server import HEADER, send, until
    from websockets.asyncio.client import connect
    from ws_test_server import socket_dir

    from letitcook import server
    from letitcook.config import Config

    seen = []

    async def received(self, text, **options):
        seen.append(speech._service.get().proc)
        await self.emit("test.transcript", text=text)

    async def run():
        cfg = Config(provider="fake:demo", stt=MODEL, stt_language="en")
        ready = asyncio.get_running_loop().create_future()
        monkeypatch.setattr(server, "socket_path", lambda port: Path(home) / "control.sock")
        monkeypatch.setattr(server.Session, "start", received)
        monkeypatch.delenv(server.OWNER_TOKEN_ENV, raising=False)
        task = asyncio.create_task(server.serve("127.0.0.1", 0, cfg, ready.set_result))
        try:
            uri = f"ws://127.0.0.1:{await asyncio.wait_for(ready, 5)}/v1/session"
            for n in (120, 240):
                async with connect(uri, proxy=None) as ws:
                    await send(ws, "session.create", modes=["dry-run"])
                    await until(ws, "session.created")
                    await ws.send(HEADER.pack(2, 0.1, 1) + b"OK" * n)
                    await send(ws, "input.audio.end")
                    reply = await until(ws, "test.transcript")
                    assert reply["text"] == f"听到/{MODEL}/en/24000/{2 * n}"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert seen[0] is seen[1] and seen[0].returncode is not None

    with socket_dir() as home:
        asyncio.run(run())
