"""Push-to-talk errors should say which part failed, even in the 40-character overlay."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from letitcook.audio import local_speech, stt
from letitcook.config import Config
from letitcook.server.session import Session

SPEECH = b"\x00\x10\x00\xf0" * 80
RECOVERY_AUDIO = SPEECH * 15  # 100 ms, the shortest input the local models decode


@pytest.fixture
def session():
    s = Session(Config(stt="openai-compatible:test"))
    s.emit = AsyncMock()
    yield s
    asyncio.run(s.close())


@pytest.mark.parametrize("reply", ["scroll down", "停止", "open Notes, no wait", "[music]", "", None])
def test_mac_retry_uses_the_same_utterance_and_speech_checks(session, monkeypatch, reply):
    session.owner = True
    session.capabilities.add("speech.local")
    session.cfg.stt = "openai:missing"
    session.mode = "background"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(local_speech, "installed", lambda _: False)
    session.start, session.stop = AsyncMock(), AsyncMock()

    async def client(kind, **data):
        if kind != "speech.local" or not data["retry"]:
            return
        assert data == {"request_id": "ptt1", "retry": True}
        for key, text in (("old", "click here"), ("ptt1", reply), ("ptt1", "click here")):
            await session.receive(json.dumps(dict(type="speech.result", data=dict(request_id=key, text=text))))

    session.emit.side_effect = client
    asyncio.run(session.listen(SPEECH, point=(4, 6), request_id="ptt1"))
    session.emit.assert_any_await("speech.local", request_id="ptt1", retry=False)
    assert not session.pending
    if reply == "scroll down":
        session.start.assert_awaited_once_with(reply, user=True, point=(4, 6), spoken_id="ptt1")
    else:
        session.start.assert_not_awaited()
    assert session.stop.await_count == int(reply == "停止")


@pytest.mark.parametrize("owner,enabled", [(False, True), (True, False)])
def test_mac_retry_needs_owner_and_opt_in(session, monkeypatch, owner, enabled):
    session.owner = owner
    if enabled:
        session.capabilities.add("speech.local")
    session.cfg.stt = "openai:missing"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(local_speech, "installed", lambda _: False)
    asyncio.run(session.listen(SPEECH, request_id="ptt1"))
    assert [c.args for c in session.emit.await_args_list] == [("error",)]


@pytest.mark.parametrize("stop", [True, False])
def test_speech_result_on_the_local_socket_cannot_create_another_request(monkeypatch, stop):
    from test_server import HEADER, ack, client, send, until

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(local_speech, "installed", lambda _: False)

    async def run():
        display = dict(id=7, width_pt=64, height_pt=48, origin=[-64, 50], scale=2)
        async with client(capabilities=["speech.local"], displays=[display]) as (ws, s):
            s.cfg.stt = "openai:missing"
            await ws.send(HEADER.pack(2, 0, 1) + SPEECH * 20)
            await ws.send(json.dumps(dict(type="input.audio.end", id="talk", data=dict(pointer=dict(x=-54, y=70)))))
            assert await until(ws, "speech.local") == {"request_id": "talk", "retry": True}
            if stop:
                await send(ws, "computer.input.nack", scope="escape", cmd_ids=[], released=[])
            await send(ws, "speech.result", request_id="talk", text="click")
            assert await until(ws, "speech.local") == {"request_id": "talk", "retry": False}
            if not stop:
                cmd = (await until(ws, "computer.commands"))["cmds"][0]
                assert cmd["line"] == "click 20 40" and cmd["mode"] == "dry-run"
                await ack(ws, cmd)
                await until(ws, "task.updated", state="done")
            await send(ws, "speech.result", request_id="talk", text="click here")
            await send(ws, "input.audio.end")
            await until(ws, "error", code="audio_empty")
            assert not s.pending and not s.turn_busy()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (503, "HTTP 503"),
        (httpx.ReadTimeout("private address"), "timed out"),
        (httpx.ConnectError("private address"), "reach"),
        (httpx.ReadError("private address"), "connection"),
        (RuntimeError("private provider detail"), "Transcription failed"),
    ],
)
def test_transcription_failure_and_retry(session, monkeypatch, failure, reason):
    session.start = AsyncMock()
    replies = iter([failure, 200])

    def respond(request):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply, json={"text": "try again"} if reply == 200 else {"error": "private response"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            monkeypatch.setattr("letitcook.providers._http.client", lambda _: client)
            await session.listen(SPEECH)
            session.start.assert_not_awaited()
            session.emit.assert_awaited_once()
            message = session.emit.await_args.kwargs["message"]
            assert reason in message[:40] and "private" not in message

            await session.listen(SPEECH)
            session.start.assert_awaited_once()
            assert session.start.await_args.args[0] == "try again"

    asyncio.run(run())


def test_on_device_failure_hides_model_details_but_keeps_setup_advice(session):
    session.cfg.stt = "whisper:small"
    for failure, message in (
        (RuntimeError("private path"), "On-device speech failed. Try typing."),
        (local_speech.LocalSpeechError("Download the model"), "Download the model"),
    ):
        session.emit.reset_mock()
        with patch.object(local_speech, "_run", side_effect=failure):
            asyncio.run(session.listen(SPEECH))
        session.emit.assert_awaited_once_with("error", code="audio", message=message)


def test_local_whisper_connection_error_does_not_show_the_address(session, monkeypatch):
    session.cfg.stt = "whisper-local"
    monkeypatch.setenv("LET_IT_COOK_WHISPER_LOCAL_BASE_URL", "http://127.0.0.1:8178/v1")

    def offline(request):
        raise httpx.ConnectError("private address")

    monkeypatch.setattr(
        stt.LocalWhisper, "_client", lambda _: httpx.AsyncClient(transport=httpx.MockTransport(offline))
    )
    asyncio.run(session.listen(SPEECH))
    # #544: names the missing local server (port public #628), still without the address.
    session.emit.assert_awaited_once_with("error", code="audio", message="No local Whisper server. See Settings.")


@pytest.mark.parametrize(
    ("text", "action", "message"),
    [
        ("private", "start", "Speech recognized. Task did not start."),
        ("stop", "stop", "Heard stop. Could not stop the task."),
    ],
)
def test_error_after_transcription_does_not_blame_speech(session, text, action, message):
    session.cfg.stt = f"fake:{text}"
    with patch.object(session, action, side_effect=RuntimeError("HTTP 503 private planner error")) as attempt:
        asyncio.run(session.listen(SPEECH))
        attempt.assert_awaited_once()
    session.emit.assert_awaited_once_with("error", code="audio", message=message)


@pytest.mark.parametrize(
    "language,model",
    [("zh-CN", "sensevoice:small"), ("en", "sensevoice:small"), ("fr", "canary:180m-flash"), ("auto", "whisper:small")],
)
def test_service_outage_uses_one_installed_model_and_keeps_the_point(session, monkeypatch, language, model):
    session.cfg.stt_language = language
    session.start = AsyncMock()
    point = {"x": 30, "y": 60}
    sent = []

    def unavailable(request):
        sent.append(request)
        return httpx.Response(503)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as client:
            monkeypatch.setattr("letitcook.providers._http.client", lambda _: client)
            monkeypatch.setattr(local_speech, "installed", lambda name: name != "parakeet:v3")
            with patch.object(local_speech, "_run", return_value="click here") as local:
                await session.listen(RECOVERY_AUDIO, point=point)
                local.assert_called_once_with(model, RECOVERY_AUDIO, 24000, stt.normalize_language(language))
        assert len(sent) == 1 and session.cfg.stt == "openai-compatible:test"
        session.start.assert_awaited_once_with("click here", user=True, point=point, spoken_id="")

    asyncio.run(run())


@pytest.mark.parametrize("text", ["stop", "open Maps, no wait", "[BLANK_AUDIO]"])
def test_offline_recovery_still_checks_speech_before_acting(session, monkeypatch, text):
    session.cfg.stt = "openai:missing"
    session.cfg.stt_language = "zh"
    session.mode = "background"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(local_speech, "installed", lambda name: name == "sensevoice:small")
    session.stop, session.start = AsyncMock(), AsyncMock()
    with patch.object(local_speech, "_run", return_value=text) as local:
        asyncio.run(session.listen(RECOVERY_AUDIO))
        local.assert_called_once()
    session.start.assert_not_awaited()
    if text == "stop":
        session.stop.assert_awaited_once()
    else:
        assert session.emit.await_args.kwargs["code"] == "audio"


@pytest.mark.parametrize("status,data", [(403, {}), (200, {}), (200, {"text": ""}), (200, {"text": "[music]"})])
def test_rejected_or_empty_transcripts_are_not_reinterpreted(session, monkeypatch, status, data):
    session.owner = True
    session.capabilities.add("speech.local")
    session.request = AsyncMock()

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=data)))
        async with client:
            monkeypatch.setattr("letitcook.providers._http.client", lambda _: client)
            monkeypatch.setattr(local_speech, "installed", lambda _: True)
            with patch.object(local_speech, "_run", return_value="click here") as local:
                await session.listen(SPEECH, request_id="ptt")
                local.assert_not_called()
                session.request.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("status", [503, 200])
def test_failed_or_empty_complete_early_recording_is_not_uploaded_again(session, monkeypatch, status):
    from letitcook.audio.early import EarlyTranscriber
    from test_early_stt import RATE, feed_all, quiet, voiced

    uploads = []

    def respond(request):
        uploads.append(request)
        return httpx.Response(status, json={"text": ""})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            monkeypatch.setattr("letitcook.providers._http.client", lambda _: client)
            monkeypatch.setattr(local_speech, "installed", lambda _: True)
            early = EarlyTranscriber(stt.make_stt(session.cfg.stt, session.cfg), RATE)
            pcm = feed_all(early, voiced(600), quiet(400))
            with patch.object(local_speech, "_run", return_value="stop") as local:
                session.stop = AsyncMock()
                await session.listen(pcm, early)
                assert len(uploads) == 1 and local.call_count == session.stop.await_count == (status == 503)
                if status == 503:
                    assert local.call_args.args[1] == pcm

    asyncio.run(run())


@pytest.mark.parametrize("changed", ["mode", "front", "pause", "bundle", "return", "binding", "instance", "keys"])
def test_late_recognition_cannot_act_on_a_changed_target(session, changed):
    front = dict(frontmost_app="Notes", frontmost_bundle="example.notes", front_revision=1)
    session.state = front.copy()
    session.start = AsyncMock()

    async def report(**changes):
        await session.receive(json.dumps(dict(type="client.state", data=front | changes)))

    async def late(*args):
        if changed == "mode":
            session.mode = "drive" if session.mode != "drive" else "background"
        elif changed == "front":
            session.state["frontmost_app"] = "Mail"
        elif changed == "bundle":
            await report(frontmost_bundle="other.notes")
        elif changed == "instance":
            await report(front_revision=2)
        elif changed == "keys":
            await report(keys_front=False)
        elif changed == "binding":
            session.target_app = "Notes"
        elif changed == "return":
            await report(frontmost_app="Mail")
            await report()
        else:
            session.note_frames_held("paused")
        return "click here"

    session.transcribe = late
    asyncio.run(session.listen(SPEECH))
    session.start.assert_not_awaited()
    assert "Target changed" in session.emit.await_args.kwargs["message"]


@pytest.mark.parametrize("case", ["initial", "background", "stop"])
def test_speech_survives_first_report_private_background_and_stop(session, case):
    session.start, session.stop = AsyncMock(), AsyncMock()
    session.mode = "background"
    if case != "initial":
        session.state["frontmost_app"] = "Mail"
    if case == "background":
        session.target_app = "Notes"

    async def late(*args):
        await session.receive(json.dumps(dict(type="client.state", data={"frontmost_app": "Safari"})))
        return "停止" if case == "stop" else "press space"

    session.transcribe = late
    asyncio.run(session.listen(SPEECH))
    assert session.start.await_count == (case != "stop")
    assert session.stop.await_count == (case == "stop")


def test_speech_binds_before_the_recognition_task_gets_cpu_time(session):
    session.start = AsyncMock()
    session.state["frontmost_app"] = "Notes"
    session.transcribe = AsyncMock(return_value="press space")

    async def run():
        session.audio.extend(SPEECH)
        await session.receive(json.dumps(dict(type="input.audio.end", data={})))
        await session.receive(json.dumps(dict(type="client.state", data={"frontmost_app": "Mail"})))
        await session.transcription
        session.start.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("value", [True, "1", 10**500, float("inf"), float("nan")])
def test_invalid_mac_pointer_does_not_break_transcription(session, value):
    session.transcribe = AsyncMock(return_value="What is this?")
    session.start = AsyncMock()

    async def run():
        session.audio.extend(SPEECH)
        await session.receive(json.dumps(dict(type="input.audio.end", data=dict(pointer=dict(x=value, y=1)))))
        await session.transcription
        assert session.start.await_args.kwargs["point"] is None

    asyncio.run(run())


def test_first_report_followed_by_a_switch_also_revokes_speech(session):
    session.start = AsyncMock()

    async def late(*args):
        for app in ("Notes", "Mail"):
            await session.receive(json.dumps(dict(type="client.state", data={"frontmost_app": app})))
        return "press space"

    session.transcribe = late
    asyncio.run(session.listen(SPEECH))
    session.start.assert_not_awaited()


@pytest.mark.parametrize("value", [True, -1, 2**32, "1", 3.0])
def test_invalid_foreground_revision_is_not_echoed(session, value):
    with pytest.raises(ValueError, match="foreground revision"):
        asyncio.run(session.receive(json.dumps(dict(type="client.state", data={"front_revision": value}))))
    assert not session.state


@pytest.mark.parametrize("value", [0, 1, "true", None])
def test_invalid_key_recipient_is_not_treated_as_a_match(session, value):
    with pytest.raises(ValueError, match="key recipient"):
        asyncio.run(session.receive(json.dumps(dict(type="client.state", data={"keys_front": value}))))
    assert not session.state


def test_front_app_cannot_supply_focus_or_search_confirmation_for_background_keys(session):
    from letitcook import instant

    async def run():
        session.mode = "background"
        state = dict(
            keys_front=False,
            frontmost_app="Safari",
            frontmost_bundle="com.apple.Safari",
            ax_focus=dict(role="AXTextField", title="Search"),
        )
        await session.receive(json.dumps(dict(type="client.state", data=state)))
        assert "ax_focus" not in session.state and "frontmost_bundle" not in session.state
        assert session.state["frontmost_app"] == "Safari"
        session._confirmation = AsyncMock()
        with pytest.raises(instant.InstantError, match="search app"):
            await session.review_search("soup", "type soup into the search field")
        session._confirmation.assert_not_awaited()

    asyncio.run(run())


def test_disabled_silent_and_long_recordings_never_start_a_backup(session, monkeypatch):
    async def run():
        session.owner = True
        session.capabilities.add("speech.local")
        session.request = AsyncMock()
        session.start = AsyncMock()
        session.cfg.stt = "off"
        await session.listen(SPEECH, request_id="ptt")
        session.cfg.stt = "openai:missing"
        await session.listen(bytes(48000), request_id="ptt")
        await session.listen(SPEECH * 3751, request_id="ptt")  # just over 25 seconds
        session.start.assert_not_awaited()
        session.request.assert_not_awaited()

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with patch("letitcook.server.session.local_backup") as backup:
        asyncio.run(run())
        backup.assert_not_called()


@pytest.mark.parametrize("reply", ["", "   ", "[music]", "[静音]", "♪"])
@pytest.mark.parametrize("installed", [False, True])
def test_empty_recovery_preserves_the_original_error_and_never_retries_silence(session, monkeypatch, reply, installed):
    session.owner = True
    session.capabilities.add("speech.local")
    session.cfg.stt = "openai:missing"
    session.start = AsyncMock()
    session.request = AsyncMock(return_value=reply)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(local_speech, "installed", lambda _: installed)
    with patch.object(local_speech, "_run", return_value=reply) as local:
        asyncio.run(session.listen(RECOVERY_AUDIO, request_id="take"))
        assert local.call_count == installed
    assert session.request.await_count == int(not installed)
    session.start.assert_not_awaited()
    session.emit.assert_any_await("speech.local", request_id="take", retry=False)
    message = session.emit.await_args.kwargs["message"]
    assert "OpenAI" in message and len(message) <= 40


def test_failed_backup_preserves_the_primary_error_and_never_tries_a_second_model(session, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(local_speech, "installed", lambda _: True)
    session.cfg.stt = "openai:missing"
    session.cfg.stt_language = "en"
    with patch.object(local_speech, "_run", side_effect=RuntimeError("private path")) as local:
        asyncio.run(session.listen(RECOVERY_AUDIO))
        local.assert_called_once()
    message = session.emit.await_args.kwargs["message"]
    assert "OpenAI" in message and "private" not in message


@pytest.mark.parametrize("kind", ["short", "constant", "edge", "late"])
def test_only_decodable_audio_loads_a_backup(session, monkeypatch, kind):
    pcm = {
        "short": RECOVERY_AUDIO[:-2],
        "constant": b"\x00\x18" * 6000,
        "edge": RECOVERY_AUDIO,
        "late": b"\0\0" * 2400 + RECOVERY_AUDIO + b"\0\0" * 2400,
    }[kind]
    session.owner = True
    session.capabilities.add("speech.local")
    session.cfg.stt = "openai:missing"
    session.request, session.start, session.stop = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(local_speech, "installed", lambda _: True)
    with patch.object(local_speech, "_run", return_value="停止") as local:
        asyncio.run(session.listen(pcm, request_id="take"))
        assert local.call_count == session.stop.await_count == int(kind in ("edge", "late"))
    session.request.assert_not_awaited()
    session.start.assert_not_awaited()


def test_local_backup_excludes_the_selected_model_and_unrelated_languages(monkeypatch):
    monkeypatch.setattr(local_speech, "installed", lambda name: name in ("sensevoice:small", "parakeet:v3"))
    cfg = Config(stt="sensevoice:small", stt_language="zh")
    assert stt.local_backup(cfg, local_speech.LocalSpeechError("missing")) is None
    cfg.stt_language = "fr"
    assert stt.local_backup(cfg, local_speech.LocalSpeechError("missing")).name == "parakeet:v3"
    assert stt.local_backup(cfg, stt.AudioTooLong("test", 50, 10)) is None
