import asyncio

from letitcook.capture.ring import FrameRing
from letitcook.types import Frame


def test_frame_wait_uses_the_remaining_deadline_instead_of_a_full_poll(monkeypatch):
    async def check():
        ring = FrameRing()
        loop = asyncio.get_running_loop()
        timeout = asyncio.timeout_at
        deadlines = []

        def record(deadline):
            deadlines.append(deadline - loop.time())
            return timeout(deadline)

        monkeypatch.setattr(asyncio, "timeout_at", record)
        assert await ring.wait_for(lambda frame: True, timeout=0.02, poll=1) is None
        assert deadlines and max(deadlines) <= 0.02

    asyncio.run(check())


def test_a_frame_arrival_also_wakes_a_reader_with_a_stop_poll():
    async def run():
        ring = FrameRing()
        reader = asyncio.create_task(ring.wait_for(lambda f: True, timeout=60, poll=30))
        frame = Frame(b"", 1, 1, 0)
        asyncio.get_running_loop().call_soon(ring.push, frame)
        async with asyncio.timeout(1):
            assert await reader is frame
        assert not ring._waiters

    asyncio.run(run())


def test_metadata_wait_is_local_to_one_reader_and_prefers_a_ready_frame():
    async def run():
        ring = FrameRing()
        incomplete = ring.push(Frame(b"jpeg", 1, 1, 2))
        waiter = asyncio.create_task(ring.wait_change_after(1, 1, client_t=1))
        await asyncio.sleep(0)
        assert not waiter.done() and await ring.wait_first(0) is incomplete
        ready = ring.push(Frame(b"next", 1, 1, 3, meta={"captured": 2}))
        assert await waiter is ready
        # Unavailable metadata must never extend the caller's own timeout.
        assert await ring.wait_for(lambda f: f is incomplete, 0, metadata=True) is None
        assert not ring._waiters

    asyncio.run(run())
