"""An identical screen heartbeat is a fresh observation of the same pixels."""

import asyncio
import json
from unittest.mock import patch

import pytest
from PIL import Image

from letitcook.capture import encode_jpeg
from letitcook.capture.ring import InputMark, META_GRACE_S
from letitcook.config import Config
from letitcook.privacy import FrameGuard
from letitcook.server.session import HEADER, Session


@pytest.fixture
def session():
    s = Session(Config(log_sessions=False))
    try:
        yield s
    finally:
        s.tasks.close()


def packet(seq, jpeg):
    return HEADER.pack(1, seq / 4, seq) + jpeg


@pytest.mark.parametrize("controls", [True, False])
def test_a_continuous_jpeg_only_stream_has_one_grace_period_per_action(session, controls):
    async def run():
        jpeg = encode_jpeg(Image.new("RGB", (32, 32)))
        session.media(packet(1, jpeg))
        session.cfg.app_response_timeout_s = 4 * META_GRACE_S
        mark = InputMark(*session.ring.mark(), session.clock.now(), 0.3)
        reads = []

        async def controls_arrive(frame):
            reads.append(frame)
            if len(reads) == 1:  # a newer JPEG while checking the controls
                session.media(packet(frame.seq + 1, jpeg))

        session.elements.wait_for = controls_arrive
        task = asyncio.create_task(session.next_view(mark, controls=controls))
        try:
            while not task.done():
                session.media(packet(session.ring.seq + 1, jpeg))
                await asyncio.wait({task}, timeout=META_GRACE_S / 8)
            view = await task
            assert view is session.ring.newest() and not view.changed
            assert view.seq > 2 and not session.ring._waiters
            assert len(reads) == (2 if controls else 0)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize("case", ["evicted", "missing time", "no ack time", "late before", "late after"])
def test_a_mac_that_sends_metadata_cannot_fall_back_to_jpeg_arrival(session, case):
    async def run():
        async def meta(seq, **values):
            data = dict(seq=seq, **values)
            await session.receive(json.dumps(dict(type="media.frame.meta", data=data)))

        jpeg = encode_jpeg(Image.new("RGB", (32, 32)))
        session.cfg.app_response_timeout_s = 2 * META_GRACE_S
        session.media(packet(1, jpeg))
        if case in ("missing time", "no ack time"):
            await meta(1, captured=0.1)
        mark = InputMark(*session.ring.mark(), session.clock.now(), None if case == "no ack time" else 0.3)
        for seq in range(2, 11):
            session.media(packet(seq, jpeg))
        task = asyncio.create_task(session.next_view(mark, controls=False))
        await asyncio.sleep(0)
        if case == "no ack time":
            assert task.done()  # no future frame can supply the missing acknowledgement time
        if case == "evicted":
            await meta(1, captured=0.1)  # our first split event arrived after its JPEG was evicted
        elif case == "missing time":
            await meta(10)
        else:
            await meta(10, captured=0.2 if case == "late before" else 0.4)
        assert await task is (session.ring.newest() if case == "late after" else None)
        assert not session.ring._waiters

    asyncio.run(run())


@pytest.mark.parametrize("end", ["hold", "stop", "cancel"])
def test_a_view_wait_does_not_cross_a_stop_or_restarted_sequence(session, end):
    async def run():
        jpeg = encode_jpeg(Image.new("RGB", (32, 32)))
        session.media(packet(1, jpeg))
        mark = InputMark(*session.ring.mark(), session.clock.now(), 0.3)
        session.media(packet(2, jpeg))
        task = asyncio.create_task(session.next_view(mark, controls=False))
        await asyncio.sleep(0)
        assert session.ring._waiters
        if end == "hold":
            session.ring.set_held(True)
            session.ring.set_held(False)
            session.media(packet(2, jpeg))
        elif end == "stop":
            session.fresh_after = session.clock.now()
        else:
            task.cancel()
        await session.receive(json.dumps(dict(type="media.frame.meta", data=dict(seq=2, captured=0.4))))
        if end == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert await task is None
        assert not session.ring._waiters

    asyncio.run(run())


def test_heartbeat_reuses_only_the_pixels(session):
    jpeg = encode_jpeg(Image.new("RGB", (160, 90), "blue"))
    with (
        patch.object(session.clock, "now", side_effect=[10.0, 11.0]),
        patch.object(Image, "open", wraps=Image.open) as decode,
    ):
        session.media(packet(1, jpeg))
        session.media(packet(2, jpeg))
    assert decode.call_count == 1

    meta = {"seq": 2, "display": 3, "changed_rect": []}
    asyncio.run(session.receive(json.dumps({"type": "media.frame.meta", "data": meta})))
    first, latest = session.ring.latest(2)
    assert (first.seq, first.t, first.changed) == (1, 10.0, True)
    assert (latest.seq, latest.t, latest.changed) == (2, 11.0, False)
    assert (latest.width, latest.height) == (160, 90)
    assert latest.jpeg is first.jpeg and latest.jpeg == jpeg
    assert latest.sample is first.sample
    assert first.meta == {"client_ts": 0.25, "display": 0}
    assert latest.meta == {"client_ts": 0.5, "display": 3, "changed_rect": [], "meta_received": True}
    assert (session.ring.changes, session.ring.last_changed_t) == (1, 10.0)


def test_heartbeat_compares_the_whole_packet_without_copying_the_image(session):
    class Packet(bytes):
        def __getitem__(self, key):
            assert key != slice(HEADER.size, None), "unnecessary copy"
            return super().__getitem__(key)

    jpeg = encode_jpeg(Image.new("RGB", (128, 96)))
    mutable = bytearray(packet(1, jpeg))
    session.media(memoryview(mutable))
    mutable[-1] = 0
    session.media(Packet(packet(2, jpeg)))
    first, second = session.ring.latest(2)
    assert second.jpeg is first.jpeg and second.jpeg == jpeg
    # A valid JPEG suffix does not make the full packet valid.
    with pytest.raises(OSError):
        session.media(packet(3, b"other" + jpeg))
    assert session.ring.seq == 2


@pytest.mark.parametrize("bad", [True, -2, 2.0, 2**32, "2", None])
def test_private_frame_revision_must_be_a_counter(session, bad):
    for key in ("seq", "window_revision", "display"):
        data = {"seq": 1, key: bad}
        with pytest.raises(ValueError, match="invalid frame metadata"):
            asyncio.run(session.receive(json.dumps(dict(type="media.frame.meta", data=data))))


@pytest.mark.parametrize("bad", [True, -0.1, 10**400, "0.1", 0.3, float("nan"), float("inf")])
def test_invalid_capture_never_proves_a_response_by_arrival(session, bad):
    async def run():
        session.cfg.app_response_timeout_s = 0.01
        mark = InputMark(0, 0, 0, 0.1)
        session.media(packet(1, encode_jpeg(Image.new("RGB", (32, 32)))))
        await session.receive(json.dumps(dict(type="media.frame.meta", data=dict(seq=1, captured=bad))))
        assert "captured" not in session.ring.newest().meta
        assert await session.next_view(mark, controls=False) is None

    asyncio.run(run())


def test_planner_drops_heartbeats_and_frames_from_previous_views(session):
    jpeg = encode_jpeg(Image.new("RGB", (128, 96)))
    session.media(packet(1, jpeg))
    source = session.ring.newest()
    session.media(packet(2, jpeg))
    assert session.ring.for_turn(4, source) == ([session.ring.newest()], True)
    session._front_changes += 2
    session.media(packet(3, jpeg))
    assert session.ring.for_turn(4, source) == ([session.ring.newest()], False)
    assert len(session.ring.latest(4)) == 3  # feedback still sees every timestamp


@pytest.mark.parametrize("size", [(1280, 800), (721, 1123), (9200, 32), (17, 9)])
def test_sample_keeps_the_original_frame_and_dimensions(session, size):
    jpeg = encode_jpeg(Image.new("RGB", size, "red"))
    session.media(packet(1, jpeg))
    f = session.ring.newest()
    assert f.jpeg == jpeg and (f.width, f.height) == size
    assert f.sample.mode == "L" and 74 <= f.sample.getpixel((0, 0)) <= 78
    assert f.sample.width * f.sample.height <= 256 * 1024
    assert "sample" not in f.meta


def test_a_scroll_reuses_the_received_samples(session):
    from letitcook.capture.gate import scroll_changed

    with patch.object(Image, "open", wraps=Image.open) as decode:
        for seq, color in enumerate(("white", "black"), 1):
            session.media(packet(seq, encode_jpeg(Image.new("RGB", (1280, 800), color))))
        before, after = session.ring.latest(2)
        assert before.sample.size == (160, 100)
        assert scroll_changed(before, after, 640, 400)
        assert not scroll_changed(before, before, 640, 400)
    assert decode.call_count == 2


def test_only_consecutive_exact_matches_reuse_validation(session):
    jpeg = encode_jpeg(Image.new("RGB", (32, 32)))
    # A different JPEG comment can leave both the length and pixels unchanged.
    a = jpeg[:2] + b"\xff\xfe\x00\x03a" + jpeg[2:]
    b = jpeg[:2] + b"\xff\xfe\x00\x03b" + jpeg[2:]
    with patch.object(Image, "open", wraps=Image.open) as decode:
        for seq, data in enumerate((a, a, b, a), 1):
            session.media(packet(seq, data))
    assert decode.call_count == 3
    assert [f.changed for f in session.ring.latest(4)] == [True, False, True, True]
    for cut in (1, 2, 5):
        with pytest.raises(OSError):
            session.media(packet(5, a[:-cut]))
    assert session.ring.seq == 4


def test_heartbeat_still_checks_header_and_current_privacy_mask(session):
    jpeg = encode_jpeg(Image.new("RGB", (80, 60), "white"))
    session.media(packet(1, jpeg))
    with pytest.raises(ValueError, match="sequence"):
        session.media(packet(1, jpeg))
    with pytest.raises(ValueError, match="timestamp"):
        session.media(HEADER.pack(1, float("nan"), 2) + jpeg)

    session.frame_guard = FrameGuard([[0, 0, 10, 10]])
    session.media(packet(2, jpeg))
    assert session.frame_guard.tripped and session.frame_guard.blocked == 1
    assert session.ring.seq == 1


def test_dropped_jpeg_is_not_reused(session):
    jpeg = encode_jpeg(Image.new("RGB", (80, 60)))
    # The guard has not learned this window size yet.
    session.frame_guard = FrameGuard([])
    session.media(packet(1, jpeg))
    assert session.frame_guard.held == 1 and session.ring.newest() is None
    session.frame_guard = None
    with patch.object(Image, "open", wraps=Image.open) as decode:
        session.media(packet(2, jpeg))
    assert decode.call_count == 1
    assert session.ring.newest().changed
