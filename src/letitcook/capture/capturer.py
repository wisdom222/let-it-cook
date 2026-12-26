"""Continuous change-gated capture loop on a background thread."""

from __future__ import annotations

import threading
import time
from typing import Callable

from PIL import Image

from ..clock import SessionClock
from ..types import DisplayGeometry, Frame
from .displays import DesktopUnavailable
from .gate import ChangeGate, encode_jpeg
from .ring import FrameRing


class Capturer:
    """Grabs the chosen display at up to `fps`, keeps changed (or heartbeat)
    frames, encodes them to JPEG and pushes them into a FrameRing."""

    def __init__(
        self,
        backend,
        display: DisplayGeometry,
        clock: SessionClock,
        ring: FrameRing | None = None,
        *,
        fps: float = 4.0,
        max_edge: int = 1280,
        jpeg_quality: int = 70,
        gate: ChangeGate | None = None,
        on_frame: Callable[[Frame], None] | None = None,
        on_capture_lost: Callable[[], None] | None = None,
    ):
        self.backend = backend
        self.display = display
        self.clock = clock
        self.ring = ring or FrameRing()
        self.fps = fps
        self.max_edge = max_edge
        self.jpeg_quality = jpeg_quality
        self.gate = gate or ChangeGate()
        self.on_frame = on_frame
        self.on_capture_lost = on_capture_lost
        self.on_desktop_lost = on_capture_lost
        self._stop = threading.Event()
        self._recovering = self.ring.held
        self._thread: threading.Thread | None = None
        self.stats = {"grabs": 0, "kept": 0, "errors": 0, "grab_ms": 0.0, "encode_ms": 0.0}
        self.last_error: str | None = None

    @classmethod
    def configured(cls, cfg, clock, ring, backend="auto", on_capture_lost=None) -> Capturer:
        from .backends import make_backend
        from .displays import pick_display

        display = pick_display(cfg.display)
        return cls(
            make_backend(backend, cfg.exclude_bundle_ids),
            display,
            clock,
            ring,
            fps=cfg.fps,
            max_edge=cfg.max_edge,
            jpeg_quality=cfg.jpeg_quality,
            gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
            on_capture_lost=on_capture_lost,
        )

    def capture_once(self) -> Frame | None:
        t = self.clock.now()
        t0 = time.monotonic()
        img: Image.Image = self.backend.grab(self.display, self.max_edge)
        if self._stop.is_set():
            return None
        t1 = time.monotonic()
        self.stats["grabs"] += 1
        self.stats["grab_ms"] = round((t1 - t0) * 1000, 1)
        keep, changed, score = self.gate.check(img, t)
        if not keep and not self._recovering:
            # The screen still matches the newest kept frame: record that so the
            # observation clock measures real staleness, not gate hold time.
            newest = self.ring.newest()
            if newest is not None:
                newest.meta["verified_t"] = t
            return None
        jpeg = encode_jpeg(img, self.jpeg_quality)
        if self._stop.is_set():
            return None
        self.stats["encode_ms"] = round((time.monotonic() - t1) * 1000, 1)
        self.stats["kept"] += 1
        frame = Frame(
            jpeg=jpeg,
            width=img.width,
            height=img.height,
            t=t,
            display=self.display,
            changed=changed,
            diff=round(score, 2),
            meta={
                "grab_ms": self.stats["grab_ms"],
                "encode_ms": self.stats["encode_ms"],
                "backend": self.backend.name,
                "changed_rect": self.gate.rect,
            },
        )
        if self._recovering:
            self.ring.set_held(False)
            self._recovering = False
        self.ring.push(frame)
        if self.on_frame:
            self.on_frame(frame)
        return frame

    def _run(self) -> None:
        period = 1.0 / max(self.fps, 0.1)
        while not self._stop.is_set():
            start = time.monotonic()
            try:
                self.capture_once()
            except Exception as exc:
                self.stats["errors"] += 1
                self.last_error = str(exc)
                if self._stop.is_set():
                    break
                if isinstance(exc, DesktopUnavailable):
                    self.ring.set_held(True)
                    if lost := self.on_desktop_lost:
                        lost()
                    break
                # Before the first frame there is no stale observation to act on.
                if self.ring.newest() is not None:
                    if self.on_capture_lost:
                        self.on_capture_lost()
                        break
                    # Local observation can resume, even if the first good image is identical.
                    self.ring.set_held(True)
                    self._recovering = True
            elapsed = time.monotonic() - start
            self._stop.wait(max(0.0, period - elapsed))

    def start(self) -> "Capturer":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="letitcook-capture", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self.on_desktop_lost = None
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
