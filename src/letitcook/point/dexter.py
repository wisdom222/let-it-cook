"""DexterPointer: a fast pointer lane backed by a dexter-server.

The planner hands over one short instruction (`Click the "Apply" button`).
This client streams the target app's frames and a virtual cursor to a
dexter-server (local MLX on a Mac, or a GPU box) at the server's control rate,
asks for a step every few frames, and turns each step into Let it Cook command
lines that the caller dispatches through the safety gate and the client.

Privacy: frames come only from the session ring, which the client fills with
target-app frames masked to that app's windows. The session never builds a
pointer outside Private mode (whole-screen capture). An optional guard box refuses any frame lit
outside it before it leaves the brain.

The cursor Dexter sees is virtual: the last point this lane commanded. In
background mode the real pointer never moves, so a small arrow is drawn at the
virtual point on each frame sent, like the cursor Dexter was trained to see.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from io import BytesIO
from urllib.parse import urlsplit

from PIL import Image, ImageDraw

from ..config import _is_loopback
from . import wire
from .gestures import Lane, classify, presses_twice, to_px
from .wire import Rect

JPEG_QUALITY = 50  # what Dexter's own client sends
LIT = 24
WARMUP_TIMEOUT_S = 240.0  # first MLX forward pass compiles kernels
STEP_TIMEOUT_S = 10.0
OPEN_TIMEOUT_S = 10.0
CURSOR = [(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)]
PRESSES = ("click", "double", "drag", "scroll")


class PointerError(ValueError):
    """Bad pointer config or a dexter-server this client cannot use."""


@dataclass
class PointResult:
    status: str  # done | pressed (dry-run) | impossible | timeout | stopped | error
    detail: str = ""
    steps: int = 0
    step_ms: list[float] = field(default_factory=list)  # request sent -> step received
    inference_ms: list[float] = field(default_factory=list)  # as the server reports it
    lines: list[str] = field(default_factory=list)
    setup_ms: float = 0.0  # connect + view + warmup + session
    first_press_ms: float | None = None  # instruction -> first click-like line
    capture: Rect | None = None

    def summary(self) -> str:
        s = f"pointer {self.status}"
        if self.detail:
            s += f" ({self.detail})"
        if self.step_ms:
            ordered = sorted(self.step_ms)
            s += f", {self.steps} steps, step median {ordered[len(ordered) // 2]:.0f} ms, max {ordered[-1]:.0f} ms"
        if self.inference_ms:
            ordered = sorted(self.inference_ms)
            s += f", inference median {ordered[len(ordered) // 2]:.0f} ms"
        s += f", setup {self.setup_ms:.0f} ms"
        if self.first_press_ms is not None:
            s += f", first press {self.first_press_ms:.0f} ms"
        return s


def check_url(url: str) -> str:
    """Validate a dexter-server URL. Errors never echo the URL: it may hold a secret."""
    try:
        parts = urlsplit(url)
        has_userinfo = parts.username is not None or parts.password is not None or "@" in parts.netloc
    except ValueError:
        raise PointerError("dexter url is not a valid URL") from None
    # First, so no later error can print a URL that carries a key.
    if has_userinfo or "@" in url.split("/ws", 1)[0]:
        raise PointerError("dexter url must not carry a user or password; set LET_IT_COOK_DEXTER_KEY instead")
    if parts.scheme not in ("ws", "wss") or not parts.hostname:
        raise PointerError(f"dexter url must be ws:// or wss://host:port/ws (got scheme {parts.scheme or 'none'!r})")
    if parts.path != "/ws" or parts.query or parts.fragment:
        raise PointerError("dexter-server speaks on the /ws path only")
    return url


async def probe(url: str, key: str | None = None, timeout: float = 3.0, connect: Callable | None = None) -> str:
    """One config handshake, no frames. Returns a plain status line."""
    pointer = DexterPointer(url, key=key, connect=connect)
    t0 = time.perf_counter()
    try:
        async with asyncio.timeout(timeout):
            ws = await pointer._open()
    except Exception as exc:
        raise PointerError(f"cannot reach {url} ({type(exc).__name__})") from exc
    try:
        await ws.send(wire.config(pointer.package_version))
        _, cfg = await pointer._expect(ws, {"server_config"}, timeout)
    except PointerError:
        raise
    except Exception as exc:
        raise PointerError(
            f"{url} answered but not as a dexter-server ({type(exc).__name__}: {str(exc)[:120]})"
        ) from exc
    finally:
        with suppress(Exception):
            await ws.close()
    ms = (time.perf_counter() - t0) * 1000
    return f"model {cfg.model or 'unnamed'}, {cfg.control_hz} Hz, handshake {ms:.0f} ms"


def cleartext_remote(url: str) -> bool:
    """ws:// to a host other than this Mac: frames would cross the network unencrypted."""
    parts = urlsplit(url)
    return parts.scheme == "ws" and not _is_loopback(parts.hostname)


def lit_bbox(img: Image.Image) -> tuple[int, int, int, int] | None:
    return img.convert("L").point(lambda v: 255 if v > LIT else 0).getbbox()


@dataclass
class _Steps:
    """Request pacing, ported from Dexter's step player."""

    stride: int
    last_request: int | None = None
    sent_at: float | None = None
    request_after: int = 0
    steps_end: int = 0
    rows: deque = field(default_factory=deque)  # (frame_id, row) to report as state

    def due(self, frame: int) -> bool:
        if self.last_request is None:
            return True
        return self.sent_at is None and frame >= self.request_after and frame - self.last_request >= self.stride

    def requested(self, frame: int) -> None:
        self.last_request = frame
        self.sent_at = time.perf_counter()

    def take(self, actions: wire.Actions, frame: int) -> float:
        if self.sent_at is None or actions.read_frame_id != self.last_request:
            raise PointerError("actions do not match the requested frame")
        elapsed = (time.perf_counter() - self.sent_at) * 1000
        start = max(frame, self.steps_end)
        end = start + len(actions.rows)
        self.steps_end = end
        self.sent_at = None
        offset = actions.first_frame_id - actions.read_frame_id
        self.request_after = end if presses_twice(actions.rows) else start + max(1, len(actions.rows) - offset)
        self.rows.extend((start + i, row) for i, row in enumerate(actions.rows))
        return elapsed


class DexterPointer:
    name = "dexter"

    def __init__(
        self,
        url: str,
        *,
        key: str | None = None,
        max_seconds: float = 20.0,
        guard: Callable[[bytes], None] | None = None,
        draw_cursor: bool = True,
        package_version: str = "letitcook",
        connect: Callable | None = None,
        max_presses: int = 2,
        max_scrolls: int = 10,
    ):
        self.url = check_url(url)
        self.key = key
        self.max_seconds = max_seconds
        self.max_presses = max_presses  # clicks, double clicks, right clicks, drags per instruction
        self.max_scrolls = max_scrolls
        self.guard = guard
        self.draw_cursor = draw_cursor
        self.package_version = package_version
        self._connect = connect

    # ------------------------------------------------------------ frames
    def _source(self, frame) -> Image.Image:
        """Decode one ring frame after the guard passed it."""
        if self.guard is not None:
            self.guard(frame.jpeg)
        with Image.open(BytesIO(frame.jpeg), formats=["JPEG"]) as im:
            im.load()
            return im.convert("RGB")

    def _encode(self, img: Image.Image, capture: Rect, cursor: tuple[int, int] | None) -> bytes:
        crop = img.crop((capture.x, capture.y, capture.x + capture.w, capture.y + capture.h))
        if self.draw_cursor and cursor is not None:
            cx, cy = cursor[0] - capture.x, cursor[1] - capture.y
            pts = [(cx + dx, cy + dy) for dx, dy in CURSOR]
            ImageDraw.Draw(crop).polygon(pts, fill=(255, 255, 255), outline=(0, 0, 0))
        buf = BytesIO()
        crop.save(buf, "JPEG", quality=JPEG_QUALITY)
        return buf.getvalue()

    # ------------------------------------------------------------ socket
    async def _open(self):
        if self._connect is not None:
            return await self._connect(self.url)
        from websockets.asyncio.client import connect

        headers = {"Authorization": f"Bearer {self.key}"} if self.key else None
        return await connect(
            self.url,
            additional_headers=headers,
            compression=None,
            max_size=1 << 20,
            open_timeout=OPEN_TIMEOUT_S,
            proxy=None,
        )

    @staticmethod
    async def _expect(ws, kinds: set[str], timeout: float):
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise PointerError(f"no {'/'.join(sorted(kinds))} from dexter-server in {timeout:.0f} s")
            async with asyncio.timeout(left):
                raw = await ws.recv()
            kind, value = wire.decode(raw)
            if kind in kinds:
                return kind, value
            if kind not in ("obs_ack", "keepalive", "actions"):
                raise PointerError(f"unexpected {kind} from dexter-server")

    # ------------------------------------------------------------ run
    async def point(
        self,
        instruction: str,
        *,
        frames,
        dispatch: Callable[[str], Awaitable[bool]],
        should_stop: Callable[[], bool] = lambda: False,
        stop_after_press: bool = False,
    ) -> PointResult:
        """Run one instruction to done, impossible, timeout or a stop.

        stop_after_press: end with status "pressed" once the first click,
        double click, right click, drag or scroll line ran. Dry-run uses it:
        nothing changes on screen there, so Dexter would never see "done".
        """
        if not instruction.strip():
            return PointResult("error", "empty instruction")
        if should_stop():
            return PointResult("stopped", "interrupted")
        t_start = time.perf_counter()
        frame = frames.visible()
        if frame is None:
            return PointResult("error", "no frame")
        previous = frame

        async def current(*, setup=False):
            nonlocal previous
            if frames.split:
                await frames.wait_metadata()
            latest = frames.visible()
            if not latest or not frames.described(latest) or not latest.same_view(previous):
                raise PointerError("pointer view changed")
            # Setup can take longer than the ring holds. During playback check every intervening view.
            if not setup and latest is not previous and not frames.for_turn(1, previous)[1]:
                raise PointerError("pointer view interrupted")
            previous = latest
            return latest

        try:
            frame = await current()
            img = self._source(frame)
        except Exception as exc:
            return PointResult("error", f"frame guard: {exc}")
        try:
            ws = await self._open()
        except Exception as exc:
            return PointResult("error", f"cannot reach dexter-server at {self.url}: {type(exc).__name__}")
        try:
            return await self._session(
                ws, instruction, current, frame, img, dispatch, should_stop, t_start, stop_after_press
            )
        except (PointerError, wire.WireError) as exc:
            return PointResult("error", str(exc)[:300])
        except (OSError, TimeoutError) as exc:
            return PointResult("error", f"dexter-server connection: {type(exc).__name__}")
        except Exception as exc:  # websockets.ConnectionClosed and friends
            return PointResult("error", f"dexter-server: {type(exc).__name__}: {str(exc)[:200]}")
        finally:
            with suppress(Exception):
                await ws.close()

    async def _session(
        self, ws, instruction, current, frame, img, dispatch, should_stop, t_start, stop_after_press
    ) -> PointResult:
        await ws.send(wire.config(self.package_version))
        _, cfg = await self._expect(ws, {"server_config"}, OPEN_TIMEOUT_S)
        if not cfg.image_on_every_capture or cfg.combine != "play_steps":
            raise PointerError("this dexter-server does not serve a step model")
        size = (frame.width, frame.height)
        display = Rect(0, 0, *size)
        box = lit_bbox(img)
        wanted = Rect(box[0], box[1], box[2] - box[0], box[3] - box[1]) if box else display
        await ws.send(wire.view(display, wanted))
        kind, value = await self._expect(ws, {"view_set", "view_refused"}, OPEN_TIMEOUT_S)
        if kind == "view_refused" and wanted != display:
            await ws.send(wire.view(display, display))
            kind, value = await self._expect(ws, {"view_set", "view_refused"}, OPEN_TIMEOUT_S)
        if kind == "view_refused":
            raise PointerError(f"dexter-server refused the {size[0]}x{size[1]} frame: {value}")
        capture: Rect = value
        if capture.x < 0 or capture.y < 0 or capture.x + capture.w > size[0] or capture.y + capture.h > size[1]:
            raise PointerError(f"dexter-server set a view {capture} outside the {size[0]}x{size[1]} frame")
        lane = Lane(capture, cursor=(capture.x + capture.w // 2, capture.y + capture.h // 2))
        if should_stop():
            return PointResult("stopped", "interrupted")
        await current(setup=True)
        await ws.send(wire.warmup(self._encode(img, capture, lane.cursor)))
        await self._expect(ws, {"warmup_done"}, WARMUP_TIMEOUT_S)
        sid = "ff_" + uuid.uuid4().hex[:20]
        await ws.send(wire.session("session_begin", sid))
        _, ready = await self._expect(ws, {"session_ready"}, OPEN_TIMEOUT_S)
        if ready != sid:
            raise PointerError("unexpected pointer session")
        result = PointResult("timeout", capture=capture)
        result.setup_ms = (time.perf_counter() - t_start) * 1000
        try:
            if should_stop():
                return PointResult("stopped", "interrupted")
            await current(setup=True)
            await self._play(
                ws, sid, cfg, instruction, current, frame, img, lane, dispatch, should_stop, result, stop_after_press
            )
        finally:
            with suppress(Exception):
                await ws.send(wire.session("session_end", sid))
                await self._expect(ws, {"session_ended"}, 2.0)
        return result

    async def _play(
        self, ws, sid, cfg, instruction, current, frame, img, lane, dispatch, should_stop, result, stop_after_press
    ):
        hz = cfg.control_hz
        steps = _Steps(cfg.request_stride)
        cx, cy = lane.cursor
        state = [(cx - lane.capture.x) / lane.capture.w, (cy - lane.capture.y) / lane.capture.h, 0.0, 0.0, 0.0]
        t0 = time.perf_counter()
        dispatching = False
        wake = asyncio.Event()

        async def receiver():
            nonlocal dispatching
            presses = scrolls = 0
            while True:
                kind, value = wire.decode(await ws.recv())
                if kind in ("obs_ack", "keepalive"):
                    continue
                if kind != "actions" or value.session_id != sid:
                    raise PointerError("unexpected pointer reply")
                await current()
                result.step_ms.append(steps.take(value, int((time.perf_counter() - t0) * hz)))
                result.inference_ms.append(value.inference_ms)
                result.steps += 1
                if should_stop():
                    return "stopped", "interrupted"
                if time.perf_counter() - t0 >= self.max_seconds:
                    return "timeout", "pointer deadline passed"
                if value.step_status in ("complete", "impossible"):
                    return ("done" if value.step_status == "complete" else "impossible"), ""
                g = classify(value.rows, lane.held, cfg.button_threshold, cfg.scroll_threshold, cfg.scroll_gain)
                for line in lane.lines(g):
                    verb = line.split()[0]
                    scrolls += verb == "scroll"
                    presses += verb in PRESSES and verb != "scroll"
                    if presses > self.max_presses or scrolls > self.max_scrolls:
                        return "stopped", f"press limit ({self.max_presses} clicks, {self.max_scrolls} scrolls) reached"
                    # Never ask for another gesture on a screen that predates this receipt.
                    dispatching = True
                    result.lines.append(line)
                    try:
                        async with asyncio.timeout(STEP_TIMEOUT_S):
                            if not await dispatch(line):
                                return "stopped", f"command not run: {line}"
                    except TimeoutError:
                        return "timeout", "waiting for command acknowledgement"
                    dispatching = False
                    wake.set()
                    if result.first_press_ms is None and verb in PRESSES:
                        result.first_press_ms = (time.perf_counter() - t0) * 1000
                        if stop_after_press:
                            return "pressed", ""

        await ws.send(wire.instruction(sid, instruction, 0))
        task = asyncio.create_task(receiver())
        task.add_done_callback(lambda _: wake.set())
        seq, key = frame.seq, None
        last = -1
        try:
            while not task.done():
                if should_stop():
                    result.status, result.detail = "stopped", "interrupted"
                    return
                elapsed = time.perf_counter() - t0
                if elapsed >= self.max_seconds:
                    result.status, result.detail = "timeout", f"no done after {self.max_seconds:g} s"
                    return
                fid = int(elapsed * hz)
                newest = await current()
                if task.done():
                    break
                if dispatching or fid <= last:
                    # A late receipt can make the next request due between timer ticks.
                    with suppress(TimeoutError):
                        async with asyncio.timeout(min((fid + 1) / hz, self.max_seconds) - elapsed):
                            await wake.wait()
                    wake.clear()
                    continue
                last = fid
                if newest.seq != seq:
                    try:
                        img = self._source(newest)
                    except Exception as exc:
                        raise PointerError(f"frame guard refused a frame mid-run: {str(exc)[:200]}") from exc
                    seq = newest.seq
                while steps.rows and steps.rows[0][0] <= fid:
                    _, row = steps.rows.popleft()
                    state = [
                        row[0],
                        row[1],
                        float(row[2] > cfg.button_threshold),
                        float(row[3] > cfg.button_threshold),
                        row[4] if abs(row[4]) >= cfg.scroll_threshold else 0.0,
                    ]
                request = steps.due(fid)
                if request:
                    steps.requested(fid)
                cursor = to_px(state[0], state[1], lane.capture) if self.draw_cursor else None
                if key != (seq, cursor):
                    key = seq, cursor
                    jpeg = self._encode(img, lane.capture, cursor)
                await ws.send(wire.obs(sid, jpeg, tuple(state), fid, fid / hz, request))
                state[4] = 0.0
                await asyncio.sleep(0)
            result.status, result.detail = task.result()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
