"""Frame delivery from both the server loop and the CLI capture thread."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from letitcook.capture.ring import FrameRing
from letitcook.types import Frame


def test_default_wait_wakes_on_push_without_a_poll_timer(monkeypatch):
    async def no_poll(*args):
        pytest.fail("a frame should wake its reader without a polling sleep")

    async def run():
        ring = FrameRing()
        frame = Frame(b"", 1, 1, 1)
        reader = asyncio.create_task(ring.wait_first(60))
        asyncio.get_running_loop().call_soon(ring.push, frame)
        # A final scan at the reader's own deadline would mask a missed wakeup.
        assert await asyncio.wait_for(reader, 5) is frame
        assert await ring.wait_first(0) is frame

    monkeypatch.setattr(asyncio, "sleep", no_poll)
    asyncio.run(run())


def test_capture_thread_wakes_readers_and_each_rechecks_its_predicate():
    async def run():
        ring = FrameRing()
        seen = asyncio.Event()

        def changed(frame):
            seen.set()
            return frame.changed

        first = asyncio.create_task(ring.wait_first(60))
        change = asyncio.create_task(ring.wait_for(changed, 60))
        await asyncio.sleep(0)
        with ThreadPoolExecutor(max_workers=1) as worker:
            heartbeat = worker.submit(ring.push, Frame(b"", 1, 1, 1, changed=False))
            assert await asyncio.wait_for(first, 5) is heartbeat.result()
            await asyncio.wait_for(seen.wait(), 5)
            assert not change.done()
            new = worker.submit(ring.push, Frame(b"", 1, 1, 2))
            assert await asyncio.wait_for(change, 5) is new.result()
        assert ring.changes == 1

    asyncio.run(run())


@pytest.mark.parametrize("worker", [False, True])
def test_one_wakeup_per_foreign_loop_even_when_readers_cancel(monkeypatch, worker):
    async def run():
        ring = FrameRing()
        loop = asyncio.get_running_loop()
        schedule = loop.call_soon_threadsafe
        calls = []

        def record(*args, **kwargs):
            calls.append(1)
            return schedule(*args, **kwargs)

        monkeypatch.setattr(loop, "call_soon_threadsafe", record)
        readers = [asyncio.create_task(ring.wait_first(60)) for _ in range(12)]
        await asyncio.sleep(0)
        readers[0].cancel()
        frame = Frame(b"", 1, 1, 1)
        if worker:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(ring.push, frame).result(2)
        else:
            ring.push(frame)
        readers[1].cancel()  # the notification has already left the ring
        ring.notify()
        async with asyncio.timeout(2):
            results = await asyncio.gather(*readers, return_exceptions=True)
        assert all(isinstance(r, asyncio.CancelledError) for r in results[:2])
        assert all(r is frame for r in results[2:]) and not ring._waiters
        assert len(calls) == int(worker)

    asyncio.run(run())


def test_cancel_and_timeout_detach_waiters(monkeypatch):
    async def run():
        ring = FrameRing()
        assert await ring.wait_first(0.01) is None
        pending = asyncio.create_task(ring.wait_first())
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert await ring.wait_first(0) is None
        with monkeypatch.context() as patch:
            patch.setattr(asyncio.get_running_loop(), "call_soon_threadsafe", lambda *_: pytest.fail("stale reader"))
            ring.push(Frame(b"", 1, 1, 1))

    asyncio.run(run())


def test_push_wakes_waiters_on_separate_event_loops():
    ring = FrameRing()
    ready = threading.Barrier(3, timeout=5)

    async def read():
        # The callback runs once wait_first has yielded to its event loop.
        asyncio.get_running_loop().call_soon(ready.wait)
        return await ring.wait_first()

    with ThreadPoolExecutor(max_workers=2) as worker:
        readers = [worker.submit(asyncio.run, read()) for _ in range(2)]
        ready.wait()
        frame = ring.push(Frame(b"", 1, 1, 1))
        assert all(reader.result() is frame for reader in readers)


@pytest.mark.parametrize("size", [0, 1, 8, 128])
def test_latest_frames_preserve_order_after_eviction_and_sequence_reuse(size):
    ring = FrameRing(size)
    assert ring.latest() == []
    seen = [ring.push(Frame(b"", 1, 1, i), seq=i // 2) for i in range(201)]
    held = seen[-size:] if size else []
    for n in (-1, 0, 1, 2, size, size + 1, 1 << 80):
        assert ring.latest(n) == (held[-n:] if n > 0 else [])
    assert ring.get(100) is (seen[-1] if size else None)
    assert ring.get(99) is (seen[-2] if size >= 2 else None)
    assert ring.get(-1) is None


def test_explicit_poll_rechecks_a_predicate_that_changes_without_a_push():
    async def run():
        ring = FrameRing()
        frame = ring.push(Frame(b"", 1, 1, 1))
        ready = asyncio.Event()
        asyncio.get_running_loop().call_soon(ready.set)
        assert await ring.wait_for(lambda _: ready.is_set(), timeout=1, poll=0.001) is frame

    asyncio.run(run())


def test_notify_wakes_a_reader_whose_frame_changed_in_place(monkeypatch):
    async def no_poll(*args):
        pytest.fail("an in-place update should wake its reader without a polling sleep")

    async def run():
        ring = FrameRing()
        frame = ring.push(Frame(b"", 1, 1, 1))
        scanned = asyncio.Event()

        def captured(f):
            scanned.set()
            return f.meta.get("captured") == 2.0

        reader = asyncio.create_task(ring.wait_for(captured, 60))
        await scanned.wait()
        assert not reader.done()
        frame.meta["captured"] = 2.0
        ring.notify()
        assert await asyncio.wait_for(reader, 5) is frame

    monkeypatch.setattr(asyncio, "sleep", no_poll)
    asyncio.run(run())
