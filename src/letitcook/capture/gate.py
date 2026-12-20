"""Pure-Pillow image helpers: downscale, JPEG encode and change gating."""

from __future__ import annotations

import io
from contextlib import nullcontext

from PIL import Image, ImageChops, ImageStat

from ..types import Frame

THUMB = (96, 60)


def fit_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """Size with the long edge capped at max_edge, aspect kept, never upscaled."""
    long_edge = max(width, height)
    if long_edge <= max_edge:
        return width, height
    s = max_edge / long_edge
    return max(1, round(width * s)), max(1, round(height * s))


def downscale(img: Image.Image, max_edge: int) -> Image.Image:
    size = fit_size(img.width, img.height, max_edge)
    if size == img.size:
        return img
    return img.resize(size, Image.Resampling.BILINEAR)


def encode_jpeg(img: Image.Image, quality: int = 70) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=False)
    return buf.getvalue()


def crops(source: Frame, current: Frame, boxes):
    """Decode each masked view once. An animation outside the box can leave a valid zoom."""
    previous = nullcontext() if source.jpeg == current.jpeg else Image.open(io.BytesIO(source.jpeg))
    with previous as earlier, Image.open(io.BytesIO(current.jpeg)) as image:
        for box in boxes:
            crop = image.crop(box)
            if earlier and crop != earlier.crop(box):
                continue
            yield box, crop


def zooms(source: Frame, current: Frame, boxes, *, max_edge=640):
    for box, crop in crops(source, current, boxes):
        scale = min(4, max_edge / max(crop.size))
        if scale > 1:
            crop = crop.resize((int(crop.width * scale), int(crop.height * scale)))
        yield (
            box,
            Frame(encode_jpeg(crop, 80), *crop.size, current.t, label=f"inspect {box}", generation=current.generation),
        )


def thumbnail(img: Image.Image) -> Image.Image:
    return img.convert("L").resize(THUMB, Image.Resampling.BILINEAR)


def jpeg_sample(jpeg: bytes) -> tuple[int, int, Image.Image]:
    """Validate a Mac JPEG at native reduced resolution. Keep original coordinates."""
    if not jpeg.endswith(b"\xff\xd9"):  # libjpeg can finish decoding before a missing end marker
        raise OSError("incomplete JPEG frame")
    try:
        with Image.open(io.BytesIO(jpeg), formats=["JPEG"]) as im:
            w, h = im.size
            if w * h > 16_000_000:
                raise ValueError("frame too large")
            im.draft("L", THUMB)
            sample = im.convert("L")
    except Image.DecompressionBombError as exc:
        raise ValueError("frame too large") from exc
    sample.thumbnail((512, 512))  # bound retained pixels even for very wide crops
    sample.info.clear()
    return w, h, sample


def scroll_changed(before: Frame, after: Frame, x: int, y: int) -> bool:
    """Compare the same region around a wheel target in two frames of the same layout."""
    a = before.sample or jpeg_sample(before.jpeg)[2]
    b = after.sample or jpeg_sample(after.jpeg)[2]
    w, h = a.size
    at, row = x * w // before.width, y * h // before.height
    top, bottom = max(0, row - h // 5), min(h, row + h // 5 + 1)
    radius = max(1, w // 48)
    # Only look across the page when pointing into a blank margin. An adjacent list
    # scrolling past a stationary column must not enable "again".
    lo, hi = a.crop((max(0, at - radius), top, min(w, at + radius + 1), bottom)).getextrema()
    span = w if hi - lo <= 12 else max(1, w // 24)
    box = max(0, at - span), top, min(w, at + span + 1), bottom
    delta = ImageChops.difference(a.crop(box), b.crop(box))
    columns, rows = delta.point(lambda v: v > 6).getprojection()
    return sum(columns) >= 2 and sum(rows) >= max(4, h // 15)


def diff_score(a: Image.Image | None, b: Image.Image) -> float:
    """Mean absolute difference of two gray thumbnails, 0..255. None -> 255."""
    if a is None:
        return 255.0
    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


class ChangeGate:
    """Keep a frame when it differs enough from the last kept frame, or when
    `heartbeat_s` has passed so the model never works from a stale view."""

    def __init__(self, threshold: float = 1.5, heartbeat_s: float = 2.0):
        self.threshold = threshold
        self.heartbeat_s = heartbeat_s
        self.last_thumb: Image.Image | None = None
        self.last_kept_t: float | None = None

    def check(self, img: Image.Image, t: float) -> tuple[bool, bool, float]:
        """Return (keep, changed, score)."""
        th = thumbnail(img)
        score = diff_score(self.last_thumb, th)
        changed = score >= self.threshold
        heartbeat = self.last_kept_t is None or (t - self.last_kept_t) >= self.heartbeat_s
        keep = changed or heartbeat
        if keep:
            self.last_thumb = th
            self.last_kept_t = t
        return keep, changed, score
