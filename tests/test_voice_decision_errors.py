"""A failed decision after successful transcription is different from a negative answer."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from letitcook import audio, cli
from letitcook.act.quartz import DryRunBackend
from letitcook.brain import RunResult
from letitcook.config import Config
from letitcook.decide import Answer
from letitcook.decide.fake import FakeDecider
from letitcook.providers.fake import FakeProvider
from letitcook.telemetry import read_run

from test_voice_local import _fake_capture


def answer(probability):
    return [Answer("addressed_to_agent", "predicate", probability=probability)]


def run_file(tmp_path, monkeypatch, *decisions):
    _fake_capture(monkeypatch)
    path = tmp_path / "request.wav"
    # 300 ms of voiced PCM and enough silence for the VAD to close each utterance.
    speech = b"\x00\x20" * 4800 + bytes(19200)
    audio.write_wav(path, speech * len(decisions) or bytes(19200), 16_000)
    chunks = audio.wav_chunks
    monkeypatch.setattr(audio, "wav_chunks", lambda path, realtime: chunks(path, realtime=False))
    decide = AsyncMock(side_effect=decisions)
    monkeypatch.setattr("letitcook.decide.get_decider", lambda *args: SimpleNamespace(decide=decide))
    store, log = Mock(), Mock()
    monkeypatch.setattr("letitcook.tasks.TaskStore", store)
    monkeypatch.setattr("letitcook.telemetry.Telemetry", log)
    run = AsyncMock(return_value=RunResult(status="done"))
    monkeypatch.setattr("letitcook.brain.Brain.run", run)
    cfg = Config(
        provider="fake:demo",
        decider="fake",
        stt="fake:private-transcript",
        data_dir=str(tmp_path),
        runs_dir=str(tmp_path / "runs"),
    )
    args = cli.build_parser().parse_args(["run", "--accept-whole-screen", "--voice-file", str(path), "--no-tap"])
    code = asyncio.run(cli._run_async(args, cfg))
    log.return_value.close.assert_called_once_with()
    store.return_value.close.assert_called_once_with()
    assert decide.await_count == len(decisions)
    return code, run


@pytest.mark.parametrize(
    "decisions",
    [(RuntimeError("private-provider-detail"),), ([],), (answer(None),), (TimeoutError(), answer(0.0))],
    ids=["exception", "empty", "unscored", "followed-by-background-speech"],
)
def test_failed_decision_is_reported_without_speech_or_provider_details(tmp_path, monkeypatch, capsys, decisions):
    code, run = run_file(tmp_path, monkeypatch, *decisions)
    out = capsys.readouterr().out
    assert code == 3, out
    run.assert_not_awaited()
    assert "voice decision failed" in out and "--decider" in out
    assert "no utterance addressed" not in out and "speech-to-text failed" not in out
    assert "task:" not in out and "private-transcript" not in out and "private-provider-detail" not in out


@pytest.mark.parametrize("decisions", [(), (answer(0.0),)])
def test_silence_and_background_speech_are_still_no_request(tmp_path, monkeypatch, capsys, decisions):
    code, run = run_file(tmp_path, monkeypatch, *decisions)
    out = capsys.readouterr().out
    assert code == 1, out
    run.assert_not_awaited()
    assert "no utterance addressed" in out and "voice decision failed" not in out


def test_later_addressed_speech_can_still_start_a_task(tmp_path, monkeypatch, capsys):
    transcribe = AsyncMock(side_effect=["private-transcript", "next request"])
    monkeypatch.setattr(audio, "make_stt", lambda *args: SimpleNamespace(name="fake", transcribe=transcribe))
    code, run = run_file(tmp_path, monkeypatch, TimeoutError(), answer(1.0))
    out = capsys.readouterr().out
    assert code == 0, out
    run.assert_awaited_once_with("next request")
    assert "voice decision failed" not in out and "private-transcript" not in out


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("wrong", ["name", "kind", "extra", "absent", "none", "bool", "nan", "high", "low"])
def test_speech_accepts_only_complete_predicate_answers(wrong, partial):
    answers = answer(0.97)
    if partial:
        answers.append(Answer("intent_complete", "predicate", probability=0.95))
    if wrong == "extra":
        answers += answer(1)
    elif wrong == "absent":
        answers.pop()
    elif wrong == "name":
        answers[-1].name = "unrelated"
    elif wrong == "kind":
        answers[-1].kind = "score"
    else:
        answers[-1].probability = {"bool": True, "none": None, "nan": float("nan"), "high": 2, "low": -1}[wrong]
    judge = SimpleNamespace(decide=AsyncMock(return_value=answers))
    pipe = audio.VoicePipeline(None, judge)
    assert asyncio.run(pipe._addressed("open the notes window", partial=partial))[0] is None


@pytest.mark.parametrize("spoken", ["open notes instead", "we talked about this"])
def test_live_cli_waits_for_the_whole_request_before_acting(monkeypatch, spoken):
    async def run():
        complete = False
        transcripts, finals = [], []

        async def transcribe(*args):
            transcripts.append(complete)
            return spoken if complete else "click the first button"

        async def mic():
            nonlocal complete
            yield b"\x00\x20" * 2400, 16_000
            yield b"\x00\x20" * 2400, 16_000
            await asyncio.sleep(0.01)
            complete = True
            yield bytes(24000), 16_000

        async def decide(questions, *, text):
            return [Answer(q.name, q.kind, probability=float(text != "we talked about this")) for q in questions]

        monkeypatch.setattr(audio, "mic_chunks", mic)
        monkeypatch.setattr(audio, "make_stt", lambda *_: SimpleNamespace(name="fake", transcribe=transcribe))
        brain = SimpleNamespace(add_utterance=finals.append)
        cfg = Config(stt="fake", partial_every_s=0)
        args = SimpleNamespace(live=True, voice_file=None)
        request = await cli._voice_start(args, cfg, SimpleNamespace(decide=decide), brain, lambda _: None)
        await brain._voice_task
        assert transcripts == [True]
        assert request == (spoken if spoken == "open notes instead" else None)
        assert finals == ([spoken] if request else []) and not getattr(brain, "task_from_partial", False)

    asyncio.run(asyncio.wait_for(run(), 2))


@pytest.mark.parametrize(
    "first, words", [(True, "Stop!"), (False, "停止"), (False, "Cancel"), (True, "Stop the timer")]
)
def test_spoken_stop_can_interrupt_a_silent_planner_without_another_decision(tmp_path, monkeypatch, first, words):
    _fake_capture(monkeypatch)
    recorder, spoken = DryRunBackend(), iter([words] if first else ["open notes", words])
    requests, judged = [], []
    normal = words == "Stop the timer"

    async def mic():
        yield b"\x00\x20" * 4800, 16_000
        yield bytes(24000), 16_000
        if not first:
            while not recorder.posted:
                await asyncio.sleep(0)
            yield b"\x00\x20" * 4800, 16_000
            yield bytes(24000), 16_000
        await asyncio.Future()

    async def stream(*args, **kwargs):
        requests.append(True)
        if normal:
            yield 'done "ok"\n'
            return
        yield "hold shift\n"
        await asyncio.Future()

    class Judge(FakeDecider):
        async def decide(self, questions, **kwargs):
            if questions[0].name == "addressed_to_agent":
                judged.append(kwargs["text"])
            return await super().decide(questions, **kwargs)

    monkeypatch.setattr(audio, "mic_chunks", mic)
    monkeypatch.setattr(
        audio, "make_stt", lambda *_: SimpleNamespace(name="fake", transcribe=AsyncMock(side_effect=spoken))
    )
    monkeypatch.setattr("letitcook.decide.get_decider", lambda *_: Judge({"addressed_to_agent": 1, "step_done": 1}))
    monkeypatch.setattr("letitcook.act.backend.make_input_backend", lambda *_: recorder)
    monkeypatch.setattr(FakeProvider, "stream", stream)
    cfg = Config(
        provider="fake", decider="fake", stt="fake", data_dir=str(tmp_path), runs_dir=str(tmp_path), max_seconds=0.4
    )
    args = cli.build_parser().parse_args(["run", "--accept-whole-screen", "--voice", "--no-tap"])
    assert asyncio.run(asyncio.wait_for(cli._run_async(args, cfg), 2)) == (0 if normal else 1)
    assert judged == ([words] if normal else [] if first else ["open notes"])
    assert len(requests) == (0 if first and not normal else 1)
    expected = [] if first else [("key_down", "shift"), ("key_up", "shift")]
    assert [(e.kind, e.key) for e in recorder.posted] == expected
    log = read_run(next(tmp_path.glob("*.jsonl")))
    assert [e["status"] for e in log if e["type"] == "run_done"] == ["done" if normal else "stopped"]
