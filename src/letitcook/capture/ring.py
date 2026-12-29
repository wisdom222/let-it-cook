"""Thread-safe ring buffer of timestamped frames with async waiting."""

from __future__ import annotations

import asyncio
import math
import threading
from collections import defaultdict, deque
from dataclasses import dataclass
from itertools import islice

from ..clock import client_seconds
from ..types import Frame


# Maximum wait for a Mac frame's capture time and changed region after its JPEG.
META_GRACE_S = 0.05


@dataclass(frozen=True, slots=True)
class InputMark:
    """Frame counters just before dispatch and the two clocks at acknowledgement."""

    seq: int
    changes: int
    sent: float
    posted: float | None
    generation: int = 0

    def precedes(self, frame: Frame, *, require_capture=False) -> bool:
        return (
            frame.generation == self.generation
            and frame.seq > self.seq
            and shows_after(frame, self.sent, self.posted, require_capture=require_capture)
        )

    def observed(self, frame: Frame, timed: bool) -> bool:
        if frame.generation != self.generation:
            return False
        if timed:
            captured = _stamp(frame, "captured")
            if self.posted is None or captured is None or frame.seq <= self.seq:
                return False
            # Only changed pixels can disambiguate a coarse clock tie.
            return captured > self.posted or (captured == self.posted and frame.changed)
        if "backend" in frame.meta:  # local capture rechecks a still screen without encoding it
            return frame.meta.get("verified_t", frame.t) > self.sent
        return not self.too_early(frame)

    def too_early(self, frame: Frame) -> bool:
        """The JPEG send time bounds capture even before its metadata arrives."""
        if self.posted is None:
            return False
        stamp = _stamp(frame, "captured")
        # An unchanged baseline isn't a late reply. Background launches can
        # succeed without a repaint and already carry a workspace receipt.
        if stamp is None and frame.seq > self.seq:
            stamp = _stamp(frame, "client_ts")
        return stamp is not None and stamp < self.posted


class FrameRing:
    def __init__(self, size: int = 8):
        self._frames: deque[Frame] = deque(maxlen=size)
        self._lock = threading.Lock()
        self._waiters: dict[asyncio.AbstractEventLoop, set[asyncio.Future]] = defaultdict(set)
        self._seq = 0
        self.generation = 0
        self.split = False  # the Mac sends a separate event after the JPEG
        self.timed = False  # a Mac capture clock stays required even after ring eviction
        self.held = False
        self.last_changed_t: float | None = None
        # Counts frames marked changed. Unlike last_changed_t it never ties
        # with a clock reading taken just before.
        self.changes = 0

    def push(self, frame: Frame, *, seq: int | None = None) -> Frame:
        with self._lock:
            self._seq = self._seq + 1 if seq is None else seq
            if not self.timed and _stamp(frame, "captured") is not None:
                self.timed = True
            if frame.meta.get("meta_received"):
                self.split = True
            frame.seq = self._seq
            frame.generation = -1 if self.held else self.generation
            if self._frames and self._frames[-1].generation != frame.generation:
                self._frames.clear()  # never mix screens across a hold, even in multi-frame prompts
            self._frames.append(frame)
            if frame.changed:
                self.last_changed_t = frame.t
                self.changes += 1
            if not self._waiters:
                return frame
        self.notify()
        return frame

    def set_held(self, held: bool) -> None:
        with self._lock:
            if held == self.held:
                return
            self.held = held
            if held:
                self.generation += 1
        self.notify()

    def current(self, frame: Frame) -> bool:
        """Safe inside wait_for predicates, which already hold the ring lock."""
        return not self.held and frame.generation == self.generation

    def described(self, frame: Frame) -> bool:
        return not self.split or frame.meta.get("meta_received") is True

    def visible(self) -> Frame | None:
        frame = self.newest()
        return frame if frame and self.current(frame) else None

    def blocked(self, generation: int) -> bool:
        return self.held or generation != self.generation or (generation > 0 and self.visible() is None)

    def notify(self) -> None:
        """Wake readers after a kept frame changed in place (its metadata arrived
        after the pixels): a predicate may match it now without a new push."""
        with self._lock:
            if not self._waiters:
                return
            groups, self._waiters = self._waiters, defaultdict(set)
        try:
            here = asyncio.get_running_loop()
        except RuntimeError:
            here = None  # CLI capture thread
        for loop, readers in groups.items():
            if loop is here:
                _resume(readers)
            else:
                try:
                    loop.call_soon_threadsafe(_resume, readers)
                except RuntimeError:
                    if not loop.is_closed():
                        raise

    def latest(self, n: int = 1) -> list[Frame]:
        with self._lock:
            if n == 1:
                return [self._frames[-1]] if self._frames else []
            if n >= len(self._frames):
                return list(self._frames)
            if n == 2:
                return [self._frames[-2], self._frames[-1]]
            frames = list(islice(reversed(self._frames), max(0, n)))
            frames.reverse()
            return frames

    def newest(self) -> Frame | None:
        with self._lock:
            return self._frames[-1] if self._frames else None

    def for_turn(self, count: int, inspected: Frame | None) -> tuple[list[Frame], bool]:
        """Only the most recent continuous view. Never bridge a switch away and back."""
        if count == 1 and inspected is None:
            return self.latest(), False
        with self._lock:
            if not self._frames:
                return [], False
            newest = self._frames[-1]
            frames, found = [], False
            for i, f in enumerate(reversed(self._frames)):
                if not f.same_view(newest):
                    break
                if i < count and (not frames or frames[-1].changed or f.jpeg != frames[-1].jpeg):
                    frames.append(f)
                found |= f is inspected
                if i + 1 >= count and (found or inspected is None):
                    break
        frames.reverse()
        return frames, found

    def still_shows(self, frame: Frame, *, after: InputMark | None = None, region_check=None) -> bool:
        """Check every intervening view, including a change that was later undone."""
        changed = []
        with self._lock:
            if not self.current(frame):
                return False
            for i, f in enumerate(reversed(self._frames)):
                if after and (f.seq != self.seq - i or not after.precedes(f, require_capture=True)):
                    return False
                if f is frame:
                    break
                if not f.same_view(frame) or ("client_ts" in f.meta and not f.meta.get("meta_received")):
                    return False
                if f.jpeg != frame.jpeg:
                    if region_check is None:
                        return False
                    changed.append(f)
            else:
                return False
        return not changed or region_check(frame, changed)  # never decode under the ring lock

    async def wait_result(self, mark: InputMark, ready, timeout: float) -> Frame | None:
        """Wait for changed pixels, including a response that beat the acknowledgement."""
        base = self.get(mark.seq)
        if not base or not self.current(base) or ("client_ts" in base.meta and mark.posted is None):
            return None

        def changed(frame):
            if not self.current(base) or self._frames[0].seq > mark.seq:
                return True  # stop waiting if the starting view is gone
            if not ready(frame):
                return False
            # Under the ring lock. A late pre-input repaint sets a new baseline.
            for f in reversed(self._frames):
                if not mark.precedes(f, require_capture="client_ts" in f.meta):
                    return frame.jpeg != f.jpeg
            return False

        hit = await self.wait_for(changed, timeout, newest=True)
        return hit if hit and self.current(base) and self.for_turn(1, base)[1] else None

    def get(self, seq: int) -> Frame | None:
        with self._lock:
            for f in reversed(self._frames):
                if f.seq == seq:
                    return f
            return None

    def mark(self) -> tuple[int, int]:
        """Read the sequence and change count from the same push."""
        with self._lock:
            return self._seq, self.changes

    @property
    def seq(self) -> int:
        return self._seq

    def changed_since(self, mark: InputMark | None) -> bool:
        """Count a change even on a clock tie, unless it provably predates input."""
        if mark is None or self.changes <= mark.changes:
            return False
        if mark.posted is None:
            return True
        with self._lock:
            remaining = self.changes - mark.changes
            for f in reversed(self._frames):
                if not f.changed:
                    continue
                if f.seq <= mark.seq or not mark.too_early(f):
                    return True
                remaining -= 1
                if not remaining:
                    return False
            return True  # an evicted change has no known capture time

    async def wait_for(
        self, predicate, timeout: float | None = None, poll: float | None = None, *, metadata=False, newest=False
    ) -> Frame | None:
        """Wait for a matching frame. A poll is only needed for external events like Stop.
        With metadata, give a JPEG a short grace period for its accompanying event.
        A second, fully described frame can still win while the first is pending."""
        loop = asyncio.get_running_loop()
        deadline = math.inf if timeout is None else loop.time() + timeout
        pending = {} if metadata else None
        while True:
            with self._lock:
                now = loop.time()
                wake = deadline if poll is None else min(deadline, now + poll)
                if pending is not None:
                    previous, pending = pending, {}  # forget evicted or completed frames
                for f in reversed(self._frames) if newest else self._frames:
                    if not predicate(f):
                        continue
                    if pending is not None and "captured" not in f.meta and not f.meta.get("meta_received"):
                        key = (f.generation, f.seq)
                        until = previous.get(key, now + META_GRACE_S)
                        if until > now:
                            pending[key] = until
                            wake = min(wake, until)
                            continue
                    return f
                if now >= deadline:
                    return None
                ready = loop.create_future()
                self._waiters[loop].add(ready)
            try:
                if wake == math.inf:
                    await ready
                    continue
                async with asyncio.timeout_at(wake):
                    await ready
            except TimeoutError:
                # A push may have won the lock just before the timeout callback.
                # Scan once more against the same deadline.
                continue
            finally:
                if ready.cancelled():
                    with self._lock:
                        if group := self._waiters.get(loop):
                            group.discard(ready)
                            if not group:
                                del self._waiters[loop]

    async def wait_first(self, timeout: float = 5.0) -> Frame | None:
        return await self.wait_for(lambda f: True, timeout)

    async def wait_metadata(self) -> bool:
        """A Mac sends the JPEG before its crop and time. Only the newest frame can satisfy this wait."""
        f = self.newest()
        if not f or f.meta.get("meta_received") or (not self.split and "captured" in f.meta):
            return True
        hit = await self.wait_for(
            lambda g: not self.current(f) or (g.seq == self.seq and g.meta.get("meta_received")),
            META_GRACE_S,
            newest=True,
        )
        return hit is not None and self.current(f)

    async def wait_change_after(self, t: float, timeout: float, client_t: float | None = None) -> Frame | None:
        """Compare capture with input on the Mac clock, even if pixels beat the ack.
        For older clients compare arrival with ack time t. Give each JPEG a short
        grace period for its own metadata before using that fallback.
        """
        return await self.wait_for(
            lambda f: f.changed and shows_after(f, t, client_t, require_capture=self.timed and client_t is not None),
            timeout,
            metadata=client_t is not None,
        )


def _resume(readers):
    for ready in readers:
        if not ready.done():
            ready.set_result(None)


def _stamp(frame: Frame, key: str) -> float | None:
    return client_seconds(frame.meta.get(key))


def shows_after(f: Frame, t: float, client_t: float | None, *, require_capture=False) -> bool:
    if client_t is not None:
        if (captured := _stamp(f, "captured")) is not None:
            return captured > client_t
        if (sent := _stamp(f, "client_ts")) is not None and sent < client_t:
            return False
    return not require_capture and f.t > t
