"""The CLI can post no input and still collect real pixels. Review that separately."""

import asyncio
import io
import os
import stat
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from letitcook import cli
from letitcook.capture import displays
from letitcook.config import Config
from letitcook.safety import sharing
from letitcook.types import DisplayGeometry
from test_voice_local import _fake_capture

SCREEN = DisplayGeometry(7, 0, 0, 1440, 900)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    cfg = Config(provider="ollama:tiny", decider="local", stt="off", data_dir=str(tmp_path), runs_dir=str(tmp_path))
    monkeypatch.setattr(cli, "load_config", lambda *_: cfg)
    monkeypatch.delenv("LET_IT_COOK_OLLAMA_BASE_URL", raising=False)
    return cfg


def approve(cfg, display=SCREEN, voice=False, file=None, accept=False):
    args = SimpleNamespace(voice_file=file, voice=voice, accept_whole_screen=accept)
    return asyncio.run(sharing.approve_screen(args, cfg, display, cfg.decider))


def prompt(monkeypatch, answer):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    reader = AsyncMock(return_value=answer)
    monkeypatch.setattr(sharing, "read_answer", reader)
    return reader


@pytest.mark.parametrize("flags", [[], ["--quiet", "--no-confirm"], ["--live", "--yes-live"], ["--voice"]])
def test_run_refuses_piped_approval_before_capture_model_or_logging(cfg, monkeypatch, tmp_path, capsys, flags):
    cfg.stt = "fake:secret"
    monkeypatch.setattr(sys, "stdin", io.StringIO("remember\n"))
    monkeypatch.setattr(displays, "pick_display", lambda _: SCREEN)
    for target in (
        "providers.get_provider",
        "capture.backends.make_backend",
        "telemetry.Telemetry",
        "audio.mic_chunks",
    ):
        monkeypatch.setattr("letitcook." + target, lambda *args: pytest.fail("started before approval"))
    assert cli.main(["run", "--text", "private draft", *flags]) == 2
    text = capsys.readouterr().out
    assert "whole display" in text and "Ollama / tiny (on this Mac)" in text and "--accept-whole-screen" in text
    assert "private" not in text.lower().replace("private mode", "") and "secret" not in text
    assert not list(tmp_path.iterdir())


def test_remember_only_the_reviewed_setup(cfg, monkeypatch, tmp_path):
    reader = prompt(monkeypatch, "remember")
    cfg.base_urls["ollama"] = "https://box.example:4443/team?token=secret"
    assert approve(cfg)
    file = tmp_path / "cli-sharing"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600 and file.stat().st_size == 32
    assert b"secret" not in file.read_bytes()
    reader.return_value = ""
    assert approve(cfg)
    reader.assert_awaited_once()
    for other in ("https://box.example:4443/team2?token=secret", "https://box.example/team", "https://else.example"):
        assert not approve(replace(cfg, base_urls={"ollama": other}))
    assert not approve(replace(cfg, provider="ollama:tiny:cloud"))
    assert not approve(replace(cfg, decider="structured:ollama:tiny"))
    assert not approve(replace(cfg, exclude_bundle_ids=["example.app"]))
    assert not approve(cfg, replace(SCREEN, display_id=8))
    assert not approve(replace(cfg, stt="fake:private"), voice=True)
    assert approve(cfg)


def test_review_separates_screen_cloud_checker_and_audio(cfg, monkeypatch, capsys):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "example-value")
    cfg.decider = "structured:ollama:guard-cloud"
    cfg.provider = "codex:default"
    cfg.stt = "deepseek:asr"
    cfg.base_urls["ollama"] = "https://models.example/private/path?token=secret"
    assert approve(cfg, file="/private/voice.wav", accept=True)
    report = capsys.readouterr().out
    assert "OpenAI via Codex" in report and "cloud relay" in report and "models.example" in report
    assert "Audio file → DeepSeek" in report and "Microphone" not in report
    assert all(value not in report for value in ("private", "secret", "example-value"))
    assert approve(cfg, accept=True)
    assert "DeepSeek" not in capsys.readouterr().out


def test_stale_review_and_one_run_decisions_never_persist(cfg, monkeypatch, tmp_path):
    reader = prompt(monkeypatch, "share")
    assert approve(cfg) and approve(cfg, accept=True)
    reader.assert_awaited_once()

    async def change_address(_):
        monkeypatch.setenv("LET_IT_COOK_OLLAMA_BASE_URL", "https://other.example")
        return "remember"

    reader.side_effect = change_address
    assert not approve(cfg)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("unsafe", ["symlink", "hardlink", "mode", "oversized", "fifo", "directory"])
def test_an_untrusted_file_cannot_approve_sharing(cfg, monkeypatch, tmp_path, unsafe):
    reader = prompt(monkeypatch, "remember")
    assert approve(cfg)
    file = tmp_path / "cli-sharing"
    other = tmp_path / "other"
    file.rename(other)
    if unsafe == "symlink":
        file.symlink_to(other)
    elif unsafe == "hardlink":
        file.hardlink_to(other)
    elif unsafe == "mode":
        other.rename(file)
        file.chmod(0o644)
    elif unsafe == "oversized":
        file.write_bytes(other.read_bytes() + b"x")
        file.chmod(0o600)
    elif unsafe == "fifo":
        os.mkfifo(file)
    else:
        file.mkdir()
    reader.return_value = "no"
    assert not approve(cfg)


def test_unavailable_display_is_never_replaced_by_a_different_one(monkeypatch):
    monkeypatch.setattr(displays, "desktop_active", lambda: True)
    monkeypatch.setattr(displays, "list_displays", lambda: [SCREEN])
    for index in (-1, 2):
        with pytest.raises(ValueError, match="display unavailable"):
            displays.pick_display(index)


def test_switching_displays_before_capture_cancels_the_run(cfg, monkeypatch, capsys):
    _fake_capture(monkeypatch)
    cfg.provider = "fake:demo"
    screens = iter([SCREEN, replace(SCREEN, display_id=8)])
    monkeypatch.setattr(displays, "pick_display", lambda _: next(screens))
    monkeypatch.setattr("letitcook.capture.capturer.Capturer.start", lambda _: pytest.fail("wrong screen"))
    assert cli.main(["run", "--text", "sample", "--accept-whole-screen"]) == 2
    assert "display changed" in capsys.readouterr().out


def test_permission_failure_keeps_the_old_choice_and_removes_staging(cfg, monkeypatch, tmp_path, capsys):
    prompt(monkeypatch, "remember")
    assert approve(cfg)
    file = tmp_path / "cli-sharing"
    saved = file.read_bytes()
    monkeypatch.setattr(os, "replace", Mock(side_effect=PermissionError("private-path")))
    assert approve(replace(cfg, provider="fake:demo"))
    text = capsys.readouterr().out
    assert "this run only" in text and "private-path" not in text
    assert file.read_bytes() == saved and list(tmp_path.iterdir()) == [file]


def test_one_run_flag_leaves_endpoint_and_voice_values_out_of_the_log(cfg, monkeypatch, tmp_path, capsys):
    _fake_capture(monkeypatch)
    cfg.provider = "fake:demo"
    cfg.stt = "fake:private-recording"
    cfg.base_urls["ollama"] = "https://box.example/private?token=private-token"
    cfg.dexter_url = "wss://example.com/private-route"
    cfg.allowed_providers = ["private-list"]
    assert cli.main(["run", "--text", "demo", "--no-tap", "--accept-whole-screen"]) == 0
    assert not (tmp_path / "cli-sharing").exists()
    output = capsys.readouterr().out + next(tmp_path.glob("*.jsonl")).read_text()
    for value in ("private-recording", "private-token", "box.example", "private-route", "private-list"):
        assert value not in output
