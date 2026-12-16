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
