"""ScreenCaptureKit returns a PIL image already at the target size.

On macOS 14+, SCScreenshotManager with an SCContentFilter
  that can exclude apps by bundle id. The GPU scales to the target size, so a
  5K display costs about the same as a 1280 px one.
"""

from __future__ import annotations

import plistlib
import re
import threading
import time
from functools import cache
from pathlib import Path
from xml.parsers.expat import ExpatError

from PIL import Image

from ..types import DisplayGeometry
from .displays import require_desktop
from .gate import fit_size


class CaptureError(RuntimeError):
    pass


def _cgimage_to_pil(cgimage) -> Image.Image:
    import Quartz as Q

    w = Q.CGImageGetWidth(cgimage)
    h = Q.CGImageGetHeight(cgimage)
    bpr = Q.CGImageGetBytesPerRow(cgimage)
    data = Q.CGDataProviderCopyData(Q.CGImageGetDataProvider(cgimage))
    img = Image.frombuffer("RGBA", (w, h), bytes(data), "raw", "BGRA", bpr, 1)
    return img.convert("RGB")


def _wait(fn, timeout: float = 5.0):
    """Call an ObjC API that takes a completion handler; block for its result."""
    done = threading.Event()
    box: dict = {}

    def handler(*args):
        box["args"] = args
        done.set()

    fn(handler)
    if not done.wait(timeout):
        raise CaptureError("ScreenCaptureKit timed out")
    return box["args"]


_PRIVATE_APPS = frozenset(
    """com.apple.passwords com.apple.passwords-settings.extension com.apple.securityagent com.apple.keychainaccess
    com.1password.1password com.agilebits.onepassword7 com.agilebits.onepassword-osx
    com.bitwarden.desktop org.keepassxc.keepassxc com.dashlane.dashlane com.dashlane.dashlanephonefinal
    com.lastpass.lastpass me.proton.pass.electron ch.protonmail.pass com.keepassium.mac com.keepassium.ios
    com.markmcguill.strongbox.mac com.markmcguill.strongbox com.hicknhacksoftware.macpass""".split()
)


_PASSWORDS = ("passwords", "密码", "密碼")
_VAULTS = tuple("1password bitwarden keepass dashlane lastpass protonpass keychainaccess strongbox macpass".split())
_SEPARATORS = re.compile(r"[\W_]+")


def _normalized(name):
    return _SEPARATORS.sub("", name.lower()) if name else ""


@cache
def _pane_titles(
    root=Path("/System/Cryptexes/App/System/Library/CoreServices/PasswordsSettingsExtension.appex/Contents/Resources"),
):
    titles = {*_PASSWORDS, "autofillpasswords", "自动填充与密码", "自動填寫與密碼"}
    for path in root.glob("*.lproj/InfoPlist.strings"):
        try:
            strings = plistlib.loads(path.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException, ExpatError):
            continue
        if isinstance(strings, dict):
            for key in ("CFBundleDisplayName", "AutoFill & Passwords"):
                if isinstance(name := strings.get(key), str):
                    titles.add(_normalized(name))
    return titles - {""}


def _window_owners():
    """The CLI has no AppKit run loop. Ask WindowServer before reusing a filter."""
    import Quartz as q

    rows = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly, q.kCGNullWindowID)
    if rows is None:
        raise CaptureError("Cannot check which apps are on screen")
    panes = _pane_titles()
    return frozenset((w[q.kCGWindowOwnerPID], _normalized(w.get(q.kCGWindowName)) in panes) for w in rows)


def _private_app(app, excluded, owners):
    bundle = (app.bundleIdentifier() or "").lower()
    if bundle in excluded or (bundle == "com.apple.systempreferences" and (app.processID(), True) in owners):
        return True
    name = _normalized(app.applicationName())
    return name in _PASSWORDS or name in ("钥匙串访问", "鑰匙圈存取") or name.startswith(_VAULTS)


class SCKBackend:
    name = "screencapturekit"

    def __init__(self, exclude_bundle_ids: list[str] | None = None, shows_cursor: bool = True):
        import ScreenCaptureKit  # noqa: F401  (import check)

        self.exclude = _PRIVATE_APPS.union(x.lower() for x in exclude_bundle_ids or [])
        self.shows_cursor = shows_cursor
        self._filter = None
        self._filter_display = self._owners = None
        self._filter_at = 0.0

    def _content(self):
        import ScreenCaptureKit as SCK

        content, error = _wait(
            lambda h: (
                SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                    False, True, h
                )
            )
        )
        if content is None:
            raise CaptureError(f"no shareable content (Screen Recording permission?): {error}")
        return content

    def _get_filter(self, display: DisplayGeometry):
        import ScreenCaptureKit as SCK

        now = time.monotonic()
        owners = _window_owners()
        if self._filter_display == display.display_id and self._owners == owners and now - self._filter_at < 5.0:
            return self._filter
        content = self._content()
        sc_display = next((d for d in content.displays() if int(d.displayID()) == display.display_id), None)
        if sc_display is None:
            raise CaptureError(f"display {display.display_id} not shareable")
        apps = [a for a in content.applications() if _private_app(a, self.exclude, owners)]
        self._filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
            sc_display, apps, []
        )
        self._filter_display, self._owners = display.display_id, owners
        self._filter_at = now
        return self._filter

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        import ScreenCaptureKit as SCK

        require_desktop()
        w, h = fit_size(int(display.width_pt * display.scale), int(display.height_pt * display.scale), max_edge)
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(w)
        cfg.setHeight_(h)
        cfg.setShowsCursor_(self.shows_cursor)
        cfg.setScalesToFit_(True)
        capture = SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_
        for _ in range(2):
            filt = self._get_filter(display)
            require_desktop()  # enumerating windows can take seconds
            image, error = _wait(lambda hnd, f=filt: capture(f, cfg, hnd))
            require_desktop()
            if image is None:
                raise CaptureError(f"capture failed: {error}")
            if _window_owners() <= self._owners:
                return _cgimage_to_pil(image)
        raise CaptureError("Apps changed during capture")


def make_backend(prefer: str = "auto", exclude_bundle_ids: list[str] | None = None):
    """Never silently switch to a capture API that ignores app exclusions."""
    if prefer not in ("auto", "sck", "screencapturekit"):
        raise CaptureError(f"unknown capture backend {prefer}")
    try:
        return SCKBackend(exclude_bundle_ids)
    except ImportError as exc:
        raise CaptureError(f"ScreenCaptureKit unavailable: {exc}") from exc
