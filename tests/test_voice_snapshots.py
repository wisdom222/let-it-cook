"""Only build partial speech snapshots the voice pipeline can use."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from letitcook.audio import EnergyVAD, VoicePipeline, voice

RATE = 16_000
SPEECH = b"\x00\x20" * 1600
SILENCE = bytes(RATE)  # half a second


@pytest.mark.parametrize("packet", [16, 80, 160, 320, 480, 1024, 3200])
def test_vad_retains_the_same_lead_in_and_words_for_different_packet_sizes(packet):
    vad = EnergyVAD(rate=RATE)
    quiet = bytes(RATE)
    recording = SPEECH * 10
    for data in (quiet, recording):
        for i in range(0, len(data), 2 * packet):
            vad.feed(data[i : i + 2 * packet], emit_speech=False)
    (end,) = vad.flush()
    assert end.pcm == quiet[-2 * (RATE * 210 // 1000) :] + recording
    assert end.t == 1.5


@pytest.mark.parametrize("started", [True, False])
def test_vad_flush_forgets_even_an_incomplete_start(started):
    vad = EnergyVAD(rate=RATE)
    vad.feed(SPEECH if started else SPEECH[:1600])
    assert bool(vad.flush()) is started
    assert not vad.flush()
    fresh = b"\x01\x10" * 800
    assert not vad.feed(fresh)
    (start,) = vad.feed(fresh)
    assert start.kind == "start"
    assert vad.utterance() == fresh * 2


def test_direct_vad_callers_still_receive_immutable_speech_snapshots():
    vad = EnergyVAD(rate=RATE)
    assert [e.kind for e in vad.feed(SPEECH)] == ["start"]
    (early,) = vad.feed(SPEECH)
    speech, end = vad.feed(SILENCE)
    assert early.kind == speech.kind == "speech" and end.kind == "end"
    assert isinstance(early.pcm, bytes) and early.pcm == SPEECH * 2
    assert speech.pcm == end.pcm == SPEECH * 2 + SILENCE
    assert speech.pcm is end.pcm  # one immutable recording, even when a partial is due


@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.parametrize("trailing_silence", [False, True])
def test_pipeline_requests_snapshots_only_when_a_partial_can_start(monkeypatch, blocked, trailing_silence):
    snapshots, requests, finals = [], [], []
    tick = 0

    class RecordingVAD(EnergyVAD):
        def feed(self, pcm, **kwargs):
            events = super().feed(pcm, **kwargs)
            snapshots.extend(len(e.pcm) for e in events if e.kind == "speech")
            return events

    async def transcribe(pcm, rate):
        requests.append(pcm)
        if blocked and len(requests) == 1:
            await asyncio.Future()
        return "speech"

    async def chunks():
        nonlocal tick
        for _ in range(11):
            tick += 1
            yield SPEECH, RATE
            await asyncio.sleep(0)
        if trailing_silence:
            tick += 1
            yield SILENCE, RATE

    monkeypatch.setattr(voice, "EnergyVAD", RecordingVAD)
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=lambda: tick, perf_counter=time.perf_counter))
    pipe = VoicePipeline(SimpleNamespace(transcribe=transcribe), None, partial_every_s=3, on_final=finals.append)
    asyncio.run(asyncio.wait_for(pipe.run(chunks()), 3))

    partials = [SPEECH * 4] if blocked else [SPEECH * n for n in (4, 7, 10)]
    final = SPEECH * 11 + (SILENCE if trailing_silence else b"")
    assert requests == [*partials, final]
    assert finals == ["speech"]
    assert snapshots == [len(pcm) for pcm in partials]
