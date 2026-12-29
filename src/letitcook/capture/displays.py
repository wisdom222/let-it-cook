"""Display enumeration and cursor position: Quartz."""

from __future__ import annotations

from ..types import DisplayGeometry


class DesktopUnavailable(ValueError):
    def __init__(self):
        super().__init__("Mac inactive. Run the command again when you return.")


def _quartz():
    import Quartz  # noqa: N813

    return Quartz


def desktop_active() -> bool:
    """Only the logged-in console session. WindowServer omits the lock flag when unlocked."""
    try:
        q = _quartz()
        info = q.CGSessionCopyCurrentDictionary()
        return (
            info is not None
            and info.get(q.kCGSessionOnConsoleKey) is True
            and info.get(q.kCGSessionLoginDoneKey) is True
            and info.get("CGSSessionScreenIsLocked", False) is False
        )
    except Exception:
        return False


def require_desktop() -> None:
    if not desktop_active():
        raise DesktopUnavailable()


def list_displays() -> list[DisplayGeometry]:
    Q = _quartz()
    err, ids, count = Q.CGGetActiveDisplayList(16, None, None)
    if err:
        return []
    main = Q.CGMainDisplayID()
    out = []
    for did in list(ids)[:count]:
        b = Q.CGDisplayBounds(did)
        mode = Q.CGDisplayCopyDisplayMode(did)
        scale = 1.0
        if mode is not None and Q.CGDisplayModeGetWidth(mode):
            scale = Q.CGDisplayModeGetPixelWidth(mode) / Q.CGDisplayModeGetWidth(mode)
        out.append(
            DisplayGeometry(
                display_id=int(did),
                x=float(b.origin.x),
                y=float(b.origin.y),
                width_pt=float(b.size.width),
                height_pt=float(b.size.height),
                scale=float(scale),
                is_main=int(did) == int(main),
            )
        )
    out.sort(key=lambda d: (not d.is_main, d.x, d.y))
    return out


def cursor_position() -> tuple[float, float]:
    Q = _quartz()
    p = Q.CGEventGetLocation(Q.CGEventCreate(None))
    return float(p.x), float(p.y)


def display_at(x: float, y: float, displays: list[DisplayGeometry] | None = None) -> DisplayGeometry | None:
    for d in displays or list_displays():
        if d.x <= x < d.x + d.width_pt and d.y <= y < d.y + d.height_pt:
            return d
    return None


def pick_display(index: int = 0) -> DisplayGeometry:
    """index 0 = display under the cursor; 1..N = sorted list (main first)."""
    require_desktop()
    displays = list_displays()
    if not displays:
        raise RuntimeError("no active display: the screen is asleep or locked, wake it and retry")
    if not 0 <= index <= len(displays):
        raise ValueError("requested display unavailable")
    if index:
        return displays[index - 1]
    x, y = cursor_position()
    return display_at(x, y, displays) or displays[0]
