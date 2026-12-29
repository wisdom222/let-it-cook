"""Let it Cook CLI whole-display review, independent of permission to post input."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import termios
from dataclasses import replace
from pathlib import Path

from ..config import KEYLESS, VENDOR_NAMES, Config, service
from ..redact import redact_provider_text
from ..storage import write_private
from ..types import DisplayGeometry
from .egress import destinations
from .terminal import read_answer


def _review(cfg: Config, display: DisplayGeometry, checker: str, audio: str) -> tuple[str, bytes]:
    cfg = replace(cfg, decider=checker, stt=cfg.stt if audio else "off")
    routes = destinations(cfg, private=False, live=False)
    screen = "main" if display.is_main else "secondary"
    lines = [
        f"Let it Cook will capture your whole display ({screen}, {display.width_pt:g} × {display.height_pt:g} pt), including other apps.",
        "The planner and safety checker can receive screenshots, requests and app context.",
    ]
    scope = [1, vars(display), cfg.exclude_bundle_ids, audio, routes]
    roles = [("planner", cfg.provider), ("checker", cfg.decider)]
    if audio:
        roles.append(("speech", cfg.stt))
    for role, spec in roles:
        vendor, model = service(spec)
        scope.append((role, spec, cfg.base_url_unchecked(vendor)))
        remote = routes.get(role)
        if not re.fullmatch(r"[a-z0-9_-]{1,48}", vendor) or redact_provider_text(vendor) != vendor:
            raise ValueError("unrecognized service")
        name = VENDOR_NAMES.get(vendor, vendor)
        if vendor != "fake" and len(model) <= 120 and re.fullmatch(r"[\w.+:-]+(?:/[\w.+:-]+)?", model, re.ASCII):
            name += " / " + redact_provider_text(model)
        if not remote:
            name += " (on this Mac)" if vendor in KEYLESS else " (key unavailable)"
        elif remote.get("route") == "cloud":
            name += " (cloud relay)"
        if remote and (host := remote.get("host")):
            if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,253}", host) or redact_provider_text(host) != host:
                raise ValueError("invalid host")
            name += " at " + host
        lines.append(f"  {audio if role == 'speech' else role.title()} → {name}")
    return "\n".join(lines), hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).digest()


def _matches(path: Path, stamp: bytes) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            return (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and not info.st_mode & 0o077
                and info.st_nlink == 1
                and os.read(fd, len(stamp) + 1) == stamp
            )
        finally:
            os.close(fd)
    except OSError:
        return False


async def approve_screen(args, cfg: Config, display: DisplayGeometry, checker: str) -> bool:
    """Only a terminal can remember a setup. The explicit flag lasts one run."""
    audio = "Audio file" if args.voice_file else "Microphone" if args.voice else ""
    path = Path(cfg.data_dir).expanduser() / "cli-sharing"
    try:
        text, stamp = _review(cfg, display, checker, audio)
        print(text, flush=True)
        if args.accept_whole_screen or _matches(path, stamp):
            return True
        print("For just one app, choose Private mode in Let it Cook → Settings → Privacy.")
        if not sys.stdin or not sys.stdin.isatty() or not sys.stdout.isatty():
            print("Use a terminal to review sharing or pass --accept-whole-screen for this run.")
            return False
        answer = await read_answer("Type 'share' for this run or 'remember' for this setup. Return cancels. ")
        answer = answer.strip().lower()
        if answer not in ("share", "remember") or _review(cfg, display, checker, audio)[1] != stamp:
            return False
    except (EOFError, OSError, ValueError, termios.error):
        return False
    if answer == "remember":
        try:
            write_private(path, stamp)
        except OSError:
            print("Could not save this choice. Sharing is allowed for this run only.")
    return True
