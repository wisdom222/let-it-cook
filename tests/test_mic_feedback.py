"""A microphone stays open after an utterance, even when recognition fails."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from letitcook import audio, cli
from letitcook.config import Config
from letitcook.decide import Answer

SPEECH = "private speech"


def judged(p):
    return [Answer("addressed_to_agent", "predicate", probability=p)]


def outage():
    return RuntimeError("STT HTTP 503: private details")


@pytest.mark.parametrize(
    "transcripts, decisions, warnings",
    [
        ([outage(), outage()], [], ["--stt"]),
        ([SPEECH, SPEECH], [RuntimeError("private details"), []], ["--decider"]),
        ([SPEECH, SPEECH], [[], []], ["--decider"]),
        ([outage(), SPEECH], [[]], ["--stt", "--decider"]),
        ([SPEECH, SPEECH], [judged(0), judged(0)], []),
        (["", ""], [], []),
    ],
    ids=["transcription", "decision", "missing-decision", "both", "background", "empty"],
)
def test_mic_reports_failure_before_retry_and_keeps_listening(monkeypatch, transcripts, decisions, warnings):
    async def run():
        log, finals, snapshots = [], [], []
        closed = asyncio.Event()

        async def mic():
            try:
                for _ in range(3):
                    yield b"\x00\x20" * 4800, 16_000
                    yield bytes(16000), 16_000
                    snapshots.append([line for line in log if "failed" in line])
                await asyncio.Future()  # No end of file to trigger a diagnostic.
            finally:
                closed.set()

        transcribe = AsyncMock(side_effect=[*transcripts, "open notes"])
        decide = AsyncMock(side_effect=[*decisions, judged(1)])
        monkeypatch.setattr(audio, "mic_chunks", mic)
        monkeypatch.setattr(audio, "make_stt", lambda *_: SimpleNamespace(name="fake", transcribe=transcribe))
        brain = SimpleNamespace(add_utterance=finals.append)
        args = SimpleNamespace(voice_file=None)
        cfg = Config(stt="fake", partial_every_s=60)
        try:
            request = await cli._voice_start(args, cfg, SimpleNamespace(decide=decide), brain, log.append)
            assert request == "open notes" and finals == [request]
            assert "private" not in "\n".join(log)
            first, second = snapshots[:2]
            assert first == second[:1]  # Warn before the next utterance arrives.
            assert len(second) == len(warnings)
            for flag, line in zip(warnings, second):
                assert flag in line and "still listening" in line.lower()
                if flag == "--stt":
                    assert "HTTP 503" in line
        finally:
            brain._voice_task.cancel()
            await asyncio.gather(brain._voice_task, return_exceptions=True)
        assert closed.is_set()

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize("issue", ["overflow", "frames", "short", "empty", "backlog", "ended", "ok"])
def test_microphone_never_delivers_the_rest_of_a_damaged_command(monkeypatch, issue):
    from letitcook.capture import displays

    monkeypatch.setattr(displays, "require_desktop", lambda: None)
    closed = []
    pcm = b"\x00\x20" * 480

    class Input:
        def __init__(self, *, callback, **options):
            self.callback = callback
            self.finish = options.get("finished_callback", lambda: None)

        def __enter__(self):
            if issue == "ended":
                self.finish()
                return
            self.callback(pcm, 480, None, False)
            chunk = {"short": pcm[:-1], "empty": b""}.get(issue, pcm)
            self.callback(chunk, 481 if issue == "frames" else 480, None, issue == "overflow")
            for _ in range(500 if issue == "backlog" else 1):
                self.callback(pcm, 480, None, False)

        def __exit__(self, *args):
            closed.append(True)

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(RawInputStream=Input))

    async def run():
        mic = audio.mic_chunks()
        try:
            if issue == "ok":
                for _ in range(3):
                    assert await anext(mic) == (pcm, 16000)
            else:
                with pytest.raises(RuntimeError, match="cut out"):
                    await anext(mic)
        finally:
            await mic.aclose()

    asyncio.run(asyncio.wait_for(run(), 1))
    assert closed == [True]


@pytest.mark.parametrize("last", ["不要大开日历", "Press 7 no wait", "disconnect"])
def test_acting_cli_waits_for_a_clear_request_and_stops_on_a_later_correction_or_gap(monkeypatch, last):
    async def mic():
        for _ in range(2 if last == "disconnect" else 3):
            yield b"\x00\x20" * 4800, 16000
            yield bytes(16000), 16000
        if last == "disconnect":
            raise RuntimeError("Audio cut out")

    async def run():
        finals, stops, log = [], [], []
        stt = AsyncMock(side_effect=["别开信息", "open notes", last])
        monkeypatch.setattr(audio, "mic_chunks", mic)
        monkeypatch.setattr(audio, "make_stt", lambda *_: SimpleNamespace(name="fake", transcribe=stt))
        brain = SimpleNamespace(add_utterance=finals.append)
        args = SimpleNamespace(live=True, voice_file=None)
        request = await cli._voice_start(args, Config(stt="fake"), None, brain, log.append, stops.append)
        await brain._voice_task
        assert request == "open notes" and finals == [request] and not brain.task_from_partial
        assert len(stops) == 1 and "别开信息" not in str(log)
        assert "Please repeat just the final request." in log

    asyncio.run(asyncio.wait_for(run(), 2))
