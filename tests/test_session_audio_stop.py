"""A push-to-talk recognizer can take time to close after cancellation."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from letitcook.config import Config
from letitcook.providers.fake import FakeProvider
from letitcook.server.session import HEADER, Session

from test_server import frame


@pytest.mark.parametrize("scope", ["escape", "user-input"])
def test_stop_cancels_the_planner_before_waiting_for_speech_cleanup(monkeypatch, scope):
    async def run():
        planning = asyncio.Event()
        transcribing = asyncio.Event()
        cleaning_up = asyncio.Event()
        settled = asyncio.Event()
        commands = []

        class Planner(FakeProvider):
            async def stream(self, *args, **kwargs):
                planning.set()
                await cleaning_up.wait()
                yield "click 12 20\n"

        async def transcribe(pcm, rate):
            transcribing.set()
            try:
                await asyncio.Future()
            finally:
                # Hold cleanup until the planner exits or sends the late command.
                cleaning_up.set()
                await settled.wait()

        async def send(raw):
            event = json.loads(raw)
            if event["type"] == "computer.commands":
                commands.extend(c["line"] for c in event["data"]["cmds"])
                settled.set()

        monkeypatch.setattr("letitcook.server.session.get_provider", lambda *_: Planner())
        monkeypatch.setattr("letitcook.server.session.make_stt", lambda *_: SimpleNamespace(transcribe=transcribe))
        session = Session(Config(provider="fake", decider="fake", stt="fake"), ws=SimpleNamespace(send=send))
        try:
            await session.receive(frame())
            task = await session.start("find the calendar", user=True)
            session.job.add_done_callback(lambda _: settled.set())
            await planning.wait()
            await session.receive(HEADER.pack(2, 0.6, 1) + b"\x00\x20" * 2400)
            await session.receive(json.dumps({"type": "input.audio.end", "data": {}}))
            await transcribing.wait()
            nack = {"scope": scope, "cmd_ids": [], "released": ["shift"] if scope == "user-input" else []}
            await session.receive(json.dumps({"type": "computer.input.nack", "data": nack}))

            assert not commands
            assert session.job.done() and session.transcription.done()
            assert session.describe(session.tasks.get(task["task_id"]))["state"] == "stopped"
            assert not session.pending and not session.turn_busy()
        finally:
            settled.set()
            await session.close()

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize("size", [0, 2, 6, False, "4", 4.0, None, -1])
def test_inconsistent_audio_size_cannot_start_a_transcription(size):
    from unittest.mock import AsyncMock

    async def run():
        session = Session(Config(stt="fake", stt_early="off"))
        session.emit = AsyncMock()
        session.listen = AsyncMock()
        try:
            await session.receive(HEADER.pack(2, 0, 77) + b"tail")
            await session.receive(json.dumps(dict(type="input.audio.end", data=dict(audio_bytes=size))))
            session.listen.assert_not_called()
            session.emit.assert_awaited_once_with("error", code="audio", message="Audio cut out. Please repeat.")
            assert not session.audio
        finally:
            await session.close()

    asyncio.run(run())


def test_cancel_audio_discards_only_the_unfinished_recording(monkeypatch):
    async def run():
        heard = []
        cancelled = []
        sent = []

        async def send(raw):
            sent.append(json.loads(raw)["type"])

        async def listen(pcm, early, pointer, request_id):
            heard.append((pcm, early, pointer))

        session = Session(Config(provider="fake", decider="fake", stt="fake"), ws=SimpleNamespace(send=send))
        monkeypatch.setattr(session, "listen", listen)
        monkeypatch.setattr(session, "feed_early", lambda _: None)
        try:
            session.job = asyncio.create_task(asyncio.Event().wait())
            await session.receive(HEADER.pack(2, 0.1, 1) + b"\x11\x22" * 960)
            session.early = SimpleNamespace(cancel=lambda: cancelled.append(True))
            cancel = json.dumps({"type": "input.audio.cancel", "data": {}})
            await session.receive(cancel)
            assert cancelled == [True] and session.early is None
            assert not session.audio and not sent and not heard
            session.drop_audio("overflow")
            await session.receive(cancel)
            assert not session.audio_issue
            fresh = b"\x23\x45" * 960
            await session.receive(HEADER.pack(2, 0.4, 2) + fresh)
            await session.receive(json.dumps({"type": "input.audio.end", "data": {}}))
            await session.transcription
            assert heard == [(fresh, None, None)]
            assert not session.job.done()
        finally:
            await session.close()

    asyncio.run(asyncio.wait_for(run(), 3))
