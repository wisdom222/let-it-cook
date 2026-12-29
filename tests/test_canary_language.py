"""Use the configured language for each utterance, including on a warm model."""

import asyncio
import sys
from unittest.mock import MagicMock

import pytest

from letitcook.audio import local_speech
from letitcook.audio.stt import make_stt
from letitcook.config import Config

CANARY = "canary:180m-flash"
PCM = b"\x00\x10\x00\xf0" * 1600  # 200 ms of varying PCM16


@pytest.fixture
def runtime(monkeypatch):
    # A long enough wave for the recognizer, without the optional ONNX dependencies.
    numpy = MagicMock()
    wave = numpy.frombuffer.return_value.astype.return_value.__truediv__.return_value
    wave.__len__.return_value = len(PCM) // 2
    asr = MagicMock()
    asr.load_model.return_value.recognize.return_value = "test"
    monkeypatch.setitem(sys.modules, "numpy", numpy)
    monkeypatch.setitem(sys.modules, "onnx_asr", asr)
    monkeypatch.setitem(sys.modules, "onnxruntime", MagicMock())
    monkeypatch.setattr(local_speech, "_model", None)
    monkeypatch.setattr(local_speech, "problem", lambda _: None)
    monkeypatch.setenv("LET_IT_COOK_SPEECH_LANGUAGE", "en")
    return asr


def recognize(spec, code):
    stt = make_stt(spec, Config(stt_language=code))
    return asyncio.run(stt.transcribe(PCM, local_speech.RATE))


def test_invalid_recording_never_loads_or_evicts_a_model(runtime):
    local_speech._run(CANARY, None)
    for pcm in (bytes(6400), PCM[:1600], PCM[:-1], b"\x00\x10" * 3200):
        assert local_speech._run("whisper:small", pcm) == ""
    assert recognize(CANARY, "es") == "test"
    assert runtime.load_model.call_count == runtime.load_model.return_value.recognize.call_count == 1


@pytest.mark.parametrize(
    "code,expected", [("fr-FR", "fr"), ("ES", "es"), ("de_DE", "de"), ("auto", "en"), ("ja", "en")]
)
def test_canary_uses_supported_language_or_system_default(runtime, code, expected):
    assert recognize(CANARY, code) == "test"
    assert runtime.load_model.return_value.recognize.call_args.kwargs["language"] == expected


def test_preloaded_model_does_not_keep_another_requests_language(runtime):
    local_speech._run(CANARY, None)
    for code in ("fr", "es", "", "fr"):
        recognize(CANARY, code)
    assert runtime.load_model.call_count == 1
    calls = runtime.load_model.return_value.recognize.call_args_list
    assert [call.kwargs["language"] for call in calls] == ["fr", "es", "en", "fr"]


def test_sensevoice_shares_the_loaded_model_but_not_its_language(runtime, monkeypatch):
    recognizer = MagicMock()
    monkeypatch.setattr(local_speech, "SenseVoice", recognizer)
    for code in ("zh-Hans", "en", "yue", "auto"):
        recognize("sensevoice:small", code)
    calls = recognizer.return_value.recognize.call_args_list
    assert recognizer.call_count == 1
    assert [call.kwargs.get("language") for call in calls] == ["zh", "en", "yue", None]


def test_parakeet_always_detects_language(runtime):
    recognize("parakeet:v3", "fr")
    assert "language" not in runtime.load_model.return_value.recognize.call_args.kwargs


@pytest.mark.parametrize("spec", ["whisper:small", "whisper:turbo"])
def test_whisper_respects_language_per_utterance(runtime, spec):
    for code in ("zh-CN", "auto", "fr", ""):
        recognize(spec, code)
    assert runtime.load_model.call_count == 1
    calls = runtime.load_model.return_value.recognize.call_args_list
    assert [call.kwargs.get("language") for call in calls] == ["zh", None, "fr", None]
